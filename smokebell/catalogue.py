"""The failure catalogue: what we break, what counts as harm, and how soon somebody must be told.

Everything here is written before any alert exists, so the exam cannot be shaped to fit the answers.
Validation is strict on purpose: a typo in a fault would otherwise become a wrong published score.
"""

from __future__ import annotations

from enum import StrEnum
from functools import cached_property
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    TypeAdapter,
    model_validator,
)

CATALOGUE_DIR = Path(__file__).resolve().parent.parent / "catalogue"

START_AFTER = "start_after_minutes"  # every fault has it: healthy running time before the fault starts
DEFAULT_START_AFTER = 10

App = Literal["docchase", "claimmend"]
APPS: tuple[App, ...] = ("docchase", "claimmend")


class Family(StrEnum):
    LOUD = "loud"
    SLOW_BURN = "slow_burn"
    WRONG_BUT_VALID = "wrong_but_valid"
    STUCK_WORK = "stuck_work"
    BROKEN_ALARM = "broken_alarm"


class Verdict(StrEnum):
    DETECTED = "DETECTED"  # a relevant alert arrived within the budget
    LATE = "LATE"  # it arrived after the budget
    SILENT = "SILENT"  # a signal showed the problem, but no alert arrived
    BLIND = "BLIND"  # no signal showed the problem


class Check(StrEnum):
    """How harm is confirmed. Each compares the app's results with what the test sent in, and none of them
    reads a metric that an alert can use."""

    WORK_DONE = "work_done"  # share of items that did not finish on their own
    FINISH_TIME = "finish_time"  # time to finish an item, as a multiple of the healthy time
    TOKENS_PER_ITEM = "tokens_per_item"  # model output per item, as a multiple of the healthy amount
    FIELDS_CORRECT = "fields_correct"  # share of documents the app read with a known value wrong or missing
    NEEDLESS_QUERIES = "needless_queries"  # share of notes with the facts where the doctor is asked anyway
    WAITING_FOR_PEOPLE = "waiting_for_people"  # items waiting for a person, as a multiple of healthy
    PROBE_ALERT_LOST = "probe_alert_lost"  # an alert that worked before does not arrive when it should


# Checks measured as a share of items (0 to 1); the others are multiples of a healthy run.
SHARES = {Check.WORK_DONE, Check.FIELDS_CORRECT, Check.NEEDLESS_QUERIES, Check.PROBE_ALERT_LOST}

