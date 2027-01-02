"""Did the fault really hurt somebody? Compares what the test sent with what the app made of it.

Pure functions over observed items, so every check can be tested without running anything.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from smokebell.catalogue import Check

ENOUGH = 5  # fewer items than this prove nothing
OVERDUE_SECONDS = 120.0  # a healthy item is finished in well under a minute


@dataclass
class Item:
    name: str
    truth: dict[str, str]
    sent: float
    handled: float | None = None  # when the app finished reading it
    fields: dict[str, str] | None = None  # the app's own reading, before anybody corrected it
    filed_alone: bool = False  # the app filed it without asking anybody
    asked: bool = False  # somebody is asked for what the item already says


def measure(check: Check, items: Sequence[Item], now: float, healthy_seconds: float) -> float | None:
    """The size of the harm in the units of the catalogue, or None while there is too little to judge."""
    match check:
        case Check.FIELDS_CORRECT:
            read = [item for item in items if item.fields is not None]
            return _share([has_error(item) for item in read])
        case Check.NEEDLESS_QUERIES:
            read = [item for item in items if item.fields is not None and item.truth]
            return _share([item.asked for item in read])
        case Check.WORK_DONE:
            due = [item for item in items if now - item.sent > OVERDUE_SECONDS]
            return _share([item.handled is None for item in due])
        case Check.FINISH_TIME:
            if len(items) < ENOUGH or healthy_seconds <= 0:
                return None
            waits = [(now if item.handled is None else item.handled) - item.sent for item in items]
            return statistics.median(waits) / healthy_seconds
    raise NotImplementedError(f"{check} is measured by the fault runner")


def multiple(now: Sequence[float], healthy: Sequence[float], enough: int) -> float | None:
    """How many times the healthy average something has become, or None while there is too little to judge.
    A healthy average below one counts as one, so almost nothing to a few is not "ten times"."""
    if len(now) < enough or len(healthy) < enough:
        return None
    return statistics.mean(now) / max(statistics.mean(healthy), 1.0)


def has_error(item: Item) -> bool:
    fields = item.fields or {}
    return any(fields.get(name) != value for name, value in item.truth.items() if value != "0.00")


def _share(hits: list[bool]) -> float | None:
    return sum(hits) / len(hits) if len(hits) >= ENOUGH else None
