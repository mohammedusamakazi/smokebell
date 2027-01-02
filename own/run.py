"""Causes each failure in a test copy of your app and reports whether the right alert arrived in time.

    python -m own.run --config smokebell.yaml --out smokebell-report

Your app must reach its model through port 9401, and your Alertmanager must send to port 9402/alerts.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx
import uvicorn

from own.config import MODEL_FAILURES, Config, Failure, load
from own.proxy import AnyProxy
from own.proxy import create_app as proxy_app
from smokebell.inbox import Inbox
from smokebell.inbox import create_app as inbox_app

PROXY_PORT, INBOX_PORT = 9401, 9402
LOOK_EVERY = 5.0
MARKER = "label=smokebell.test-environment=yes"


class Broken(RuntimeError):
    """The experiment itself went wrong, so it says nothing about the alerts."""


@dataclass(frozen=True)
class Result:
    failure: str
    verdict: str  # DETECTED | LATE | MISSED | INVALID
    minutes: float | None  # from the first harm to the alert; negative if the alert was first
    within_minutes: float
    what: str


class Surroundings(Protocol):
    """Everything outside this file, so that the rules below can be tested without waiting."""

    def now(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...
    def harmed(self) -> bool: ...
    def received(self) -> list[dict[str, Any]]: ...
    def cause(self, failure: Failure, minutes: float) -> Callable[[], None]: ...
    def complaints(self) -> list[str]: ...


def firing(received: list[dict[str, Any]]) -> list[str]:
    last = {r["name"]: r["status"] for r in received}
    return sorted(name for name, status in last.items() if status == "firing")


class Experiment:
    def __init__(self, config: Config, around: Surroundings) -> None:
        self.config, self.around = config, around
        self.results: list[Result] = []  # kept here, so that they survive a broken experiment

    def run(self) -> None:
        self._healthy()
        for failure in self.config.failures:
            self.results.append(self._one(failure))
            print(f"{failure.name}: {self.results[-1].verdict}", flush=True)
            self._recover(failure)

    def _healthy(self) -> None:
        end = self.around.now() + self.config.healthy_minutes * 60
        while self.around.now() < end:
            self.around.sleep(LOOK_EVERY)
            self._check()
            if alerts := firing(self.around.received()):
                raise Broken(f"{', '.join(alerts)} fired while nothing was wrong")
        if self.around.harmed():
            raise Broken("your `harmed` command reports harm although nothing was broken")

    def _check(self) -> None:
        if complaints := self.around.complaints():
            raise Broken(complaints[0])

    def _one(self, failure: Failure) -> Result:
        config, around = self.config, self.around
        before = len(around.received())
        started, harm = around.now(), None
        undo = around.cause(failure, config.harm_minutes + failure.within_minutes + 5)
        try:
            while harm is None and around.now() - started < config.harm_minutes * 60:
                around.sleep(LOOK_EVERY)
                self._check()
                harm = around.now() if around.harmed() else None
            if harm is None:
                return self._result(failure, "INVALID", None, "It harmed nobody that we could see")
            # A little longer than allowed, to tell a late alert from one that never comes.
            end = harm + (failure.within_minutes * 1.25 + 1) * 60
            while True:
                new = [r for r in around.received()[before:] if r["status"] == "firing"]
                if right := next((r for r in new if r["name"] in failure.alerts), None):
                    minutes = round((right["at"] - harm) / 60, 1)
                    in_time = minutes <= failure.within_minutes
                    return self._result(failure, "DETECTED" if in_time else "LATE", minutes, right["name"])
                if around.now() >= end:
                    break
                around.sleep(LOOK_EVERY)
        finally:
            undo()
        others = ", ".join(sorted({r["name"] for r in new}))
        return self._result(
            failure, "MISSED", None, f"Only {others}, which you did not list" if others else "No alert at all"
        )

    def _recover(self, failure: Failure) -> None:
        """The next failure needs a healthy start."""
        end = self.around.now() + self.config.recover_minutes * 60
        while self.around.harmed() or firing(self.around.received()):
            if self.around.now() >= end:
                raise Broken(f"the app or its alerts did not recover from {failure.name}")
            self.around.sleep(LOOK_EVERY)

    @staticmethod
    def _result(failure: Failure, verdict: str, minutes: float | None, what: str) -> Result:
        return Result(failure.name, verdict, minutes, failure.within_minutes, what)


def report(results: list[Result], broken: str | None = None) -> str:
    scored = [r for r in results if r.verdict != "INVALID"]
    good = sum(r.verdict == "DETECTED" for r in scored)
    lines = ["# SmokeBell", ""]
    if broken:
        lines += [f"**The experiment broke: {broken}.** What follows is incomplete.", ""]
    lines += [
        f"**{good} of {len(scored)}** failures were noticed in time.",
        "",
        "| Failure | Result | After the first harm | Allowed | What arrived |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        if r.minutes is None:
            after = "never" if r.verdict == "MISSED" else "not scored"
        else:
            after = "before any harm" if r.minutes < 0 else f"{r.minutes:g} min"
        lines.append(f"| {r.failure} | **{r.verdict}** | {after} | {r.within_minutes:g} min | {r.what} |")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- the real surroundings


def shell(command: str, timeout: float = 60) -> int:
    """Your own commands from your own file, run like a step of your workflow."""
    try:
        return subprocess.run(["bash", "-c", command], timeout=timeout, stdout=subprocess.DEVNULL).returncode
    except subprocess.TimeoutExpired:
        return 124


class Copy:
    def __init__(self, config: Config) -> None:
        self._config = config
        self._proxy = AnyProxy()
        self._inbox = Inbox(silence=float("inf"))
        self._complaints: list[str] = []
        self._over = threading.Event()
        model = httpx.AsyncClient(base_url=config.model_url, timeout=300)
        self._serve(proxy_app(self._proxy, model, self._complaints), PROXY_PORT)
        self._serve(inbox_app(self._inbox), INBOX_PORT)

    @staticmethod
    def _serve(app: Any, port: int) -> None:
        # Containers reach the runner through its network address, so 127.0.0.1 would not do.
        server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning"))  # noqa: S104
        threading.Thread(target=server.run, daemon=True).start()
        for _ in range(100):
            if server.started:
                return
            time.sleep(0.1)
        raise Broken(f"port {port} is not free")

    def open(self) -> None:
        if self._config.start and (code := shell(self._config.start, timeout=1200)):
            raise Broken(f"your `start` command failed with code {code}")
        threading.Thread(target=self._send, daemon=True).start()

    def close(self) -> None:
        self._over.set()
        if self._config.stop:
            shell(self._config.stop, timeout=300)

    def _send(self) -> None:
        while not self._over.is_set():
            shell(self._config.send.command)  # may fail while the app is broken, which is the point
            self._over.wait(self._config.send.every_seconds)

    def now(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def harmed(self) -> bool:
        code = shell(self._config.harmed)
        if code not in (0, 1):
            raise Broken(f"your `harmed` command ended with code {code}, expected 0 or 1")
        return code == 0

    def received(self) -> list[dict[str, Any]]:
        received: list[dict[str, Any]] = self._inbox.contents()["received"]
        return received

    def complaints(self) -> list[str]:
        return self._complaints

    def cause(self, failure: Failure, minutes: float) -> Callable[[], None]:
        if failure.container is None:
            action, params = MODEL_FAILURES[failure.cause]
            self._proxy.start(action, params, minutes)
            return self._proxy.stop
        container = find(failure.container)
        subprocess.run(["docker", "stop", container], check=True, capture_output=True)
        return lambda: docker_start(container)


def docker_start(container: str) -> None:
    subprocess.run(["docker", "start", container], check=True, capture_output=True)


def find(service: str) -> str:
    """Only a container that you marked yourself is ever stopped."""
    named = f"label=com.docker.compose.service={service}"
    command = ["docker", "ps", "-q", "--filter", MARKER, "--filter", named]
    found = subprocess.run(command, check=True, capture_output=True, text=True).stdout.split()
    if len(found) != 1:
        raise Broken(f"{len(found)} running containers of {service!r} carry {MARKER}, expected one")
    return found[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("smokebell.yaml"))
    parser.add_argument("--out", type=Path, default=Path("smokebell-report"))
    parser.add_argument("--allow-missed", action="store_true", help="succeed although an alert is missing")
    parser.add_argument("--test-copy", action="store_true", help="I promise that this is not production")
    args = parser.parse_args()
    if os.environ.get("CI") != "true" and not args.test_copy:
        raise SystemExit("this breaks the app on purpose: run it in CI, or add --test-copy")
    config = load(args.config)
    broken = None
    copy = Copy(config)
    experiment = Experiment(config, copy)
    try:
        copy.open()
        experiment.run()
    except Broken as exc:
        broken = str(exc)
    finally:
        copy.close()
    results = experiment.results
    text = report(results, broken)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.md").write_text(text, encoding="utf-8")
    (args.out / "report.json").write_text(
        json.dumps({"broken": broken, "results": [asdict(r) for r in results]}, indent=1), encoding="utf-8"
    )
    print(text)
    if broken:
        return 2
    return 0 if args.allow_missed or all(r.verdict == "DETECTED" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
