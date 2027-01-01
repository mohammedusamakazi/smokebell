"""The rule writer: what it may write, what it is told, and how its alerts are judged. A script plays
the model."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from smokebell import writer
from smokebell.catalogue import CATALOGUE_DIR, load, load_held_out
from smokebell.draft import METRICS, MISSING, Draft, plain, rules_file
from smokebell.replay import RECORDINGS, Replay, load_recordings, replay

GOOD = {
    "name": "JobNeverFinishes",
    "metric": "smokebell_oldest_running_job_seconds",
    "label_value": "",
    "reading": "now",
    "window_minutes": 5,
    "above": 300,
    "for_minutes": 2,
    "symptom": "work_stuck",
    "summary": "A job has been running for far too long",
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
        {"summary": "A job has been running for over 1 hour"},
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


def test_the_largest_share_does_not_name_a_category() -> None:
    """The failure may favour another category next time, so an alert can watch whichever one dominates."""
    draft = Draft(
        **{**GOOD, "metric": "smokebell_documents_by_type", "reading": "largest_share", "above": 0.8}
    )
    each = "delta(smokebell_documents_by_type[5m])"
    assert draft.expr == f"(max(sum by (type) ({each})) / sum({each}) and sum({each}) >= 5) > 0.8"
    for wrong in ({"label_value": "other"}, {"metric": "smokebell_job_retries_total"}):
        with pytest.raises(ValidationError):
            Draft(**{**draft.model_dump(), **wrong})


def test_the_metric_list_matches_what_was_really_recorded() -> None:
    seen: dict[str, set[str]] = {}
    for recording in load_recordings().values():
        for series in recording.series:
            name = series["metric"]["__name__"].replace("_v2", "")  # F18 renames one
            for ending in ("_bucket", "_sum", "_count"):
                name = name.removesuffix(ending) if name.startswith("gen_ai") else name
            wanted = METRICS[name].labels
            seen.setdefault(name, set()).update(v for k, v in series["metric"].items() if k in wanted)
    assert set(seen) == set(METRICS) - {MISSING}
    for name in seen:
        info = METRICS[name]
        assert seen[name] == {v for values in info.labels.values() for v in values}, name


def test_an_alert_written_for_one_failure_notices_others_that_had_not_happened_yet(tmp_path: Path) -> None:
    """The claim in docs/written-alert.md, including U02, which the model is never told about."""
    if not shutil.which("prometheus"):
        pytest.skip("needs prometheus and promtool")
    faults = {f.id: f for f in [*load().faults, *load_held_out().unseen]}
    for source in (*(f"{f}" for f in ("F09", "F11", "F14")), "unseen/U02"):
        shutil.copy(RECORDINGS / f"{source}.json.gz", tmp_path)
    text = (writer.ROOT / "results/writer/fourth-version-alerts.yaml").read_text(encoding="utf-8")
    rule = next(
        r for r in yaml.safe_load(text)["groups"][0]["rules"] if r["alert"] == "AnswersNeedCorrection"
    )
    draft = Draft(
        **{**GOOD, "metric": "smokebell_documents_by_decision", "label_value": "person_corrected"}
        | {"reading": "share", "window_minutes": 10, "above": 0.5, "for_minutes": 5}
        | {"symptom": rule["labels"]["symptom"]}
    )
    assert draft.expr == " ".join(rule["expr"].split()) and rule["for"] == "5m"
    with replay(tmp_path) as later:
        for name in later.recordings:
            assert later.verdict(draft, faults[name])[0], name


def test_the_reading_that_rose_most_comes_first(runs: Replay) -> None:
    for fault, metric in (("F18", MISSING), ("F16", "smokebell_oldest_running_job_seconds")):
        lines = writer.observations(runs, load().by_id[fault]).splitlines()
        assert metric in " ".join(lines[:3]), lines[:5]


def test_nothing_about_the_unseen_failures_reaches_the_model(runs: Replay) -> None:
    assert not [name for name in runs.recordings if name.startswith("U")]


def test_a_missing_metric_is_noticed_whichever_it_is(runs: Replay) -> None:
    draft = Draft(
        **{**GOOD, "metric": MISSING, "above": 0.5, "for_minutes": 5, "symptom": "monitoring_broken"}
    )
    assert "waiting_job" in draft.expr and "approvals" not in draft.expr
    assert writer.judge(runs, draft, load().by_id["F18"])[0]
    assert runs.highest(draft, "F18", during_fault=True) == 1
    with pytest.raises(ValidationError, match="only be read now"):
        Draft(**{**draft.model_dump(), "reading": "increase"})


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
        ({"above": 1.05, "for_minutes": 0}, "too close to normal"),
        ({"above": 900, "for_minutes": 0}, "too high to notice a milder case"),
        ({"metric": "smokebell_oldest_waiting_job_seconds"}, "healthy days"),
        ({"metric": "smokebell_jobs", "label_value": "done", "above": 1}, "healthy days"),
    ],
    ids=str,
)
def test_the_judge(runs: Replay, change: dict, reason: str) -> None:
    passed, said = writer.judge(runs, Draft(**{**GOOD, **change}), load().by_id["F16"])
    assert reason in said and passed == (reason == "within 15")


def test_an_alert_may_not_depend_on_the_category_that_was_recorded(runs: Replay) -> None:
    types = {**GOOD, "metric": "smokebell_documents_by_type", "symptom": "answer_quality", "above": 0.7}
    one = Draft(**{**types, "window_minutes": 10, "reading": "share", "label_value": "expense_receipt"})
    passed, said = writer.judge(runs, one, load().by_id["F13"])
    assert not passed and "only 'expense_receipt'" in said
    any_type = Draft(**{**types, "window_minutes": 10, "reading": "largest_share"})
    assert writer.judge(runs, any_type, load().by_id["F13"])[0]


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


def test_one_alert_that_closes_two_gaps_is_installed_once(runs: Replay) -> None:
    f16, f13 = load().by_id["F16"], load().by_id["F13"]
    share = {"metric": "smokebell_documents_by_type", "reading": "largest_share", "above": 0.6}
    one_type = Draft(**{**GOOD, **share, "symptom": "answer_quality"})
    chosen: list[Draft] = []
    writer._add(chosen, Draft(**GOOD), runs, f16)
    writer._add(chosen, Draft(**{**GOOD, "above": 400}), runs, f16)
    assert len(chosen) == 1
    writer._add(chosen, one_type, runs, f13)
    assert [d.name for d in chosen] == ["JobNeverFinishes", "JobNeverFinishesB"]


def test_without_feedback_a_noisy_alert_does_not_count_as_caught(runs: Replay) -> None:
    noisy = {**GOOD, "name": "Noisy", "metric": "smokebell_jobs", "label_value": "done", "above": 1}
    result = writer.without_feedback(Script({"alerts": [noisy, {}]}), load(), runs, seed=1)
    assert result["caught"] == [] and result["noisy_alerts"] == 1 and result["invalid_alerts"] == 1


# ---------------------------------------------------------------- what it is told


def test_the_model_never_learns_the_failure_or_the_exam(runs: Replay) -> None:
    fault = load().by_id["F16"]
    prompt = writer.gap_prompt(load(), runs, fault, []) + writer.blind_prompt(load())
    for secret in (
        fault.id,
        fault.name,
        fault.what_happens,
        "kill",
        "held-out",
        "exam",
        "variation",
        "proxy",
    ):
        assert secret.lower() not in prompt.lower(), secret


def test_numbers_are_written_out_for_the_model(runs: Replay) -> None:
    assert [plain(v) for v in (1050.0004, 0.02439, 0, 123456)] == ["1050", "0.0244", "0", "123000"]
    for gap in writer.GAPS:
        assert "e+" not in writer.gap_prompt(load(), runs, load().by_id[gap], [])


def test_the_parts_add_up_to_the_whole(runs: Replay, tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    for name in ("PARTS", "ANSWERS", "OUTCOME", "WRITTEN"):
        monkeypatch.setattr(writer, name, tmp_path / name)

    class Same(writer.Ollama):
        def ask(self, prompt: str, schema: dict, seed: int) -> str:
            answer = json.dumps({"alerts": []} if "alerts" in schema["properties"] else GOOD)
            self.answers[writer._key(prompt, schema, seed)] = answer
            return answer

    monkeypatch.setattr(writer, "Ollama", Same)
    for part in (*writer.GAPS, writer.ALONE):
        assert writer.main(["ask", part]) == 0
    assert writer.main(["join"]) == writer.main(["replay"]) == 0
    assert [r["alert"] for r in yaml.safe_load((tmp_path / "WRITTEN").read_text())["groups"][0]["rules"]] == [
        "JobNeverFinishes"
    ]


def test_the_writer_never_opens_the_exam() -> None:
    for name in ("writer", "draft", "replay"):
        source = (CATALOGUE_DIR.parent / f"smokebell/{name}.py").read_text(encoding="utf-8")
        assert "held_out" not in source.replace("never the exam", "")


def test_a_changed_prompt_is_noticed() -> None:
    with pytest.raises(SystemExit, match="record them again"):
        writer.Recorded({}).ask("p", {}, 1)
