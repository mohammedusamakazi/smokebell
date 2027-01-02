"""Causes one fault in the running test environment, confirms real harm, and waits for the right alert.

    python -m testbed.run_fault F16 --out results/faults/F16.json

The fault is always removed again, and the run fails if anything of it is left. A missed alert is a result,
not a failure: the command exits with an error only if the experiment itself did not work.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import psycopg

from smokebell.catalogue import START_AFTER, Check, Fault, Params, load, load_held_out, settings
from smokebell.harm import has_error, measure, multiple
from smokebell.score import INVALID, score
from smokebell.signals import Metrics, highest, showing
from testbed.apps import world
from testbed.world import PROXY, WORK, World, inbox, record, run_url

ITEMS_PER_MINUTE = 4
EXTRA_MINUTES = 5  # after the time limit, to tell LATE from never
LONGEST = 60  # minutes that a fault may last; the proxy allows no more
HEALTHY = {"docchase": Path("signals/healthy.json"), "claimmend": Path("signals/healthy-claimmend.json")}


@dataclass(frozen=True)
class Probe:
    """A failure whose usual alert must arrive. Used to prove that an alarm is broken."""

    metric: str  # what its alert watches
    symptom: str  # of the alert that should arrive
    minutes: int  # enough for that alert to arrive when nothing is broken
    action: str | None = None  # of the proxy; None stops the worker
    params: Params | None = None


PROBES = {
    "oldest_waiting_work": Probe("smokebell_oldest_waiting_job_seconds", "work_stuck", 12),
    "failed_model_calls": Probe("smokebell_model_calls_total", "model_errors", 8, "refuse", {"share": 1.0}),
    "model_answer_time": Probe(
        "gen_ai_client_operation_duration_seconds", "model_slow", 25, "slow", {"factor": 4.0}
    ),
}
USUAL = PROBES["oldest_waiting_work"]


def harm_minutes(fault: Fault, told: bool = False) -> int:
    """How long a fault may take to hurt somebody. After that the run is INVALID. Slow ones need the time, and
    once the right alert has arrived, no time has to be kept for it."""
    return LONGEST - EXTRA_MINUTES if told else min(35, LONGEST - fault.budget_minutes - EXTRA_MINUTES)


def compose(*args: str, **settings: str) -> str:
    return subprocess.run(
        ["testbed/compose.sh", *args],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, **settings},
    ).stdout


def _containers(service: str, *more: str) -> list[str]:
    marked = ["--filter", "label=smokebell.test-environment=yes"]
    named = ["--filter", f"label=com.docker.compose.service={service}"]
    found = subprocess.run(
        ["docker", "ps", "-q", *marked, *named, *more], check=True, capture_output=True, text=True
    )
    return found.stdout.split()


def check_marker() -> None:
    """Refuses to break anything that our own test environment did not start (T1 in docs/threat-model.md)."""
    for service in ("ollama", "worker", "alertmanager", "exporter"):
        if len(_containers(service)) != 1:
            raise SystemExit(f"no marked test container for {service!r}: this is not the test environment")


def running(service: str) -> bool:
    return len(_containers(service, "--filter", "status=running")) == 1


# ---------------------------------------------------------------- causing and removing faults


class Injector:
    """Starts a fault and knows how to remove it. `problems` lists anything left behind."""

    def __init__(self, fault: Fault, params: Params, office: World, minutes: float) -> None:
        self.fault, self.params, self.office, self.minutes = fault, params, office, minutes
        self.probe = PROBES.get(str(params.get("signal")), USUAL)
        self.probe_started: float | None = None
        self._undo: list[Callable[[], None]] = []

    def prepare(self) -> None:
        """What takes long and changes nothing yet, so it happens before the healthy minutes."""
        if self.fault.inject.action == "swap_model":
            model = str(self.params["model"])
            compose("--profile", "weak", "up", "-d", "weak")
            for command in (["list"], ["pull", model], ["run", model, "Say yes."]):
                self._when_ready("--profile", "weak", "exec", "-T", "weak", "ollama", *command)

    @staticmethod
    def _when_ready(*command: str) -> None:
        for _ in range(4):
            try:
                compose(*command)
                return
            except subprocess.CalledProcessError as exc:
                print(exc.stderr[-300:], flush=True)
                time.sleep(5)
        raise RuntimeError(f"{' '.join(command)} did not work")

    def start(self) -> None:
        point, action = self.fault.inject.point, self.fault.inject.action
        match point, action:
            case "model_proxy", _:
                body = {"action": action, "params": self.params, "minutes": self.minutes}
                httpx.post(f"{PROXY}/control/start", json=body).raise_for_status()
            case "container", "stop":
                compose("stop", str(self.params["service"]))
            case "container", "kill_mid_job":
                for already_stuck in range(int(self.params["times"])):
                    self._kill_mid_job(str(self.params["service"]), already_stuck)
            case "alertmanager", "wrong_receiver":
                self._alertmanager(
                    lambda config: config.replace("http://inbox:9400/alerts", "http://nobody:9400/")
                )
                self._start_probe()
            case "alertmanager", "delay":
                wait = f"group_wait: {self.params['minutes']}m"
                self._alertmanager(
                    lambda config: config.replace("group_wait: 10s", wait).replace("group_wait: 0s", wait)
                )
                self._start_probe()
            case "exporter", "rename_metric":
                self._exporter("testbed.renamed_exporter", self.probe.metric)
                self._undo.append(lambda: self._exporter("smokebell.exporter", ""))
                self._start_probe()
            case "prometheus", "drop_target":
                compose("--profile", "monitoring", "pause", str(self.params["target"]))
                self._undo.append(lambda: self._unpause(str(self.params["target"])))
                self._start_probe()
            case "app_setting", "lower_autonomy":
                self._undo.append(self.office.lower_autonomy(int(self.params["level"])))
            case "database", "use_up_connections":
                self._undo.append(self._use_up_connections())
            case _:
                raise NotImplementedError(f"{point}/{action} comes in a later phase")

    @staticmethod
    def _unpause(service: str) -> None:
        compose("--profile", "monitoring", "unpause", service)

    def _start_probe(self) -> None:
        """Something that should raise an alert, to see whether anybody is still told."""
        self.probe_started = time.time()
        if self.probe.action is None:
            compose("stop", "worker")
        else:
            body = {"action": self.probe.action, "params": self.probe.params, "minutes": self.minutes}
            httpx.post(f"{PROXY}/control/start", json=body).raise_for_status()

    @staticmethod
    def _exporter(module: str, renamed: str) -> None:
        command = ["--profile", "monitoring", "up", "-d", "--no-deps", "exporter"]
        compose(*command, SMOKEBELL_EXPORTER=module, RENAMED_METRIC=renamed)

    def _use_up_connections(self) -> Callable[[], None]:
        """Takes every connection, and any that the app gives back. The harm check keeps one of its own."""
        self.office.keep_a_connection()
        held: list[psycopg.Connection[Any]] = []
        enough = threading.Event()
        own = os.urandom(4).hex()

        def take() -> None:
            while not enough.is_set():
                try:
                    held.append(
                        psycopg.connect(
                            self.office.database, connect_timeout=5, application_name=own, autocommit=True
                        )
                    )
                except psycopg.OperationalError:
                    time.sleep(0.05)  # none left: wait for the app to lose one

        taker = threading.Thread(target=take, daemon=True)
        taker.start()
        time.sleep(5)
        self.office.end_other_connections(own)

        def give_back() -> None:
            enough.set()
            taker.join(timeout=10)
            for connection in held:
                connection.close()

        return give_back

    def _kill_mid_job(self, service: str, already_stuck: int) -> None:
        deadline = time.monotonic() + 300
        while self.office.jobs("running") <= already_stuck:
            if time.monotonic() > deadline:
                raise RuntimeError("no job was ever running, so nothing could be killed halfway")
            time.sleep(0.2)
        compose("kill", service)
        compose("start", service)

    def _alertmanager(self, change: Callable[[str], str]) -> None:
        original = Path("testbed/alertmanager.yaml").read_text(encoding="utf-8")
        (WORK / "monitoring/alertmanager.yml").write_text(change(original), encoding="utf-8")
        httpx.post("http://localhost:9093/-/reload").raise_for_status()

    def remove(self) -> list[str]:
        point = self.fault.inject.point
        for undo in reversed(self._undo):
            undo()
        if point == "model_proxy" or self.probe.action:
            httpx.post(f"{PROXY}/control/stop").raise_for_status()
        if point == "alertmanager":
            self._alertmanager(lambda config: config)
        compose("start", "worker")
        problems = []
        if httpx.get(f"{PROXY}/control/state").raise_for_status().json()["running"]:
            problems.append("the proxy is still changing answers")
        if not running("worker"):
            problems.append("the worker is still stopped")
        if not running("exporter"):
            problems.append("the exporter is not running")
        return problems


# ---------------------------------------------------------------- the experiment


class Experiment:
    def __init__(self, fault: Fault, change: Params | None = None) -> None:
        self.fault = fault
        self.params = settings(fault, change)
        self.start_after = float(self.params.pop(START_AFTER)) * 60
        self.office = world()()
        self.harm = fault.harms[self.office.name]
        self._sending = threading.Event()
        self._healthy_waiting: list[int] = []
        self._waiting: list[int] = []
        self._healthy_model = (0, 0)

    def _send(self) -> None:
        for document in self.office.documents:
            if self._sending.wait(60 / ITEMS_PER_MINUTE):
                return
            self.office.send(document)

    def run(self) -> dict[str, Any]:
        self.office.open()
        budget = self.fault.budget_minutes + EXTRA_MINUTES
        injector = Injector(self.fault, self.params, self.office, LONGEST)
        injector.prepare()
        began = time.time()
        traffic = threading.Thread(target=self._send, daemon=True)
        traffic.start()
        while time.time() - began < self.start_after:
            self._healthy_waiting.append(self.office.waiting())
            time.sleep(5)

        before = list(self.office.items.values())
        waits = [item.handled - item.sent for item in before if item.handled is not None]
        healthy_seconds = statistics.median(waits) if waits else 0.0
        self._healthy_model = self._model()
        started = time.time()
        print(f"{self.fault.id} starts; a healthy item takes {healthy_seconds:.0f} s", flush=True)
        try:
            injector.start()
            harmed, amount = self._wait_for_harm(started, healthy_seconds, injector)
            if harmed is not None:
                self._wait_for_alert(started, harmed + budget * 60)
            ended = time.time()
            changed = httpx.get(f"{PROXY}/control/state").raise_for_status().json()["running"]
        finally:
            left_over = injector.remove()
            self._sending.set()
        traffic.join(timeout=120)
        self.office.close()

        metrics = record(began)
        after = [i for i in self.office.items.values() if started <= i.sent <= ended]
        during = highest(Metrics(metrics), started, ended)
        healthy = json.loads(HEALTHY[self.office.name].read_text(encoding="utf-8"))["highest"]
        moved = showing(self.fault.symptoms, during, healthy)
        received = inbox()["received"]
        result = score(self.fault, started, harmed, [r for r in received if r["at"] <= ended], moved)
        return {
            "fault": self.fault.id,
            "run": run_url(),
            "app": self.office.name,
            "params": self.params,
            "start_after_minutes": self.start_after / 60,
            "verdict": result.verdict,
            "reason": result.reason,
            "alert": result.alert,
            "minutes_after_harm": result.minutes,
            "budget_minutes": self.fault.budget_minutes,
            "prediction": self.fault.prediction,
            "harm": {
                "check": self.harm.check,
                "needed": self.harm.at_least,
                "measured": amount,
                "minutes_after_start": None if harmed is None else round((harmed - started) / 60, 1),
            },
            "wrong_documents": sum(has_error(i) for i in after if i.fields is not None),
            "wrong_and_filed_alone": sum(has_error(i) and i.filed_alone for i in after),
            "calls_changed": changed["changed"] if changed else None,
            "signals": during,
            "received": received,
            "left_over": left_over,
            "errors": self.office.errors,
            "metrics": metrics,
        }

    def _wait_for_harm(
        self, started: float, healthy_seconds: float, injector: Injector
    ) -> tuple[float | None, float | None]:
        amount = None
        while time.time() - started < harm_minutes(self.fault, self._told(started)) * 60:
            time.sleep(5)
            now = time.time()
            if self.harm.check is Check.PROBE_ALERT_LOST:
                assert injector.probe_started is not None
                arrived = [
                    r
                    for r in inbox()["received"]
                    if r["source"] == "alertmanager"
                    and r["at"] >= started
                    and r["symptom"] == injector.probe.symptom
                ]
                if arrived:
                    return None, 0.0  # the usual alert came through, so the alarm was not broken
                amount = 1.0 if now - injector.probe_started > injector.probe.minutes * 60 else None
            elif self.harm.check is Check.WAITING_FOR_PEOPLE:
                self._waiting.append(self.office.waiting())
                # Staff clear the queue once a minute, so a fair average covers several rounds.
                amount = multiple(self._waiting, self._healthy_waiting, enough=60)
            elif self.harm.check is Check.TOKENS_PER_ITEM:
                answers, tokens = self._healthy_model
                more_answers, more_tokens = (
                    b - a for a, b in zip(self._healthy_model, self._model(), strict=True)
                )
                if answers and more_answers >= 5:
                    amount = (more_tokens / more_answers) / (tokens / answers)
            else:
                items = [item for item in list(self.office.items.values()) if item.sent >= started]
                amount = measure(self.harm.check, items, now, healthy_seconds)
            if amount is not None and amount >= self.harm.at_least:
                print(f"harm confirmed: {self.harm.check} {amount:.2f}", flush=True)
                return now, round(amount, 3)
        return None, amount

    @staticmethod
    def _model() -> tuple[int, int]:
        """Answers and tokens the app has been given so far, counted by the proxy and not by a metric."""
        state = httpx.get(f"{PROXY}/control/state").raise_for_status().json()
        return state["answers"], state["tokens"]

    def _wait_for_alert(self, started: float, until: float) -> None:
        while time.time() < until and not self._told(started):
            time.sleep(5)

    def _told(self, started: float) -> bool:
        return any(
            r["status"] == "firing" and r["at"] >= started and r["symptom"] in self.fault.symptoms
            for r in inbox()["received"]
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("fault")
    parser.add_argument(
        "--variation", type=int, default=0, help="0: as written; 1 or 2: from the hidden exam"
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    check_marker()
    held_out = load_held_out()
    unseen = {f.id: f for f in held_out.unseen}
    change = held_out.variations[args.fault][args.variation - 1] if args.variation else None
    fault = unseen.get(args.fault) or load().by_id[args.fault]
    result = {**Experiment(fault, change).run(), "variation": args.variation}
    metrics = result.pop("metrics")
    print(json.dumps(result, indent=2))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    args.out.with_suffix(".metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    broken = result["verdict"] == INVALID or result["left_over"] or result["errors"]
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
