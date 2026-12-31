"""The verdict on one run. Only times and facts go in, so the same run always gets the same verdict."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from smokebell.catalogue import Fault, Verdict

INVALID = "INVALID"


@dataclass(frozen=True)
class Score:
    verdict: str
    reason: str
    minutes: float | None = None  # from the first harm to the alert; negative if the alert was first
    alert: str | None = None


def score(
    fault: Fault,
    started: float,
    harmed: float | None,
    received: list[dict[str, Any]],
    showing: list[str],
) -> Score:
    firing = [r for r in received if r["status"] == "firing"]
    if early := [r["name"] for r in firing if r["at"] < started]:
        return Score(INVALID, f"{early[0]} was already firing before the fault started")
    if harmed is None:
        return Score(INVALID, "the fault caused no harm that we could confirm")
    relevant = sorted((r for r in firing if r["symptom"] in fault.symptoms), key=lambda r: r["at"])
    if relevant:
        first = relevant[0]
        minutes = (first["at"] - harmed) / 60
        in_time = minutes <= fault.budget_minutes
        return Score(
            Verdict.DETECTED if in_time else Verdict.LATE, first["summary"], round(minutes, 1), first["name"]
        )
    other = sorted({r["name"] for r in firing})
    note = f"; {', '.join(other)} fired, but for a different problem" if other else ""
    if showing:
        return Score(Verdict.SILENT, f"no alert, although this moved: {', '.join(showing)}{note}")
    return Score(Verdict.BLIND, f"no alert, and no metric showed it{note}")
