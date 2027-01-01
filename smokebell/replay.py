"""Runs a drafted alert against recorded days and failures, in a real Prometheus.

This is the cheap test before the live one: seconds instead of an hour. It is exact, because an alert only
watches; the app would have behaved the same with it installed.
"""

from __future__ import annotations

import gzip
import json
import socket
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from smokebell.catalogue import DEFAULT_START_AFTER, Family, Fault
from smokebell.draft import Draft, plain

RECORDINGS = Path(__file__).resolve().parent.parent / "recordings"
STEP = 15
BASE = 1_700_006_400  # recordings are laid out one after another from here, far enough apart not to mix
SPACING = 3 * 3600
DELIVERY = 30.0  # seconds from a firing alert to the inbox: evaluation, and Alertmanager's group_wait


@dataclass(frozen=True)
class Recording:
    name: str
    series: list[dict[str, Any]]
    offset: float  # add this to a recorded time to get its time in the replay
    start: float
    end: float
    fault_started: float | None = None
    harmed: float | None = None


def pack(name: str, series: list[dict[str, Any]], harm_minutes: float | None, folder: Path) -> None:
    """Keeps what an alert may use of a run, small enough for Git."""
    kept = [s for s in series if s["metric"]["__name__"].startswith(("smokebell_", "gen_ai_"))]
    body = json.dumps({"harm_minutes_after_start": harm_minutes, "series": kept}, separators=(",", ":"))
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.json.gz").write_bytes(gzip.compress(body.encode(), 9, mtime=0))


def load_recordings(folder: Path = RECORDINGS) -> dict[str, Recording]:
    found = {}
    for number, path in enumerate(sorted(folder.glob("*.json.gz"))):
        name = path.name.split(".")[0]
        data = json.loads(gzip.decompress(path.read_bytes()))
        times = [float(t) for s in data["series"] for t, _ in s["values"]]
        offset = BASE + number * SPACING - min(times)
        start, end = min(times) + offset, max(times) + offset
        harm = data["harm_minutes_after_start"]
        # Recording starts with the traffic, so the fault starts this long after it (a few seconds later).
        started = None if name.startswith("H") else start + DEFAULT_START_AFTER * 60
        harmed = None if harm is None or started is None else started + harm * 60
        found[name] = Recording(name, data["series"], offset, start, end, started, harmed)
    return found


def _openmetrics(recordings: dict[str, Recording]) -> Iterator[str]:
    names = sorted({s["metric"]["__name__"] for r in recordings.values() for s in r.series})
    for name in names:
        for recording in recordings.values():
            for s in recording.series:
                if s["metric"]["__name__"] != name:
                    continue
                labels = ",".join(f'{k}="{v}"' for k, v in sorted(s["metric"].items()) if k != "__name__")
                for at, value in s["values"]:
                    yield f"{name}{{{labels}}} {value} {float(at) + recording.offset:.3f}"
    yield "# EOF"


