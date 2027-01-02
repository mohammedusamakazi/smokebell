"""Metrics for an app that has none, read from its database with a read-only account.

The account can read statuses, counts and times, and no column that holds content (testbed/reader-*.sql).
Both apps use the same metric names, so that one set of alerts can watch either.
If the database cannot be read the scrape fails, so Prometheus shows `up == 0` instead of old numbers.

Model metrics follow the OpenTelemetry generative AI names, which are still changing; this file is the only
place that knows them.
"""

from __future__ import annotations

import os
import time
import urllib.request
from abc import abstractmethod
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import psycopg
from prometheus_client import CollectorRegistry, start_http_server
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, HistogramMetricFamily, Metric
from prometheus_client.registry import Collector

SECONDS = (1, 2.5, 5, 10, 20, 40, 80, 160, 320)
TOKENS = (64, 256, 1024, 4096, 16384)

Row = tuple[Any, ...]
Query = Callable[[str], list[Row]]


def _buckets(column: str, limits: tuple[float, ...]) -> str:
    return ", ".join(f"count(*) FILTER (WHERE {column} <= {limit})" for limit in limits)


# Failed calls are left out of the timings: DocChase stores 0 ms for them, so an outage would look fast.
CALLS_OK = f"""
    SELECT purpose, model, count(*), sum(latency_ms) / 1000.0, sum(output_tokens),
           {_buckets("latency_ms / 1000.0", SECONDS)}, {_buckets("output_tokens", TOKENS)}
    FROM model_calls WHERE ok GROUP BY purpose, model ORDER BY purpose, model"""
CALLS = "SELECT purpose, model, ok, count(*) FROM model_calls GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
JOBS = "SELECT status, count(*), coalesce(sum(greatest(attempts - 1, 0)), 0) FROM jobs GROUP BY status"
WAITING = """
    SELECT coalesce(max(extract(epoch FROM now() - run_at)), 0)
    FROM jobs WHERE status = 'queued' AND run_at <= now()"""
RUNNING = "SELECT id, attempts FROM jobs WHERE status = 'running'"
DOCUMENTS = "SELECT status, count(*) FROM documents GROUP BY status"
TYPES = "SELECT doc_type, count(*) FROM documents WHERE status <> 'pending' GROUP BY doc_type"
# One statement, so that all numbers describe the same moment.
DECIDED = """
    SELECT (SELECT count(*) FROM documents
              WHERE status NOT IN ('pending', 'needs_review', 'unreadable')),
           (SELECT count(*) FROM audit_log WHERE event = 'document_reviewed'),
           (SELECT count(DISTINCT document_id) FROM corrections)"""
PROPOSALS = "SELECT action_type, count(*) FROM proposals WHERE status = 'pending' GROUP BY action_type"

DOCUMENT_TYPES = (
    "purchase_bill",
    "sales_invoice",
    "expense_receipt",
    "bank_statement",
    "delivery_challan",
    "ra_bill",
    "other",
)
JOB_STATUSES = ("queued", "running", "done", "failed")
DOCUMENT_STATUSES = (
    "pending",
    "auto_accepted",
    "needs_review",
    "accepted",
    "rejected",
    "duplicate",
    "unreadable",
)


