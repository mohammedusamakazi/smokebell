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
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from smokebell.catalogue import HealthyDay, load
from smokebell.harm import has_error
from testbed.apps import world
from testbed.world import APP, STANDIN, inbox, query, record, run_url

WARM_UP_MINUTES = 10  # ordinary traffic first, so that an app such as DocChase knows its regulars
SETTLE_SECONDS = 90  # time to finish the last items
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
    handled: int
    misread: int  # with a scan's reading errors these are normal; reported, not judged
    model: dict[str, int]
    inbox: dict[str, Any]
    missing_metrics: list[str]
    errors: list[str]
    left_to_staff: int = 0  # items that an app which never tries again may leave unread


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
    if result.handled < result.sent - result.left_to_staff:
        problems.append(f"only {result.handled} of {result.sent} documents were handled")
    return problems


class Day:
    def __init__(self, day: HealthyDay) -> None:
        self.day = day
        self.office = world()()

    def play(self) -> Result:
        office = self.office
        office.open()
        start = time.monotonic()
        event_at = start + (WARM_UP_MINUTES + self.day.minutes / 2) * 60
        event_done = self.day.event is None
        for offset, document in zip(schedule(self.day), office.documents, strict=False):
            while (left := start + offset - time.monotonic()) > 0:
                if not event_done and time.monotonic() >= event_at:
                    event_done = True
                    self._event()
                time.sleep(max(0.0, min(left, 1)))
            office.send(document)
        end = start + (WARM_UP_MINUTES + self.day.minutes) * 60 + SETTLE_SECONDS
        while time.monotonic() < end:
            time.sleep(1)
        office.close()
        return self._result()

    def _event(self) -> None:
        assert self.day.event is not None
        print(f"event: {self.day.event.action}", flush=True)
        if self.day.event.action == "one_model_error":
            httpx.post(f"{STANDIN}/control/fail-once").raise_for_status()
            return
        self._wait_until_idle()
        started = time.monotonic()
        subprocess.run(["testbed/compose.sh", "restart", "app", "worker"], check=True)
        while not self._healthy():
            time.sleep(1)
        took = time.monotonic() - started
        if took > self.day.event.max_seconds:
            self.office.errors.append(f"the restart took {took:.0f} s, so this was not a brief restart")

    def _wait_until_idle(self) -> None:
        """DocChase v1.1.0 loses a job whose worker restarts mid-job. That is fault F16, not a healthy day, so
        restart between jobs. No new work arrives meanwhile, because this runs in the sending thread."""
        for _ in range(60):
            if self.office.jobs("queued") + self.office.jobs("running") == 0:
                return
            time.sleep(2)
        self.office.errors.append("the worker was never idle, so there was no safe moment for the restart")

    @staticmethod
    def _healthy() -> bool:
        try:
            return httpx.get(f"{APP}/health", timeout=2).status_code == 200
        except httpx.HTTPError:
            return False

    def _result(self) -> Result:
        items = self.office.items.values()
        stats = httpx.get(f"{STANDIN}/control/stats").raise_for_status().json()
        return Result(
            sent=len(items),
            handled=sum(item.handled is not None for item in items),
            misread=sum(has_error(item) for item in items if item.fields is not None),
            model=stats,
            inbox=inbox(),
            missing_metrics=[name for name in METRICS if not query(f"count({name})")],
            errors=self.office.errors,
            left_to_staff=0 if self.office.tries_again else stats["failed_on_purpose"],
        )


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
    began = time.time()
    result = Day(day).play()
    problems = judge(day, result)
    summary = {
        "day": day.id,
        "app": world().name,
        "run": run_url(),
        "name": day.name,
        "quiet": not problems,
        "problems": problems,
        "sent": result.sent,
        "handled": result.handled,
        "misread": result.misread,
        "model": result.model,
        "inbox": result.inbox,
    }
    print(json.dumps(summary, indent=2))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(summary, indent=1), encoding="utf-8")
        args.out.with_suffix(".metrics.json").write_text(json.dumps(record(began)), encoding="utf-8")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