# Every way to cause a fault: (where, what) -> its settings. Anything else is refused.
ACTIONS: dict[tuple[str, str], dict[str, type]] = {
    ("model_proxy", "refuse"): {"share": float},
    ("model_proxy", "hang"): {"share": float},
    ("model_proxy", "invalid_json"): {"share": float},
    ("model_proxy", "slow"): {"factor": float},
    ("model_proxy", "slow_ramp"): {"added_per_minute": float},
    ("model_proxy", "more_tokens"): {"factor": float},
    ("model_proxy", "broken_reply"): {"share_of_items": float},
    ("model_proxy", "empty_fields"): {"share": float},
    ("model_proxy", "change_digits"): {"digits": int},
    ("model_proxy", "scale_numbers"): {"factor": float},
    ("model_proxy", "swap_model"): {"model": str},
    ("model_proxy", "cut_input"): {"keep": float},
    ("model_proxy", "same_category"): {"category": str},
    ("model_proxy", "repeat_answer"): {"times": int},
    ("model_proxy", "freeze"): {"freeze_minutes": int, "every_minutes": int},
    ("container", "stop"): {"service": str},
    ("container", "kill_mid_job"): {"service": str, "times": int},
    ("app_setting", "lower_autonomy"): {"level": int},
    ("database", "use_up_connections"): {"share": float},
    ("exporter", "rename_metric"): {"signal": str},
    ("prometheus", "drop_target"): {"target": str},
    ("alertmanager", "wrong_receiver"): {"matching": str},
    ("alertmanager", "delay"): {"minutes": int},
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Params = dict[str, StrictFloat | StrictInt | StrictStr]  # strict: YAML's `yes` must not become 1


def check_params(point: str, action: str, params: Params) -> None:
    allowed = ACTIONS.get((point, action))
    if allowed is None:
        raise ValueError(f"unknown fault action {point}/{action}")
    if set(params) != set(allowed):
        raise ValueError(f"{action} needs exactly {sorted(allowed)}, got {sorted(params)}")
    for name, value in params.items():
        kind = allowed[name]
        if isinstance(value, bool) or not isinstance(value, (int, float) if kind is float else kind):
            raise ValueError(f"{action}: {name} must be {kind.__name__}")
        if kind is not str and float(value) <= 0:
            raise ValueError(f"{action}: {name} must be above zero")
        if name in {"share", "share_of_items", "keep"} and float(value) > 1:
            raise ValueError(f"{action}: {name} is a share, so at most 1")


class Injection(Strict):
    point: str
    action: str
    params: Params

    @model_validator(mode="after")
    def _known(self) -> Injection:
        check_params(self.point, self.action, self.params)
        return self


class Harm(Strict):
    """The fault really hurt somebody if `check` reaches `at_least`. Otherwise the run is INVALID."""

    check: Check
    at_least: float = Field(gt=0)
    harm: str = Field(min_length=10, max_length=100)

    @model_validator(mode="after")
    def _in_range(self) -> Harm:
        if self.check in SHARES and self.at_least > 1:
            raise ValueError(f"{self.check} is a share, so at most 1")
        if self.check not in SHARES and self.at_least <= 1:
            raise ValueError(f"{self.check} is a multiple of a healthy run, so it must be above 1")
        return self


class NotApplicable(Strict):
    not_applicable: str = Field(min_length=10)


class Fault(Strict):
    id: str = Field(pattern=r"^[FU]\d\d$")
    name: str
    family: Family
    what_happens: str
    inject: Injection
    apps: dict[App, Harm | NotApplicable]
    symptoms: Annotated[list[str], Field(min_length=1)]
    budget_minutes: int = Field(ge=1, le=60)  # from the first confirmed harm to the alert in the inbox
    prediction: Verdict  # our guess for the starter alerts, before any run
    noticed_by: Literal["alert_rule", "outside_watchdog"] = "alert_rule"

    @model_validator(mode="after")
    def _consistent(self) -> Fault:
        if set(self.apps) != set(APPS):
            raise ValueError(f"{self.id}: say for every app whether the fault applies")
        if not self.harms:
            raise ValueError(f"{self.id}: applies to no app")
        broken_alarm = self.family is Family.BROKEN_ALARM
        if broken_alarm and self.symptoms != ["monitoring_broken"]:
            raise ValueError(f"{self.id}: a broken alarm is only noticed as monitoring_broken")
        if broken_alarm != all(h.check is Check.PROBE_ALERT_LOST for h in self.harms.values()):
            raise ValueError(
                f"{self.id}: probe_alert_lost is the harm check for broken alarms, and only them"
            )
        if (self.noticed_by == "outside_watchdog") != (self.inject.point == "alertmanager"):
            raise ValueError(f"{self.id}: only a watchdog outside Alertmanager can notice that it is broken")
        check_strength(self, self.inject.params)
        return self

    @property
    def harms(self) -> dict[App, Harm]:
        return {app: harm for app, harm in self.apps.items() if isinstance(harm, Harm)}


def check_strength(fault: Fault, params: Params) -> None:
    """A fault weaker than its own harm check could only ever give INVALID runs."""
    for app, harm in fault.harms.items():
        names = ("share", "share_of_items") if harm.check in SHARES else ("factor",)
        for name in names:
            strength = params.get(name)
            if isinstance(strength, int | float) and strength <= harm.at_least:
                raise ValueError(f"{fault.id}: {name} {strength} is too weak to cause harm in {app}")


class Traffic(Strict):
    items_per_minute: float = Field(ge=0, le=60)
    rush_factor: float | None = Field(default=None, gt=1)
    rush_minutes: int | None = Field(default=None, gt=0)
    unusual_share: float | None = Field(default=None, gt=0, le=1)


class Event(Strict):
    action: Literal["restart", "one_model_error"]
    times: int = Field(ge=1)
    max_seconds: int = Field(ge=1)


class HealthyDay(Strict):
    id: str = Field(pattern=r"^H\d$")
    name: str
    pattern: str
    traffic: Traffic
    event: Event | None = None
    minutes: int = Field(ge=1, le=60)
    tempts: Annotated[list[str], Field(min_length=1)]


class Catalogue(Strict):
    """What anyone may see, including the AI that writes alerts later."""

    symptoms: dict[str, str]
    faults: list[Fault]
    healthy_days: list[HealthyDay]

    @cached_property
    def by_id(self) -> dict[str, Fault]:
        return {f.id: f for f in self.faults}

    @model_validator(mode="after")
    def _complete(self) -> Catalogue:
        _exact_ids([f.id for f in self.faults], "F", 20)
        _exact_ids([d.id for d in self.healthy_days], "H", 6, width=1)
        _known_symptoms(self.symptoms, self.faults)
        for day in self.healthy_days:
            if unknown := set(day.tempts) - set(self.symptoms):
                raise ValueError(f"{day.id}: unknown symptoms {sorted(unknown)}")
        if unused := set(self.symptoms) - {s for f in self.faults for s in f.symptoms}:
            raise ValueError(f"no fault shows {sorted(unused)}")
        if untempted := set(self.symptoms) - {s for d in self.healthy_days for s in d.tempts}:
            raise ValueError(f"no healthy day tests for false alarms about {sorted(untempted)}")
        if missing := set(Family) - {f.family for f in self.faults}:
            raise ValueError(f"no fault in {sorted(missing)}")
        return self


class HeldOut(Strict):
    """The exam. Never passed to the rule writer."""

    variations: dict[str, list[Params]]
    unseen: list[Fault]

    def check_against(self, catalogue: Catalogue) -> None:
        _exact_ids([f.id for f in self.unseen], "U", 4)
        _known_symptoms(catalogue.symptoms, self.unseen)
        if self.variations.keys() != catalogue.by_id.keys():
            raise ValueError("every known fault needs held-out variations")
        for fault_id, variations in self.variations.items():
            known = settings(catalogue.by_id[fault_id])
            seen = [known]
            for change in variations:
                varied = settings(catalogue.by_id[fault_id], change)
                if varied in seen:
                    raise ValueError(f"{fault_id}: {change} repeats a version already in the catalogue")
                seen.append(varied)
            if len(seen) < 3:
                raise ValueError(f"{fault_id}: needs at least two held-out variations")
        shown = {(f.inject.point, f.inject.action) for f in catalogue.faults}
        for fault in self.unseen:
            if (fault.inject.point, fault.inject.action) in shown:
                raise ValueError(f"{fault.id}: the rule writer has already seen {fault.inject.action}")


def settings(fault: Fault, change: Params | None = None) -> Params:
    """The settings of one run of a fault: its own, with a held-out change applied."""
    change = dict(change or {})
    start = change.pop(START_AFTER, DEFAULT_START_AFTER)
    if isinstance(start, bool) or not isinstance(start, int) or not 1 <= start <= 30:
        raise ValueError(f"{fault.id}: {START_AFTER} must be a whole number from 1 to 30")
    params = {**fault.inject.params, **change}
    check_params(fault.inject.point, fault.inject.action, params)
    check_strength(fault, params)
    return {**params, START_AFTER: start}


def _exact_ids(found: list[str], prefix: str, count: int, width: int = 2) -> None:
    expected = [f"{prefix}{n:0{width}d}" for n in range(1, count + 1)]
    if found != expected:
        raise ValueError(f"expected {expected[0]} to {expected[-1]} once each and in order, got {found}")


def _known_symptoms(symptoms: dict[str, str], faults: list[Fault]) -> None:
    for fault in faults:
        if unknown := set(fault.symptoms) - set(symptoms):
            raise ValueError(f"{fault.id}: unknown symptoms {sorted(unknown)}")


class _UniqueKeys(yaml.SafeLoader):
    """YAML silently keeps the last of two equal keys, which would drop a fault without a word."""


def _mapping(loader: _UniqueKeys, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    keys = [loader.construct_object(key, deep=deep) for key, _ in node.value]
    if repeated := {k for k in keys if keys.count(k) > 1}:
        raise ValueError(f"line {node.start_mark.line + 1}: repeated key {sorted(repeated)}")
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_UniqueKeys.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def _read(folder: Path, name: str) -> Any:
    return yaml.load((folder / name).read_text(encoding="utf-8"), Loader=_UniqueKeys)  # noqa: S506


def load(folder: Path = CATALOGUE_DIR) -> Catalogue:
    return Catalogue(
        symptoms=_read(folder, "symptoms.yaml"),
        faults=TypeAdapter(list[Fault]).validate_python(_read(folder, "faults.yaml")),
        healthy_days=TypeAdapter(list[HealthyDay]).validate_python(_read(folder, "healthy_days.yaml")),
    )


def load_held_out(folder: Path = CATALOGUE_DIR) -> HeldOut:
    """Kept apart from `load`, so using the exam is always a visible choice in the code."""
    held_out = HeldOut.model_validate(_read(folder, "held_out.yaml"))
    held_out.check_against(load(folder))
    return held_out
