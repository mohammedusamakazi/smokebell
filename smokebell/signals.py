"""Did any metric show the problem? This separates SILENT (an alert was missing) from BLIND (a metric was).

A signal shows a problem if it leaves the range seen on healthy days by a clear margin. The healthy range
comes from recorded runs, in signals/healthy.json.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from smokebell.draft import FEWEST
from smokebell.exporter import DOCUMENT_TYPES

Point = tuple[float, float]
WINDOW = 600.0  # seconds, as in the starter alerts
MARGIN = 1.25
# `up` is written by Prometheus itself, and the other one goes away whenever nothing waits.
COME_AND_GO = {"up", "smokebell_approvals_waiting"}


class Metrics:
    """One recorded run: what `query_range` returned for the app's metrics."""

    def __init__(self, series: list[dict[str, Any]]) -> None:
        self._series = [
            (s["metric"], [(float(t), float(v)) for t, v in s["values"] if v != "NaN"]) for s in series
        ]
        self.times = sorted({t for _, points in self._series for t, _ in points})

    def value(self, at: float, name: str, **labels: str) -> float:
        """The sum of the matching series at a moment: each one's last value in the minute before."""
        total = 0.0
        for metric, points in self._series:
            if metric.get("__name__") == name and all(metric.get(k) == v for k, v in labels.items()):
                recent = [v for t, v in points if at - 60 <= t <= at]
                total += recent[-1] if recent else 0.0
        return total

    def stopped(self, at: float) -> float:
        """How many metrics had arrived before, and have sent nothing in the last minute."""
        before, now = set(), set()
        for metric, points in self._series:
            if metric.get("__name__") in COME_AND_GO:
                continue
            if points and points[0][0] <= at:
                before.add(metric.get("__name__"))
            if any(at - 60 <= t <= at for t, _ in points):
                now.add(metric.get("__name__"))
        return float(len(before - now))

    def growth(self, at: float, name: str, **labels: str) -> float:
        """How much a counter grew over the window. A counter that restarts counts as no growth."""
        start = max(at - WINDOW, self.times[0])
        return max(0.0, self.value(at, name, **labels) - self.value(start, name, **labels))


@dataclass(frozen=True)
class Signal:
    name: str
    symptoms: frozenset[str]
    read: Callable[[Metrics, float], float]


def _ratio(top: float, bottom: float) -> float:
    return top / bottom if bottom else 0.0


def _share(metrics: Metrics, at: float, name: str, **labels: str) -> float:
    """Like the share an alert may use: nothing until there are enough items."""
    total = metrics.growth(at, name)
    return metrics.growth(at, name, **labels) / total if total >= FEWEST else 0.0


CALLS = "smokebell_model_calls_total"
SECONDS = "gen_ai_client_operation_duration_seconds"
TOKENS = "gen_ai_client_token_usage"
DECISIONS, TYPED = "smokebell_documents_by_decision", "smokebell_documents_by_type"

SIGNALS = [
    Signal(
        "share of failed model calls",
        frozenset({"model_errors", "model_unavailable"}),
        lambda m, t: _ratio(m.growth(t, CALLS, outcome="error"), m.growth(t, CALLS)),
    ),
    Signal(
        "seconds per model answer",
        frozenset({"model_slow"}),
        lambda m, t: _ratio(m.growth(t, f"{SECONDS}_sum"), m.growth(t, f"{SECONDS}_count")),
    ),
    Signal(
        "tokens per model answer",
        frozenset({"model_cost"}),
        lambda m, t: _ratio(m.growth(t, f"{TOKENS}_sum"), m.growth(t, f"{TOKENS}_count")),
    ),
    Signal(
        "jobs given up",
        frozenset({"work_failing"}),
        lambda m, t: m.growth(t, "smokebell_jobs", status="failed"),
    ),
    Signal(
        "jobs tried again",
        frozenset({"work_failing"}),
        lambda m, t: m.growth(t, "smokebell_job_retries_total"),
    ),
    Signal(
        "age of the oldest waiting job",
        frozenset({"work_stuck"}),
        lambda m, t: m.value(t, "smokebell_oldest_waiting_job_seconds"),
    ),
    Signal(
        "age of the oldest running job",
        frozenset({"work_stuck"}),
        lambda m, t: m.value(t, "smokebell_oldest_running_job_seconds"),
    ),
    Signal(
        "share of documents a person had to correct",
        frozenset({"answer_quality", "review_overload"}),
        lambda m, t: _share(m, t, DECISIONS, decision="person_corrected"),
    ),
    Signal(
        "share of the most common document type",
        frozenset({"answer_quality"}),
        lambda m, t: max(_share(m, t, TYPED, type=k) for k in DOCUMENT_TYPES),
    ),
    Signal(
        "documents waiting for a person",
        frozenset({"review_overload"}),
        lambda m, t: m.value(t, "smokebell_documents", status="needs_review"),
    ),
    Signal(
        "actions waiting for a person",
        frozenset({"review_overload"}),
        lambda m, t: m.value(t, "smokebell_approvals_waiting"),
    ),
    Signal(
        "metrics that stopped arriving",
        frozenset({"monitoring_broken"}),
        lambda m, t: m.stopped(t),
    ),
]


def highest(metrics: Metrics, start: float, end: float) -> dict[str, float]:
    """The highest value of every signal between two moments."""
    moments = [t for t in metrics.times if start <= t <= end]
    return {s.name: max((s.read(metrics, t) for t in moments), default=0.0) for s in SIGNALS}


def showing(symptoms: list[str], during: dict[str, float], healthy: dict[str, float]) -> list[str]:
    """The signals that could have told somebody about these symptoms, and did move."""
    return [
        s.name for s in SIGNALS if s.symptoms & set(symptoms) and during[s.name] > healthy[s.name] * MARGIN
    ]
