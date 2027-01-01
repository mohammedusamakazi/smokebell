"""What the AI may write: one alert, in fixed fields. Code turns it into PromQL, so a draft can neither use an
unknown metric nor contain an expensive or hidden query (T5, T10 and T11 in docs/threat-model.md)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Kind(StrEnum):
    GAUGE = "gauge"
    COUNTER = "counter"
    TOTAL = "running total"  # only grows, apart from small corrections, so it is stored as a gauge
    HISTOGRAM = "histogram"


class Reading(StrEnum):
    NOW = "now"
    INCREASE = "increase"
    SHARE = "share"
    LARGEST_SHARE = "largest_share"
    AVERAGE = "average"


def plain(value: float) -> str:
    """Three digits, never as 1.05e+03: a small model read that as 1.05."""
    return f"{float(f'{value:.3g}'):.15g}"


FEWEST = 5  # a share needs at least this many items in its window

READINGS = {
    Kind.GAUGE: {Reading.NOW, Reading.INCREASE},
    Kind.TOTAL: {Reading.INCREASE, Reading.SHARE, Reading.LARGEST_SHARE},
    Kind.COUNTER: {Reading.INCREASE, Reading.SHARE, Reading.LARGEST_SHARE},
    Kind.HISTOGRAM: {Reading.AVERAGE},
}


@dataclass(frozen=True)
class MetricInfo:
    kind: Kind
    help: str
    labels: dict[str, list[str]] = field(default_factory=dict)
    alike: bool = False  # any of the label values could be the one a problem shows up in


MISSING = "missing_metrics"  # not collected but counted, so that an alert can watch the metrics themselves
METRICS = {
    "smokebell_app_up": MetricInfo(Kind.GAUGE, "1 if the app answers its health check, otherwise 0"),
    "smokebell_model_calls_total": MetricInfo(
        Kind.COUNTER, "Calls from the app to its AI model", {"outcome": ["ok", "error"]}
    ),
    "gen_ai_client_operation_duration_seconds": MetricInfo(
        Kind.HISTOGRAM, "Seconds the model took for each successful answer"
    ),
    "gen_ai_client_token_usage": MetricInfo(Kind.HISTOGRAM, "Output tokens of each successful model answer"),
    "smokebell_jobs": MetricInfo(
        Kind.GAUGE, "Background jobs by status", {"status": ["queued", "running", "done", "failed"]}
    ),
    "smokebell_job_retries_total": MetricInfo(Kind.COUNTER, "Times a job was tried again"),
    "smokebell_oldest_waiting_job_seconds": MetricInfo(
        Kind.GAUGE, "Seconds the oldest due job has waited for a worker"
    ),
    "smokebell_oldest_running_job_seconds": MetricInfo(
        Kind.GAUGE, "Seconds the oldest running job has been running"
    ),
    "smokebell_documents": MetricInfo(
        Kind.GAUGE,
        "Documents by status",
        {
            "status": [
                "pending",
                "needs_review",
                "auto_accepted",
                "accepted",
                "rejected",
                "duplicate",
                "unreadable",
            ]
        },
    ),
    "smokebell_documents_by_type": MetricInfo(
        Kind.TOTAL,
        "Documents read so far, by the type the AI model gave them",
        {
            "type": [
                "purchase_bill",
                "sales_invoice",
                "expense_receipt",
                "bank_statement",
                "delivery_challan",
                "ra_bill",
                "other",
            ]
        },
        alike=True,
    ),
    "smokebell_documents_by_decision": MetricInfo(
        Kind.TOTAL,
        "Decided documents: by the app alone, or by a person who agreed or had to correct it",
        {"decision": ["app_alone", "person_agreed", "person_corrected"]},
    ),
    "smokebell_approvals_waiting": MetricInfo(Kind.GAUGE, "Actions waiting for a person to approve them"),
    MISSING: MetricInfo(Kind.GAUGE, "How many of the metrics in this list have stopped arriving"),
}


def _missing() -> str:
    """Any of them, whichever it is: the next one to disappear will be another. Approvals are left out: that
    metric goes away whenever nothing waits."""
    always = [
        f"{name}_count" if info.kind is Kind.HISTOGRAM else name
        for name, info in METRICS.items()
        if name not in (MISSING, "smokebell_approvals_waiting")
    ]
    return f'{len(always)} - count(count by (__name__) ({{__name__=~"{"|".join(always)}"}}))'


class Draft(BaseModel):
    """One alert as the model proposes it."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(pattern=r"^[A-Z][A-Za-z]{3,39}$")
    metric: str
    label_value: str = Field("", max_length=40)
    reading: Reading
    window_minutes: int = Field(ge=5, le=30)
    above: float = Field(ge=0, allow_inf_nan=False)
    for_minutes: int = Field(ge=0, le=15)
    symptom: str
    # No digits: the limit is in the rule, and a model that repeats it in words may get it wrong.
    summary: str = Field(min_length=10, max_length=140, pattern=r"^[^\n{}0-9]+$")
    first_check: str = Field(min_length=10, max_length=140, pattern=r"^[^\n{}0-9]+$")

    @model_validator(mode="after")
    def _makes_sense(self) -> Draft:
        info = METRICS.get(self.metric)
        if info is None:
            raise ValueError(f"unknown metric {self.metric!r}")
        if self.reading not in READINGS[info.kind]:
            allowed = " or ".join(sorted(READINGS[info.kind]))
            raise ValueError(f"{self.metric} is a {info.kind}, so its reading must be {allowed}")
        values = [v for found in info.labels.values() for v in found]
        if self.label_value and self.label_value not in values:
            raise ValueError(f"{self.metric} has no label value {self.label_value!r}; use {values or 'none'}")
        if self.reading is Reading.SHARE and not self.label_value:
            raise ValueError("a share needs a label value")
        if self.metric == MISSING and self.reading is not Reading.NOW:
            raise ValueError(f"{MISSING} can only be read now")
        if self.reading is Reading.LARGEST_SHARE and (self.label_value or not info.labels):
            raise ValueError("largest_share needs a metric with label values, and label_value must be empty")
        return self

    @property
    def value(self) -> str:
        if self.metric == MISSING and self.reading is Reading.NOW:
            return f"({_missing()})"
        labels = METRICS[self.metric].labels
        only = f'{{{next(iter(labels))}="{self.label_value}"}}' if self.label_value else ""
        window = f"[{self.window_minutes}m]"
        grow = "increase" if METRICS[self.metric].kind is Kind.COUNTER else "delta"
        match self.reading:
            case Reading.NOW:
                value = f"sum({self.metric}{only})"
            case Reading.INCREASE:
                value = f"sum({grow}({self.metric}{only}{window}))"
            case Reading.SHARE:
                part, whole = (f"sum({grow}({self.metric}{x}{window}))" for x in (only, ""))
                value = f"{part} / {whole}"
            case Reading.LARGEST_SHARE:
                each = f"{grow}({self.metric}{window})"
                value = f"max(sum by ({next(iter(labels))}) ({each})) / sum({each})"
            case Reading.AVERAGE:
                value = f"sum(rate({self.metric}_sum{window})) / sum(rate({self.metric}_count{window}))"
        if self.reading in (Reading.SHARE, Reading.LARGEST_SHARE):
            # A share of two or three items means nothing, and would fire on every quiet night.
            all_of = f"sum({grow}({self.metric}{window}))"
            return f"({value} and {all_of} >= {FEWEST})"
        return value

    @property
    def expr(self) -> str:
        return f"{self.value} > {self.above:.15g}"

    def rule(self) -> dict[str, Any]:
        return {
            "alert": self.name,
            "expr": self.expr,
            "for": f"{self.for_minutes}m",
            # Always a ticket: test traffic cannot prove that an alert is quiet enough to wake somebody.
            "labels": {"severity": "ticket", "symptom": self.symptom},
            "annotations": {"summary": self.summary, "first_check": self.first_check},
        }


def problems(draft: Draft, symptoms: dict[str, str], taken: set[str]) -> list[str]:
    found = []
    if draft.symptom not in symptoms:
        found.append(f"unknown symptom {draft.symptom!r}; use one of {', '.join(symptoms)}")
    if draft.name in taken:
        found.append(f"an alert called {draft.name} already exists")
    return found


def rules_file(drafts: list[Draft], note: str) -> str:
    group = {"groups": [{"name": "written", "rules": [d.rule() for d in drafts]}]}
    return f"# {note}\n" + yaml.safe_dump(group, sort_keys=False, width=110, allow_unicode=True)
