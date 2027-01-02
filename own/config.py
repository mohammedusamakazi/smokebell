"""What you tell SmokeBell about your app (smokebell.yaml). See docs/your-app.md."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from smokebell.catalogue import Params

# The name in your file -> what the proxy does. The strengths are those of our own catalogue.
MODEL_FAILURES: dict[str, tuple[str, Params]] = {
    "model-down": ("refuse", {"share": 1.0}),
    "model-hangs": ("hang", {"share": 1.0}),
    "some-calls-fail": ("refuse", {"share": 0.2}),
    "invalid-json": ("invalid_json", {"share": 1.0}),
    "model-slow": ("slow", {"factor": 4.0}),
    "model-costs-more": ("more_tokens", {"factor": 3.0}),
    "empty-answers": ("empty_fields", {"share": 1.0}),
    "changed-digits": ("change_digits", {"digits": 1}),
    "old-answers": ("repeat_answer", {"times": 5}),
}
STOPPED = "container-stopped"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Failure(Strict):
    cause: str
    alerts: list[str] = Field(min_length=1)  # any one of these tells the right story
    within_minutes: float = Field(gt=0, le=30)
    container: str | None = None  # the Compose service to stop

    @model_validator(mode="after")
    def _known(self) -> Failure:
        if self.cause not in {*MODEL_FAILURES, STOPPED}:
            raise ValueError(f"unknown cause {self.cause!r}; use {', '.join([*MODEL_FAILURES, STOPPED])}")
        if (self.cause == STOPPED) != (self.container is not None):
            raise ValueError(f"`container` belongs to {STOPPED}, and only to that")
        return self

    @property
    def name(self) -> str:
        return f"{self.cause} ({self.container})" if self.container else self.cause


class Send(Strict):
    command: str
    every_seconds: float = Field(ge=1, le=600)


class Config(Strict):
    model_url: str  # where the real model, or your stand-in for it, answers
    send: Send  # gives the app one piece of work
    harmed: str  # succeeds (exit code 0) while your users are being harmed, and fails with 1 otherwise
    start: str | None = None
    stop: str | None = None
    healthy_minutes: float = Field(default=5, gt=0, le=60)
    harm_minutes: float = Field(default=10, gt=0, le=30)  # without harm by then, it is not scored
    recover_minutes: float = Field(default=10, gt=0, le=60)
    failures: list[Failure] = Field(min_length=1)

    @model_validator(mode="after")
    def _once_each(self) -> Config:
        names = [f.name for f in self.failures]
        if twice := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(f"listed twice: {', '.join(twice)}")
        return self


def load(path: Path) -> Config:
    return Config.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
