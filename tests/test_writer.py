"""The rule writer: what it may write, what it is told, and how its alerts are judged. A script plays
the model."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator

import pytest
import yaml
from pydantic import ValidationError

from smokebell import writer
from smokebell.catalogue import CATALOGUE_DIR, load
from smokebell.draft import METRICS, Draft, rules_file
from smokebell.replay import Replay, load_recordings, replay

GOOD = {
    "name": "JobNeverFinishes",
    "metric": "smokebell_oldest_running_job_seconds",
    "label_value": "",
    "reading": "now",
    "window_minutes": 5,
    "above": 300,
    "for_minutes": 2,
    "symptom": "work_stuck",
    "summary": "A job has been running for more than 5 minutes",
    "first_check": "Is the worker that took the job still alive?",
}


@pytest.fixture(scope="module")
def runs() -> Iterator[Replay]:
    if not shutil.which("prometheus"):
        pytest.skip("needs prometheus and promtool")
    with replay() as ready:
        yield ready


class Script:
    def __init__(self, *answers: object) -> None:
        self.answers = [a if isinstance(a, str) else json.dumps(a) for a in answers]
        self.prompts: list[str] = []

    def ask(self, prompt: str, schema: dict, seed: int) -> str:
        self.prompts.append(prompt)
        return self.answers[len(self.prompts) - 1]


# ---------------------------------------------------------------- what it may write


@pytest.mark.parametrize(
    "change",
    [
        {"metric": "up"},
        {"metric": 'x{a="b"} or vector(1)'},
        {"label_value": 'x"} or vector(1)'},
        {"reading": "average"},
        {"reading": "share"},
        {"window_minutes": 600},
        {"above": float("nan")},
        {"above": -1},
        {"name": "Bad name"},
        {"summary": "{{ query `up` }} is what it says"},
        {"severity": "page"},
    ],
    ids=str,
)
def test_a_draft_cannot_leave_its_fields(change: dict) -> None:
    with pytest.raises(ValidationError):
        Draft(**{**GOOD, **change})


def test_every_written_alert_is_a_ticket_with_one_symptom() -> None:
    rule = yaml.safe_load(rules_file([Draft(**GOOD)], "note"))["groups"][0]["rules"][0]
    assert rule["labels"] == {"severity": "ticket", "symptom": "work_stuck"}
    assert rule["expr"] == "sum(smokebell_oldest_running_job_seconds) > 300"


def test_the_metric_list_matches_what_was_really_recorded() -> None:
    seen: dict[str, set[str]] = {}
    for recording in load_recordings().values():
        for series in recording.series:
            name = series["metric"]["__name__"]
            for ending in ("_bucket", "_sum", "_count"):
                name = name.removesuffix(ending) if name.startswith("gen_ai") else name
            wanted = METRICS[name].labels
            seen.setdefault(name, set()).update(v for k, v in series["metric"].items() if k in wanted)
    assert set(seen) == set(METRICS)
    for name, info in METRICS.items():
        assert seen[name] == {v for values in info.labels.values() for v in values}, name


# ---------------------------------------------------------------- judging


def test_replay_agrees_with_what_the_starter_alerts_really_did(runs: Replay) -> None:
    """The minutes are those of the live runs in results/faults, where the alerts went to a real inbox."""
    same = [
        ("F01", "smokebell_model_calls_total", "error", "share", 5, 0.1, 1),
        ("F05", "gen_ai_client_operation_duration_seconds", "", "average", 10, 15, 5),
        ("F08", "smokebell_jobs", "failed", "increase", 15, 0, 0),
        ("F15", "smokebell_oldest_waiting_job_seconds", "", "now", 5, 480, 1),
    ]
    for fault, metric, label, reading, window, above, minutes in same:
        draft = Draft(
            **{**GOOD, "metric": metric, "label_value": label, "reading": reading, "window_minutes": window}
            | {"above": above, "for_minutes": minutes}
        )
        harmed = runs.recordings[fault].harmed
        assert harmed is not None
        live = json.loads((writer.ROOT / f"results/faults/{fault}.json").read_text())["minutes_after_harm"]
        assert (runs.fires(draft, fault)[0] + 30 - harmed) / 60 == pytest.approx(live, abs=0.75), fault
        assert runs.false_alarms(draft) == []


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({}, "within 15"),
        ({"above": 5000}, "never fired"),
        ({"above": 900, "for_minutes": 15}, "never fired"),
        ({"above": 1000, "for_minutes": 1}, "the limit is 15"),
        ({"symptom": "model_slow"}, "does not describe"),
        ({"metric": "smokebell_oldest_waiting_job_seconds"}, "healthy days"),
        ({"metric": "smokebell_jobs", "label_value": "done", "above": 1}, "healthy days"),
        ({"metric": "smokebell_jobs", "label_value": "running", "above": 1}, "within 15"),
    ],
    ids=str,
)
def test_the_judge(runs: Replay, change: dict, reason: str) -> None:
    passed, said = writer.judge(runs, Draft(**{**GOOD, **change}), load().by_id["F16"])
    assert reason in said and passed == (reason == "within 15")


def test_it_learns_from_its_failure_and_stops_when_it_passes(runs: Replay) -> None:
    script = Script({**GOOD, "above": 5000}, GOOD)
    result = writer.with_loop(script, load(), runs, load().by_id["F16"], seed=1)
    assert result["passed"] and len(result["attempts"]) == 2
    assert "never fired" in script.prompts[1] and "never fired" not in script.prompts[0]


def test_it_gives_up_after_three_tries_whatever_it_is_sent(runs: Replay) -> None:
    script = Script("not json", [], {**GOOD, "name": "WorkWaiting"})
    result = writer.with_loop(script, load(), runs, load().by_id["F16"], seed=1)
    assert not result["passed"] and len(result["attempts"]) == 3
    assert "already exists" in result["attempts"][2]["reason"]


def test_without_feedback_a_noisy_alert_does_not_count_as_caught(runs: Replay) -> None:
    noisy = {**GOOD, "name": "Noisy", "metric": "smokebell_jobs", "label_value": "done", "above": 1}
    result = writer.without_feedback(Script({"alerts": [noisy, {}]}), load(), runs, seed=1)
    assert result["caught"] == [] and result["noisy_alerts"] == 1 and result["invalid_alerts"] == 1


# ---------------------------------------------------------------- what it is told


def test_the_model_never_learns_the_failure_or_the_exam(runs: Replay) -> None:
    fault = load().by_id["F16"]
    prompt = writer.gap_prompt(load(), runs, fault, []) + writer.blind_prompt(load())
    for secret in (fault.id, fault.name, fault.what_happens, "kill", "held", "variation", "proxy"):
        assert secret.lower() not in prompt.lower(), secret


def test_the_writer_never_opens_the_exam() -> None:
    for name in ("writer", "draft", "replay"):
        source = (CATALOGUE_DIR.parent / f"smokebell/{name}.py").read_text(encoding="utf-8")
        assert "held_out" not in source.replace("never the exam", "")


def test_a_changed_prompt_is_noticed() -> None:
    with pytest.raises(SystemExit, match="record them again"):
        writer.Recorded({}).ask("p", {}, 1)
