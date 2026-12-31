"""The shipped catalogue is valid and frozen, and mistakes that would spoil a score are refused."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from smokebell import lock, page
from smokebell.__main__ import main
from smokebell.catalogue import CATALOGUE_DIR, Catalogue, load, load_held_out, settings


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return Path(shutil.copytree(CATALOGUE_DIR, tmp_path / "catalogue"))


def edit(folder: Path, name: str, old: str, new: str) -> None:
    text = (folder / name).read_text(encoding="utf-8")
    assert old in text, f"nothing to change: {old!r}"
    (folder / name).write_text(text.replace(old, new, 1), encoding="utf-8")


def test_the_shipped_catalogue_is_valid_frozen_and_documented(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check"]) == 0
    assert capsys.readouterr().out == (
        "ok: 20 faults, 6 healthy days, 40 held-out variations, 4 unseen faults\n"
    )


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("- id: F02", "- id: F01", "expected F01 to F20 once each"),
        ("action: refuse,", "action: explode,", "unknown fault action"),
        ("params: {share: 1.0}", "params: {shar: 1.0}", "needs exactly"),
        ("params: {share: 1.0}", "params: {share: 1.5}", "at most 1"),
        ("params: {share: 1.0}", "params: {share: 0}", "above zero"),
        ("params: {share: 1.0}", "params: {share: yes}", "valid"),
        ("[model_unavailable, model_errors]", "[model_gone]", "unknown symptoms"),
        ("check: work_done, at_least: 0.5", "check: work_done, at_least: 50", "at most 1"),
        ("check: finish_time, at_least: 3.0", "check: finish_time, at_least: 0.5", "above 1"),
        ("budget_minutes: 5\n", "budget_minutes: 5\n  budget_minutes: 50\n", "repeated key"),
        ("budget_minutes: 5\n", "budget_minutes: 5\n  budgets: 5\n", "Extra inputs"),
        ("noticed_by: outside_watchdog", "noticed_by: alert_rule", "outside Alertmanager"),
        ("symptoms: [monitoring_broken]", "symptoms: [work_stuck]", "only noticed as monitoring_broken"),
    ],
)
def test_a_mistake_in_a_fault_is_refused(folder: Path, old: str, new: str, message: str) -> None:
    edit(folder, "faults.yaml", old, new)
    with pytest.raises(ValueError, match=message):
        load(folder)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("F03: [{share: 0.3}, {share: 0.15}]", "F03: [{share: 0.3}, {share: 0.2}]", "repeats a version"),
        ("F03: [{share: 0.3}, {share: 0.15}]", "F03: [{share: 0.3}, {share: 0.3}]", "repeats a version"),
        ("F03: [{share: 0.3}, {share: 0.15}]", "F03: [{share: 0.3}]", "at least two"),
        ("  F03: [{share: 0.3}, {share: 0.15}]\n", "", "every known fault"),
        ("F04: [{share: 0.7}, {share: 0.4}]", "F04: [{share: 0.7}, {share: 0.2}]", "too weak"),
        ("F05: [{factor: 3.0}", "F05: [{factor: 2.0}", "too weak"),
        ("{factor: 6.0}", "{speed: 6.0}", "needs exactly"),
        ("{start_after_minutes: 17}", "{start_after_minutes: 170}", "from 1 to 30"),
        ("action: freeze, params: {freeze_minutes: 2, every_minutes: 10}",
         "action: slow, params: {factor: 9.0}", "already seen slow"),
    ],
)  # fmt: skip
def test_a_mistake_in_the_exam_is_refused(folder: Path, old: str, new: str, message: str) -> None:
    edit(folder, "held_out.yaml", old, new)
    with pytest.raises(ValueError, match=message):
        load_held_out(folder)


def test_a_symptom_nobody_could_be_falsely_alarmed_about_is_refused(folder: Path) -> None:
    edit(folder, "healthy_days.yaml", "tempts: [answer_quality, ", "tempts: [")
    with pytest.raises(
        ValueError, match="no healthy day tests for false alarms about \\['answer_quality'\\]"
    ):
        load(folder)


@pytest.mark.parametrize(
    ("name", "old", "new", "entry"),
    [
        ("faults.yaml", "budget_minutes: 5", "budget_minutes: 6", "F01"),
        ("faults.yaml", "prediction: LATE", "prediction: DETECTED", "F06"),
        ("held_out.yaml", "{share: 0.9}", "{share: 0.95}", "F01 held out"),
        ("held_out.yaml", "budget_minutes: 20", "budget_minutes: 25", "U01"),
        ("healthy_days.yaml", "minutes: 45", "minutes: 40", "H3"),
        ("symptoms.yaml", "does not answer", "is slow to answer", "symptoms"),
    ],
)
def test_any_change_after_the_freeze_is_noticed(
    folder: Path, name: str, old: str, new: str, entry: str
) -> None:
    assert lock.changed(folder) == []
    edit(folder, name, old, new)
    assert lock.changed(folder) == [entry]
    lock.freeze(folder)
    assert lock.changed(folder) == []


def test_a_missing_lock_file_is_a_failure_not_a_pass(folder: Path) -> None:
    (folder / lock.LOCK_NAME).unlink()
    assert len(lock.changed(folder)) == 1 + 20 + 6 + 4 + 20


def test_the_open_part_reveals_nothing_about_the_exam() -> None:
    """What the rule writer may be given later. It must not mention the unseen faults."""
    open_part = load().model_dump_json()
    for fault in load_held_out().unseen:
        assert fault.name not in open_part and fault.inject.action not in open_part
    assert "held_out" not in Catalogue.model_fields and "unseen" not in Catalogue.model_fields


def test_a_held_out_change_keeps_the_other_settings() -> None:
    fault = load().by_id["F16"]
    assert settings(fault) == {"service": "worker", "times": 1, "start_after_minutes": 10}
    assert settings(fault, {"times": 2}) == {"service": "worker", "times": 2, "start_after_minutes": 10}


def test_the_page_says_where_a_fault_does_not_apply() -> None:
    text = page.render(load(), load_held_out())
    assert "20 apply to DocChase, 17 apply to ClaimMend" in text
    assert "*Not used: The model is never asked to choose a category*" in text


def test_check_fails_and_says_why(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(page, "PAGE", tmp_path / "missing.md")
    assert main(["check"]) == 1
    assert "docs/catalogue.md is out of date" in capsys.readouterr().err

    edit(folder, "faults.yaml", "budget_minutes: 5", "budget_minutes: 6")
    monkeypatch.setattr(lock.changed, "__defaults__", (folder,))
    assert main(["check"]) == 1
    assert "changed since it was frozen (`make freeze`): F01" in capsys.readouterr().err
