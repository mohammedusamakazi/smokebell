"""Plays one healthy day against the running test environment. Any alert is a false alarm.

    python -m testbed.run_day H3 --prepare   # prints the arguments for up.sh
    python -m testbed.run_day H3 --out results/H3.json

Quiet is only good news if the day really happened. So the run also fails if work did not get done, a metric
is missing, or the heartbeat did not come through.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from smokebell.catalogue import HealthyDay, load

WARM_UP_MINUTES = 10  # ordinary traffic first, so that DocChase knows its regular suppliers
SETTLE_SECONDS = 90  # time to finish the last items
WORK = Path(".local/work")
APP, SIMULATOR, MODEL = "http://localhost:8000", "http://localhost:8090", "http://localhost:11434"
PROMETHEUS, INBOX = "http://localhost:9090", "http://localhost:9400"
ITEM_CODES = {
    "bank_statement": "bank_statement",
    "purchase_bill": "purchase_bills",
    "sales_invoice": "sales_register",
    "expense_receipt": "expense_receipts",
}
METRICS = [
    "smokebell_app_up",
    "smokebell_model_calls_total",
    "gen_ai_client_operation_duration_seconds_count",
    "gen_ai_client_token_usage_count",
    "smokebell_jobs",
    "smokebell_job_retries_total",
    "smokebell_oldest_waiting_job_seconds",
    "smokebell_oldest_running_job_seconds",
    "smokebell_documents",
]


def schedule(day: HealthyDay) -> list[float]:
    """When each document is sent, in seconds from the start of the warm-up."""
    normal = day.traffic.items_per_minute or 4.0  # a quiet night still has a normal evening before it
    times = [n * 60 / normal for n in range(int(WARM_UP_MINUTES * normal))]
    rate = day.traffic.items_per_minute
    at, end = WARM_UP_MINUTES * 60.0, (WARM_UP_MINUTES + day.minutes) * 60.0
    rush_starts = at + 5 * 60
    rush_ends = rush_starts + (day.traffic.rush_minutes or 0) * 60
    while rate and at < end:
        times.append(at)
        factor = (day.traffic.rush_factor or 1.0) if rush_starts <= at < rush_ends else 1.0
        at += 60 / (rate * factor)
    return times


@dataclass
class Result:
    sent: int
    states: dict[str, int]  # document status -> count
    model: dict[str, int]
    inbox: dict[str, Any]
    missing_metrics: list[str]
    errors: list[str]


def judge(day: HealthyDay, result: Result) -> list[str]:
    problems = list(result.errors)
    for alert in result.inbox["received"]:
        problems.append(f"NOISY: {alert['name']} ({alert['symptom']}) {alert['status']}: {alert['summary']}")
    if result.inbox["heartbeats"] < day.minutes // 2 or result.inbox["seconds_since_heartbeat"] > 180:
        problems.append("the heartbeat did not come through, so silence proves nothing")
    if result.missing_metrics:
        problems.append(f"metrics missing: {', '.join(result.missing_metrics)}")
    if result.model["unknown"]:
        problems.append(f"the stand-in model did not know {result.model['unknown']} documents")
    expected_failures = day.event.times if day.event and day.event.action == "one_model_error" else 0
    if result.model["failed_on_purpose"] != expected_failures:
        problems.append(f"{result.model['failed_on_purpose']} model errors, expected {expected_failures}")
    handled = sum(count for state, count in result.states.items() if state != "pending")
    if handled < result.sent:
        problems.append(f"only {handled} of {result.sent} documents were handled")
    return problems


class Day:
    def __init__(self, day: HealthyDay) -> None:
        self.day = day
        self.documents = json.loads((WORK / "documents.json").read_text(encoding="utf-8"))
        self.by_name = {d["filename"]: d for d in self.documents}
        self.app = httpx.Client(base_url=APP, timeout=30)
        self.errors: list[str] = []
        self.stop = threading.Event()
        self.sent = 0

    def play(self) -> Result:
        self._login()
        self.app.post("/api/periods", json={"period": "2026-11"}).raise_for_status()
        staff = threading.Thread(target=self._staff, daemon=True)
        staff.start()
        start = time.monotonic()
        event_at = start + (WARM_UP_MINUTES + self.day.minutes / 2) * 60
        event_done = self.day.event is None
        with httpx.Client(base_url=SIMULATOR, timeout=60) as simulator:
            for offset, document in zip(schedule(self.day), self.documents, strict=False):
                while (left := start + offset - time.monotonic()) > 0:
                    if not event_done and time.monotonic() >= event_at:
                        event_done = True
                        self._event()
                    time.sleep(min(left, 1))
                self._send(simulator, document)
        end = start + (WARM_UP_MINUTES + self.day.minutes) * 60 + SETTLE_SECONDS
        while time.monotonic() < end:
            time.sleep(1)
        self.stop.set()
        staff.join(timeout=60)
        return self._result()

    def _login(self) -> None:
        credentials = {"username": "owner", "password": "demo-owner-password"}  # DocChase's public demo login
        self.app.post("/api/auth/login", json=credentials).raise_for_status()

    def _send(self, simulator: httpx.Client, document: dict[str, Any]) -> None:
        file = (document["filename"], (WORK / document["filename"]).read_bytes(), document["media_type"])
        for _ in range(30):  # WhatsApp delivers again when the business does not answer
            response = simulator.post("/sim/send", data={"phone": document["phone"]}, files={"file": file})
            if response.is_success and response.json()["status"] == 200:
                self.sent += 1
                return
            time.sleep(3)
        self.errors.append(f"{document['filename']} could not be delivered")

    def _event(self) -> None:
        assert self.day.event is not None
        print(f"event: {self.day.event.action}", flush=True)
        if self.day.event.action == "one_model_error":
            httpx.post(f"{MODEL}/control/fail-once").raise_for_status()
            return
        self._wait_until_idle()
        started = time.monotonic()
        subprocess.run(["testbed/compose.sh", "restart", "app", "worker"], check=True)
        while not self._healthy():
            time.sleep(1)
        took = time.monotonic() - started
        if took > self.day.event.max_seconds:
            self.errors.append(f"the restart took {took:.0f} s, so this was not a brief restart")

    def _wait_until_idle(self) -> None:
        """DocChase v1.1.0 loses a job whose worker restarts mid-job. That is fault F16, not a healthy day, so
        restart between jobs. No new work arrives meanwhile, because this runs in the sending thread."""
        busy = "SELECT count(*) FROM jobs WHERE status IN ('queued', 'running')"
        command = ["testbed/compose.sh", "exec", "-T", "postgres", "psql", "-U", "docchase", "-tAc", busy]
        for _ in range(60):
            if subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip() == "0":
                return
            time.sleep(2)
        self.errors.append("the worker was never idle, so there was no safe moment for the restart")

    @staticmethod
    def _healthy() -> bool:
        try:
            return httpx.get(f"{APP}/health", timeout=2).status_code == 200
        except httpx.HTTPError:
            return False

    def _staff(self) -> None:
        """The office: once a minute, somebody checks the documents and approvals that are waiting."""
        while not self.stop.wait(60):
            try:
                self._review()
            except httpx.HTTPError as exc:  # the app may be restarting; people try again later
                print(f"staff: {exc}", flush=True)

    def _review(self) -> None:
        queue = self.app.get("/api/review").raise_for_status().json()
        for row in queue["documents"]:
            known = self.by_name[row["filename"]]
            self.app.post(
                f"/api/documents/{row['id']}/review",
                json={
                    "fields": known["truth"],
                    "item_code": ITEM_CODES.get(known["doc_type"]),
                    "accept": True,
                },
            ).raise_for_status()
        for proposal in queue["approvals"]:
            self.app.post(
                f"/api/proposals/{proposal['id']}/decision", json={"approve": True}
            ).raise_for_status()

    def _result(self) -> Result:
        documents = _query("max by (status) (smokebell_documents)")
        missing = [name for name in METRICS if not _query(f"count({name})")]
        return Result(
            sent=self.sent,
            states={r["metric"]["status"]: int(float(r["value"][1])) for r in documents},
            model=httpx.get(f"{MODEL}/control/stats").raise_for_status().json(),
            inbox=httpx.get(f"{INBOX}/inbox").raise_for_status().json(),
            missing_metrics=missing,
            errors=self.errors,
        )


def _query(expression: str) -> list[dict[str, Any]]:
    response = httpx.get(f"{PROMETHEUS}/api/v1/query", params={"query": expression}).raise_for_status()
    found: list[dict[str, Any]] = response.json()["data"]["result"]
    return found


def record(minutes: int) -> list[dict[str, Any]]:
    """Every metric of the day, so later rules can be replayed against it without running it again."""
    now = time.time()
    response = httpx.get(
        f"{PROMETHEUS}/api/v1/query_range",
        params={"query": '{job="app"}', "start": now - minutes * 60, "end": now, "step": 15},
        timeout=60,
    ).raise_for_status()
    series: list[dict[str, Any]] = response.json()["data"]["result"]
    return series


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("day")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    day = {d.id: d for d in load().healthy_days}[args.day]
    if args.prepare:
        ordinary = int(WARM_UP_MINUTES * (day.traffic.items_per_minute or 4))
        print(len(schedule(day)), day.traffic.unusual_share or 0.0, ordinary)
        return 0
    result = Day(day).play()
    problems = judge(day, result)
    summary = {
        "day": day.id,
        "name": day.name,
        "quiet": not problems,
        "problems": problems,
        "sent": result.sent,
        "documents": result.states,
        "model": result.model,
        "inbox": result.inbox,
    }
    print(json.dumps(summary, indent=2))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(summary, indent=1), encoding="utf-8")
        metrics = record(WARM_UP_MINUTES + day.minutes + 5)
        args.out.with_suffix(".metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