class Replay:
    def __init__(self, client: httpx.Client, recordings: dict[str, Recording]) -> None:
        self._client, self.recordings = client, recordings

    def fires(self, draft: Draft, name: str) -> list[float]:
        """Every moment at which the alert starts firing during this recording, in replay time."""
        recording = self.recordings[name]
        times = [float(t) for t, _ in self._range(draft.expr, recording.start, recording.end)]
        fired: list[float] = []
        since, last, done = 0.0, 0.0, False
        for at in times:
            if at - last > STEP * 1.5:
                since, done = at, False
            if not done and at - since >= draft.for_minutes * 60:
                fired.append(at)
                done = True
            last = at
        return fired

    def verdict(self, draft: Draft, fault: Fault) -> tuple[bool, str]:
        """Would this alert have told somebody about this failure, in time and not before it started?"""
        recording = self.recordings[fault.id]
        assert recording.fault_started is not None and recording.harmed is not None
        fired = self.fires(draft, fault.id)
        if any(at < recording.fault_started for at in fired):
            return False, "it fired before anything was wrong"
        if not fired:
            return False, "it never fired while people were being harmed"
        minutes = (fired[0] + DELIVERY - recording.harmed) / 60
        if minutes > fault.budget_minutes:
            return (
                False,
                f"it fired {minutes:.0f} minutes after the harm; the limit is {fault.budget_minutes}",
            )
        if draft.symptom not in fault.symptoms:
            return False, f"it fired in time, but {draft.symptom!r} does not describe this problem"
        return True, f"it fired {minutes:.0f} minutes after the harm, within {fault.budget_minutes}"

    @property
    def healthy_days(self) -> list[str]:
        return [name for name in self.recordings if name.startswith("H")]

    def timing(self, draft: Draft, fault: Fault) -> str:
        """What the drafted number would have seen during the failure, for the next attempt."""
        recording = self.recordings[fault.id]
        assert recording.fault_started is not None and recording.harmed is not None
        above = [t for t, _ in self._range(draft.expr, recording.fault_started, recording.end)]
        if not above:
            top = self.highest(draft, fault.id, during_fault=True)
            return f"the reading never went above {draft.above:g}; its highest was {plain(top)}"
        longest = start = previous = above[0]
        best = 0.0
        for at in above:
            if at - previous > STEP * 1.5:
                start = at
            if at - start >= best:
                best, longest = at - start, start
            previous = at
        after = (longest - recording.harmed) / 60
        when = f"{after:.0f} minutes after" if after >= 0 else f"{-after:.0f} minutes before"
        return (
            f"the reading went above {draft.above:g} {when} the first harm and stayed there for "
            f"{best / 60:.0f} minutes; your alert then waits {draft.for_minutes} more minutes before it fires"
        )

    def false_alarms(self, draft: Draft) -> list[str]:
        return [name for name in self.healthy_days if self.fires(draft, name)]

    def misleading(self, draft: Draft, faults: list[Fault]) -> list[str]:
        """Failures during which it fired although its symptom is wrong for them. Broken-alarm failures do not
        count: there the test also stops the worker, to have something to raise an alert about."""
        return [
            f.id
            for f in faults
            if f.id in self.recordings
            and f.family is not Family.BROKEN_ALARM
            and draft.symptom not in f.symptoms
            and self.fires(draft, f.id)
        ]

    def highest(self, probe: Draft, name: str, during_fault: bool = False, held: float = 0) -> float:
        """The highest value of what this draft reads, over a day or from the start of a failure. With `held`,
        the highest that it kept for that many seconds, which ignores a jump such as the first document."""
        recording = self.recordings[name]
        start = recording.fault_started if during_fault else recording.start
        assert start is not None
        points = [
            (float(at), float(v)) for at, v in self._range(probe.value, start, recording.end) if v != "NaN"
        ]
        size = int(held / STEP) + 1
        windows = (points[i : i + size] for i in range(len(points) - size + 1))
        kept = (min(v for _, v in w) for w in windows if w[-1][0] - w[0][0] <= held * 1.01)
        return max(kept, default=0.0)

    def _range(self, query: str, start: float, end: float) -> list[tuple[float, str]]:
        params: dict[str, str | float] = {"query": query, "start": start, "end": end, "step": STEP}
        response = self._client.get("/api/v1/query_range", params=params).raise_for_status()
        found = response.json()["data"]["result"]
        return found[0]["values"] if found else []


@contextmanager
def replay(folder: Path = RECORDINGS) -> Iterator[Replay]:
    """A throwaway Prometheus that holds every recording. Needs `prometheus` and `promtool` on the PATH."""
    recordings = load_recordings(folder)
    with tempfile.TemporaryDirectory() as temporary:
        home = Path(temporary)
        (home / "metrics.txt").write_text("\n".join(_openmetrics(recordings)) + "\n", encoding="utf-8")
        (home / "prometheus.yml").write_text("{}\n", encoding="utf-8")
        subprocess.run(
            ["promtool", "tsdb", "create-blocks-from", "openmetrics", "metrics.txt", "data"],
            cwd=home,
            check=True,
            capture_output=True,
        )
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            address = f"127.0.0.1:{free.getsockname()[1]}"
        with (home / "log").open("w") as log:
            process = subprocess.Popen(
                ["prometheus", "--storage.tsdb.path=data", "--storage.tsdb.retention.time=100y"]
                + [f"--web.listen-address={address}"],
                cwd=home,
                stdout=log,
                stderr=log,
            )
        try:
            with httpx.Client(base_url=f"http://{address}", timeout=30) as client:
                _wait_until_ready(client, process, home / "log")
                yield Replay(client, recordings)
        finally:
            process.terminate()
            process.wait(timeout=30)


def _wait_until_ready(client: httpx.Client, process: subprocess.Popen[bytes], log: Path) -> None:
    for _ in range(150):
        try:
            if client.get("/-/ready").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if process.poll() is not None:
            break
        time.sleep(0.2)
    raise RuntimeError(f"Prometheus did not start:\n{log.read_text(encoding='utf-8')}")
