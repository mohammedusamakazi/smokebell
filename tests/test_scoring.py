"""Harm checks, signals and verdicts, on made-up runs whose right answer is obvious."""

from __future__ import annotations

import pytest

from smokebell.catalogue import Check, load
from smokebell.harm import Item, measure, multiple
from smokebell.report import render
from smokebell.score import score
from smokebell.signals import SIGNALS, Metrics, highest, showing

F16 = load().by_id["F16"]  # work_stuck, 15 minutes
NOTHING = {s.name: 0.0 for s in SIGNALS}


def item(sent: float, handled: float | None = None, **fields: str) -> Item:
    truth = {"total_amount": "100.00", "igst": "0.00"}
    return Item("doc", truth, sent, handled, fields if handled is not None else None)


def alert(at: float, symptom: str = "work_stuck", status: str = "firing") -> dict:
    return {"at": at, "name": "SomeAlert", "symptom": symptom, "status": status, "summary": "s"}


# ---------------------------------------------------------------- harm


def test_a_wrong_or_missing_value_is_an_error_and_a_zero_tax_is_not() -> None:
    right = [item(0, 10, total_amount="100.00")] * 3
    wrong = [item(0, 10, total_amount="999.00"), item(0, 10)]
    assert measure(Check.FIELDS_CORRECT, right + wrong, 20, 10) == pytest.approx(0.4)


def test_unread_documents_do_not_count_as_wrong() -> None:
    assert measure(Check.FIELDS_CORRECT, [item(0)] * 9, 20, 10) is None


def test_unfinished_work_counts_only_when_it_is_overdue() -> None:
    fresh, stuck, done = item(900), item(0), item(0, 10)
    assert measure(Check.WORK_DONE, [done] * 9 + [stuck] + [fresh] * 50, 1000, 10) == pytest.approx(0.1)
    assert measure(Check.WORK_DONE, [done, stuck], 1000, 10) is None, "two items prove nothing"


def test_waiting_time_includes_items_that_are_still_waiting() -> None:
    assert measure(Check.FINISH_TIME, [item(0)] * 5, 100, 10) == 10
    assert measure(Check.FINISH_TIME, [item(0, 20)] * 5, 100, 10) == 2


def test_more_waiting_is_compared_with_a_healthy_run() -> None:
    assert multiple([8] * 60, [2] * 60, enough=60) == 4
    assert multiple([3] * 60, [0] * 60, enough=60) == 3, "almost nothing counts as one"
    assert multiple([8] * 59, [2] * 60, enough=60) is None


# ---------------------------------------------------------------- verdicts


@pytest.mark.parametrize(
    ("harmed", "received", "moved", "verdict"),
    [
        (100, [alert(100 + 14 * 60)], [], "DETECTED"),
        (100, [alert(60)], [], "DETECTED"),
        (100, [alert(100 + 16 * 60)], [], "LATE"),
        (100, [], ["age of the oldest running job"], "SILENT"),
        (100, [], [], "BLIND"),
        (None, [alert(60)], [], "INVALID"),
        (100, [alert(10)], [], "INVALID"),
        (100, [alert(200, symptom="model_slow")], [], "BLIND"),
        (100, [alert(200, status="resolved")], [], "BLIND"),
    ],
    ids=[
        "in time",
        "before harm",
        "late",
        "silent",
        "blind",
        "no harm",
        "already firing",
        "wrong problem",
        "resolved",
    ],
)
def test_the_verdict(harmed, received, moved, verdict) -> None:
    assert score(F16, 50, harmed, received, moved).verdict == verdict


def test_an_alert_about_something_else_is_mentioned_but_does_not_count() -> None:
    result = score(F16, 50, 100, [alert(200, symptom="model_slow")], [])
    assert "SomeAlert fired, but for a different problem" in result.reason


# ---------------------------------------------------------------- signals


def series(name: str, values: list[float], **labels: str) -> dict:
    return {
        "metric": {"__name__": name, **labels},
        "values": [[60.0 * i, str(v)] for i, v in enumerate(values)],
    }


def test_a_stuck_job_moves_the_right_signal_and_only_that_one() -> None:
    run = Metrics([series("smokebell_oldest_running_job_seconds", [0, 5, 60, 600])])
    during = highest(run, 0, 180)
    assert during["age of the oldest running job"] == 600
    healthy = {**NOTHING, "age of the oldest running job": 10}
    assert showing(F16.symptoms, during, healthy) == ["age of the oldest running job"]
    assert showing(["answer_quality"], during, healthy) == []


def test_a_metric_that_stops_is_noticed_and_one_that_has_not_begun_is_not() -> None:
    early, late = series("smokebell_jobs", [1, 1, 1]), series("smokebell_app_up", [1] * 9)
    late["values"] = late["values"][4:]
    run = Metrics([early, late, series("up", [1] * 9)])
    assert [run.stopped(60.0 * m) for m in (0, 2, 3, 4, 8)] == [0, 0, 0, 1, 1]
    assert showing(["monitoring_broken"], highest(run, 0, 480), NOTHING) == ["metrics that stopped arriving"]


def test_a_small_move_is_not_a_signal() -> None:
    healthy = {**NOTHING, "age of the oldest waiting job": 400}
    assert showing(["work_stuck"], {**NOTHING, "age of the oldest waiting job": 480}, healthy) == []


def test_ratios_use_growth_not_totals() -> None:
    calls = "smokebell_model_calls_total"
    run = Metrics(
        [series(calls, [100, 104, 104, 104], outcome="ok"), series(calls, [0, 0, 4, 8], outcome="error")]
    )
    assert highest(run, 0, 180)["share of failed model calls"] == pytest.approx(8 / 12)


def test_a_restarted_counter_is_not_negative_work() -> None:
    run = Metrics([series("smokebell_job_retries_total", [50, 0, 1])])
    assert highest(run, 0, 120)["jobs tried again"] == 0


# ---------------------------------------------------------------- report


def test_an_invalid_run_is_shown_but_not_scored() -> None:
    row = {
        "fault": "F16",
        "reason": "r",
        "minutes_after_harm": None,
        "budget_minutes": 15,
        "prediction": "SILENT",
        "harm": {"needed": 0.5, "measured": None},
    }
    text = render(
        load(), [], [{**row, "verdict": "SILENT"}, {**row, "fault": "F01", "verdict": "INVALID"}], [], {}
    )
    assert "| Failures noticed in time | **0 of 1** |" in text
    assert "| Our own guesses that were right | 1 of 1 |" in text
    assert text.index("nobody was harmed") < text.index("| F01 | Model down | 0.5 | 0 |")
