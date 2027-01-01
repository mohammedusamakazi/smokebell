"""Causes one fault in the running test environment, confirms real harm, and waits for the right alert.

    python -m testbed.run_fault F16 --out results/faults/F16.json

The fault is always removed again, and the run fails if anything of it is left. A missed alert is a result,
not a failure: the command exits with an error only if the experiment itself did not work.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from smokebell.catalogue import START_AFTER, Check, Fault, Params, load, load_held_out, settings
from smokebell.harm import has_error, measure
from smokebell.score import INVALID, score
from smokebell.signals import Metrics, highest, showing
from testbed.office import PROXY, WORK, Office, inbox, record, run_url

APP = "docchase"
ITEMS_PER_MINUTE = 4
HARM_MINUTES = 20  # a fault that has hurt nobody by then is INVALID
EXTRA_MINUTES = 5  # after the time limit, to tell LATE from never
PROBE_MINUTES = 12  # the starter alert for waiting work needs about 10
DOCUMENTS = (30 + HARM_MINUTES + 30 + EXTRA_MINUTES) * ITEMS_PER_MINUTE
HEALTHY = Path("signals/healthy.json")


def compose(*args: str) -> str:
    return subprocess.run(["testbed/compose.sh", *args], check=True, capture_output=True, text=True).stdout


def check_marker() -> None:
    """Refuses to break anything that our own test environment did not start (T1 in docs/threat-model.md)."""
    for service in ("ollama", "worker", "alertmanager"):
        marked = ["--filter", "label=smokebell.test-environment=yes"]
        named = ["--filter", f"label=com.docker.compose.service={service}"]
        found = subprocess.run(
            ["docker", "ps", "-q", *marked, *named], check=True, capture_output=True, text=True
        )
        if len(found.stdout.split()) != 1:
            raise SystemExit(f"no marked test container for {service!r}: this is not the test environment")


def running(service: str) -> bool:
    return service in compose("ps", "--services", "--status", "running").split()


# ---------------------------------------------------------------- causing and removing faults


class Injector:
    """Starts a fault and knows how to remove it. `problems` lists anything left behind."""

    def __init__(self, fault: Fault, params: Params, office: Office, minutes: float) -> None:
        self.fault, self.params, self.office, self.minutes = fault, params, office, minutes
        self.probe_started: float | None = None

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
                self.probe_started = time.time()  # and now something that should raise an alert
                compose("stop", "worker")
            case _:
                raise NotImplementedError(f"{point}/{action} comes in a later phase")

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
        if point == "model_proxy":
            httpx.post(f"{PROXY}/control/stop").raise_for_status()
        if point == "alertmanager":
            self._alertmanager(lambda config: config)
        compose("start", "worker")
        problems = []
        if httpx.get(f"{PROXY}/control/state").raise_for_status().json()["running"]:
            problems.append("the proxy is still changing answers")
        if not running("worker"):
            problems.append("the worker is still stopped")
        return problems


# ---------------------------------------------------------------- the experiment


class Experiment:
    def __init__(self, fault: Fault, change: Params | None = None) -> None:
        self.fault = fault
        self.params = settings(fault, change)
        self.start_after = float(self.params.pop(START_AFTER)) * 60
        self.harm = fault.harms[APP]  # type: ignore[index]
        self.office = Office()
        self._sending = threading.Event()

    def _send(self) -> None:
        for document in self.office.documents:
            if self._sending.wait(60 / ITEMS_PER_MINUTE):
                return
            self.office.send(document)

    def run(self) -> dict[str, Any]:
        began = time.time()
        self.office.open()
        traffic = threading.Thread(target=self._send, daemon=True)
        traffic.start()
        time.sleep(self.start_after)

        before = list(self.office.items.values())
        waits = [item.handled - item.sent for item in before if item.handled is not None]
        healthy_seconds = statistics.median(waits) if waits else 0.0
        budget = self.fault.budget_minutes + EXTRA_MINUTES
        injector = Injector(self.fault, self.params, self.office, HARM_MINUTES + budget)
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
        healthy = json.loads(HEALTHY.read_text(encoding="utf-8"))["highest"]
        moved = showing(self.fault.symptoms, during, healthy)
        received = inbox()["received"]
        result = score(self.fault, started, harmed, [r for r in received if r["at"] <= ended], moved)
        return {
            "fault": self.fault.id,
            "run": run_url(),
            "app": APP,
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
        while time.time() - started < HARM_MINUTES * 60:
            time.sleep(5)
            now = time.time()
            if self.harm.check is Check.PROBE_ALERT_LOST:
                assert injector.probe_started is not None
                arrived = [
                    r for r in inbox()["received"] if r["source"] == "alertmanager" and r["at"] >= started
                ]
                if arrived:
                    return None, 0.0  # the alert came through, so the alarm was not broken
                amount = 1.0 if now - injector.probe_started > PROBE_MINUTES * 60 else None
            else:
                items = [item for item in list(self.office.items.values()) if item.sent >= started]
                amount = measure(self.harm.check, items, now, healthy_seconds)
            if amount is not None and amount >= self.harm.at_least:
                print(f"harm confirmed: {self.harm.check} {amount:.2f}", flush=True)
                return now, round(amount, 3)
        return None, amount

    def _wait_for_alert(self, started: float, until: float) -> None:
        while time.time() < until:
            for r in inbox()["received"]:
                if r["status"] == "firing" and r["at"] >= started and r["symptom"] in self.fault.symptoms:
                    return
            time.sleep(5)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("fault")
    parser.add_argument(
        "--variation", type=int, default=0, help="0: as written; 1 or 2: from the hidden exam"
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    check_marker()
    change = load_held_out().variations[args.fault][args.variation - 1] if args.variation else None
    result = {**Experiment(load().by_id[args.fault], change).run(), "variation": args.variation}
    metrics = result.pop("metrics")
    print(json.dumps(result, indent=2))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    args.out.with_suffix(".metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    broken = result["verdict"] == INVALID or result["left_over"] or result["errors"]
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
