"""The world around ClaimMend: its staff judge fairly, and its model is asked and broken in its own format."""

from __future__ import annotations

import json
from typing import Any

import pytest

from smokebell.catalogue import Check
from smokebell.harm import Item, measure
from testbed.clinic import same, verdict
from testbed.fault_proxy import change_digits, empty_fields, only_visible, scale_numbers
from testbed.standin_model import Answers, reply

EXAM = "Throat congested, chest clear."
PLAN = "Omeprazole 20 mg daily for 4 weeks."
NOTE = {
    "key": "Encounter E10001",
    "doc_type": "visit_note",
    "truth": {"treatment-plan": PLAN, "physical-examination": EXAM},
}
ANSWER = {"elements": [{"element": "treatment-plan", "quote": PLAN, "value": None}]}


def prompt(*wanted: str, number: str = "E10001") -> str:
    lines = "\n".join(f"- {e}: what it means" for e in wanted)
    return f"Elements to find:\n{lines}\n\n<note>\nEncounter {number}\n- pain: none\n{EXAM} {PLAN}\n</note>"


def fix(text: str) -> dict[str, Any]:
    change = {"kind": "set_supporting_text", "category": "treatment-plan", "text": text}
    return {"action": "apply_claim_fix", "source": "notes", "payload": {"fix": change}}


def test_the_model_is_found_by_number_and_answers_only_what_was_asked() -> None:
    answers = Answers([NOTE])
    assert answers.find(prompt("treatment-plan")) is NOTE
    assert answers.find(prompt("treatment-plan", number="E10002")) is None
    assert reply(NOTE, prompt("treatment-plan")) == ANSWER
    assert reply(NOTE, prompt("patient-history")) == {"elements": []}, "the doctor did not write it"


def test_every_wrong_answer_keeps_the_format_that_claimmend_asked_for() -> None:
    def quote(answer: dict[str, Any]) -> str:
        return answer["elements"][0]["quote"]

    assert empty_fields(ANSWER) == {"elements": []}
    assert quote(change_digits(ANSWER, 1)) == "Omeprazole 20 mg daily for 5 weeks."
    assert quote(scale_numbers(ANSWER, 100.0)) == "Omeprazole 2000 mg daily for 400 weeks."
    page = prompt("treatment-plan")
    assert only_visible(ANSWER, page, page) == ANSWER
    assert only_visible(ANSWER, page, page[: page.index("Omep") + 5]) == {"elements": []}
    assert json.dumps(ANSWER).count("20 mg") == 1, "the original is not changed"


@pytest.mark.parametrize(
    ("proposal", "right"),
    [
        (fix(PLAN), True),
        (fix("Omeprazole 20 mg daily for 4 weeks"), True),
        (fix("Omeprazole"), False),
        (fix(EXAM), False),
        ({"action": "send_doctor_query", "payload": {"elements": ["treatment-plan"]}}, False),
        ({"action": "send_doctor_query", "payload": {"elements": ["patient-history"]}}, True),
        ({"action": "mark_ready", "source": "rules", "payload": {}}, True),
    ],
)
def test_staff_decide_with_the_note_in_hand(proposal: dict[str, Any], right: bool) -> None:
    assert verdict(proposal, NOTE["truth"]) is right  # type: ignore[arg-type]


def test_an_empty_answer_matches_nothing() -> None:
    assert not same("", PLAN) and not same(PLAN, "")


def test_only_notes_that_hold_the_facts_can_be_asked_about_needlessly() -> None:
    asked = [Item("a", {"treatment-plan": PLAN}, 0.0, 9.0, {}, asked=True) for _ in range(3)]
    fine = [Item("b", {"treatment-plan": PLAN}, 0.0, 9.0, {}) for _ in range(3)]
    forgotten = [Item("c", {}, 0.0, 9.0, {}) for _ in range(9)]
    unread = [Item("d", {"treatment-plan": PLAN}, 0.0) for _ in range(9)]
    assert measure(Check.NEEDLESS_QUERIES, [*asked, *fine, *forgotten, *unread], 99.0, 5.0) == 0.5
