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
    HISTOGRAM = "histogram"


class Reading(StrEnum):
    NOW = "now"
    INCREASE = "increase"
    SHARE = "share"
    AVERAGE = "average"


READINGS = {
    Kind.GAUGE: {Reading.NOW, Reading.INCREASE},
    Kind.COUNTER: {Reading.INCREASE, Reading.SHARE},
    Kind.HISTOGRAM: {Reading.AVERAGE},
}


@dataclass(frozen=True)
class MetricInfo:
    kind: Kind
    help: str
    labels: dict[str, list[str]] = field(default_factory=dict)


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
    "smokebell_approvals_waiting": MetricInfo(Kind.GAUGE, "Actions waiting for a person to approve them"),
}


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
    summary: str = Field(min_length=10, max_length=140, pattern=r"^[^\n{}]+$")
    first_check: str = Field(min_length=10, max_length=140, pattern=r"^[^\n{}]+$")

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
        return self

    @property
    def value(self) -> str:
        labels = METRICS[self.metric].labels
        only = f'{{{next(iter(labels))}="{self.label_value}"}}' if self.label_value else ""
        window = f"[{self.window_minutes}m]"
        match self.reading:
            case Reading.NOW:
                value = f"sum({self.metric}{only})"
            case Reading.INCREASE:
                grow = "increase" if METRICS[self.metric].kind is Kind.COUNTER else "delta"
                value = f"sum({grow}({self.metric}{only}{window}))"
            case Reading.SHARE:
                part, whole = (f"sum(increase({self.metric}{x}{window}))" for x in (only, ""))
                value = f"{part} / {whole}"
            case Reading.AVERAGE:
                value = f"sum(rate({self.metric}_sum{window})) / sum(rate({self.metric}_count{window}))"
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