class AppCollector(Collector):
    """What every app has: a health check and a record of its model calls."""

    def __init__(
        self, query: Query, app_is_up: Callable[[], bool], clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._query = query
        self._app_is_up = app_is_up
        self._clock = clock
        self._running_since: dict[tuple[int, int], float] = {}

    def describe(self) -> Iterable[Metric]:
        return []  # otherwise registering would already need the database

    def collect(self) -> Iterator[Metric]:
        up = GaugeMetricFamily("smokebell_app_up", "1 if the app answers its health check")
        up.add_metric([], float(self._app_is_up()))
        yield up
        yield from self._model()
        yield from self._work()

    @abstractmethod
    def _work(self) -> Iterator[Metric]: ...

    def _oldest_running(self) -> float:
        """The apps do not store when a job started, so remember when it was first seen running."""
        now = self._clock()
        seen = {(job, attempt) for job, attempt in self._query(RUNNING)}
        self._running_since = {key: self._running_since.get(key, now) for key in seen}
        return max((now - since for since in self._running_since.values()), default=0.0)

    def _model(self) -> Iterator[Metric]:
        labels = ["gen_ai_operation_name", "gen_ai_request_model"]
        duration = HistogramMetricFamily(
            "gen_ai_client_operation_duration_seconds", "Time of successful model calls", labels=labels
        )
        tokens = HistogramMetricFamily(
            "gen_ai_client_token_usage", "Output tokens of successful model calls", labels=labels
        )
        for purpose, model, count, seconds, used, *counts in self._query(CALLS_OK):
            by_time, by_tokens = counts[: len(SECONDS)], counts[len(SECONDS) :]
            duration.add_metric(
                [purpose, model], _cumulative(SECONDS, by_time, count), sum_value=float(seconds)
            )
            tokens.add_metric([purpose, model], _cumulative(TOKENS, by_tokens, count), sum_value=float(used))
        yield duration
        yield tokens
        calls = CounterMetricFamily(
            "smokebell_model_calls", "Model calls by outcome", labels=[*labels, "outcome"]
        )
        for purpose, model, ok, count in self._query(CALLS):
            calls.add_metric([purpose, model, "ok" if ok else "error"], count)
        yield calls


class DocChaseCollector(AppCollector):
    def _work(self) -> Iterator[Metric]:
        rows = {status: (count, retries) for status, count, retries in self._query(JOBS)}
        jobs = GaugeMetricFamily("smokebell_jobs", "Jobs by status", labels=["status"])
        for status in JOB_STATUSES:  # always present, so a missing series means broken, not zero
            jobs.add_metric([status], rows.get(status, (0, 0))[0])
        yield jobs
        yield CounterMetricFamily(
            "smokebell_job_retries",
            "Times a job was tried again",
            value=float(sum(retries for _, retries in rows.values())),
        )
        yield GaugeMetricFamily(
            "smokebell_oldest_waiting_job_seconds",
            "How long the oldest due job has waited for a worker",
            value=float(self._query(WAITING)[0][0]),
        )
        yield GaugeMetricFamily(
            "smokebell_oldest_running_job_seconds",
            "How long the oldest running job has been seen running",
            value=self._oldest_running(),
        )
        documents = GaugeMetricFamily("smokebell_documents", "Documents by status", labels=["status"])
        found = {status: count for status, count in self._query(DOCUMENTS)}
        for status in DOCUMENT_STATUSES:
            documents.add_metric([status], found.get(status, 0))
        yield documents
        yield from self._answers()
        waiting = GaugeMetricFamily(
            "smokebell_approvals_waiting", "Actions waiting for a person", labels=["action"]
        )
        for action, count in self._query(PROPOSALS):
            waiting.add_metric([action], count)
        yield waiting

    def _answers(self) -> Iterator[Metric]:
        """Signs of wrong answers. Each could be right for one document; together they show a pattern.

        Both are gauges, because DocChase can move a document out of review without a recorded check,
        and a counter that goes down would look like a restart."""
        types = GaugeMetricFamily(
            "smokebell_documents_by_type",
            "Documents read so far, by the type they were given",
            labels=["type"],
        )
        found = {kind: count for kind, count in self._query(TYPES)}
        for kind in (*DOCUMENT_TYPES, *sorted(set(found) - set(DOCUMENT_TYPES))):
            types.add_metric([kind], found.get(kind, 0))
        yield types
        decided, reviewed, corrected = self._query(DECIDED)[0]
        outcome = GaugeMetricFamily(
            "smokebell_documents_by_decision",
            "Decided documents, by who decided and how",
            labels=["decision"],
        )
        outcome.add_metric(["app_alone"], max(decided - reviewed, 0))
        outcome.add_metric(["person_agreed"], max(reviewed - corrected, 0))
        outcome.add_metric(["person_corrected"], corrected)
        yield outcome


NOTES_FAILED = "SELECT count(*) FROM audit_log WHERE event = 'intake_failed'"
CASES = """
    SELECT (SELECT count(*) FROM claim_cases WHERE state = 'received'),
           (SELECT count(DISTINCT case_id) FROM proposals WHERE status = 'pending'),
           (SELECT count(*) FROM claim_cases WHERE state IN ('ready', 'sent', 'approved', 'closed'))"""
# What people decided about the readings of a note. One refusal is enough: that note was read wrongly.
JUDGED = """
    SELECT count(*) FILTER (WHERE NOT refused), count(*) FILTER (WHERE refused)
    FROM (SELECT bool_or(status = 'rejected') AS refused FROM proposals
          WHERE source = 'notes' AND status IN ('approved', 'executed', 'failed', 'rejected')
          GROUP BY case_id) AS judged"""


class ClaimMendCollector(AppCollector):
    """ClaimMend reads notes straight from a folder, so work that waits is a file, not a row."""

    def __init__(self, *args: Any, folder: Path, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._folder = folder

    def _waiting(self) -> list[float]:
        """Seconds that each file has been waiting. Names and contents are not used."""
        ages = []
        for kind in ("claims", "notes"):
            for entry in os.scandir(self._folder / kind):
                try:
                    if entry.is_file() and not entry.name.startswith("."):
                        ages.append(max(time.time() - entry.stat().st_mtime, 0.0))
                except FileNotFoundError:
                    pass  # taken this very moment
        return ages

    def _work(self) -> Iterator[Metric]:
        files = self._waiting()
        rows = {status: (count, retries) for status, count, retries in self._query(JOBS)}
        jobs = GaugeMetricFamily("smokebell_jobs", "Jobs and waiting files by status", labels=["status"])
        for status in JOB_STATUSES:
            waiting = len(files) if status == "queued" else 0
            jobs.add_metric([status], rows.get(status, (0, 0))[0] + waiting)
        yield jobs
        again = sum(retries for _, retries in rows.values()) + self._query(NOTES_FAILED)[0][0]
        yield CounterMetricFamily(
            "smokebell_job_retries",
            "Times a job or a file failed and will be tried again",
            value=float(again),
        )
        yield GaugeMetricFamily(
            "smokebell_oldest_waiting_job_seconds",
            "How long the oldest due job or file has waited for a worker",
            value=max([float(self._query(WAITING)[0][0]), *files]),
        )
        yield GaugeMetricFamily(
            "smokebell_oldest_running_job_seconds",
            "How long the oldest running job has been seen running",
            value=self._oldest_running(),
        )
        received, needs_review, ready = self._query(CASES)[0]
        documents = GaugeMetricFamily("smokebell_documents", "Claims by status", labels=["status"])
        for status, count in (("pending", received), ("needs_review", needs_review), ("accepted", ready)):
            documents.add_metric([status], count)
        yield documents
        agreed, refused = self._query(JUDGED)[0]
        outcome = GaugeMetricFamily(
            "smokebell_documents_by_decision", "Notes, by what people decided about them", labels=["decision"]
        )
        outcome.add_metric(["person_agreed"], agreed)
        outcome.add_metric(["person_corrected"], refused)
        yield outcome
        approvals = GaugeMetricFamily(
            "smokebell_approvals_waiting", "Actions waiting for a person", labels=["action"]
        )
        for action, count in self._query(PROPOSALS):
            approvals.add_metric([action], count)
        yield approvals


def _cumulative(limits: tuple[float, ...], counts: list[int], total: int) -> list[tuple[str, float]]:
    return [
        *((str(float(le)), float(n)) for le, n in zip(limits, counts, strict=True)),
        ("+Inf", float(total)),
    ]


def database(url: str) -> Query:
    def query(sql: str) -> list[Row]:
        with psycopg.connect(url, connect_timeout=5, options="-c statement_timeout=5000") as connection:
            return connection.execute(sql.encode()).fetchall()

    return query


def health_check(url: str) -> Callable[[], bool]:
    def is_up() -> bool:
        try:
            with urllib.request.urlopen(url, timeout=3) as response:
                return bool(response.status == 200)
        except OSError:
            return False

    return is_up


def build() -> AppCollector:
    query = database(os.environ["SMOKEBELL_DATABASE_URL"])
    healthy = health_check(os.environ["SMOKEBELL_HEALTH_URL"])
    if os.environ.get("SMOKEBELL_APP") == "claimmend":
        return ClaimMendCollector(query, healthy, folder=Path(os.environ["SMOKEBELL_FOLDER"]))
    return DocChaseCollector(query, healthy)


def serve(collector: Collector) -> None:
    registry = CollectorRegistry()
    registry.register(collector)
    _, thread = start_http_server(9300, registry=registry)
    thread.join()


if __name__ == "__main__":
    serve(build())
