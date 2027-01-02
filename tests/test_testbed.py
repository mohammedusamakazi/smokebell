from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from smokebell.catalogue import HealthyDay, load
from testbed.run_day import Result, judge, schedule
from testbed.standin_model import Answers, create_app

ROOT = Path(__file__).resolve().parent.parent
DAYS = {d.id: d for d in load().healthy_days}
BILL = {
    "doc_type": "purchase_bill",
    "truth": {"supplier_name": "Asha Traders", "invoice_number": "INV-10001", "total_amount": "11800.00"},
}
OTHER = {
    "doc_type": "purchase_bill",
    "truth": {"supplier_name": "Asha Traders", "invoice_number": "INV-10002", "total_amount": "11800.00"},
}

NOISE = {"name": "ModelSlow", "symptom": "model_slow", "status": "firing", "summary": "s"}


def good(day: HealthyDay) -> Result:
    failures = 1 if day.event and day.event.action == "one_model_error" else 0
    return Result(
        sent=10,
        handled=10,
        misread=0,
        model={"answered": 10, "unknown": 0, "failed_on_purpose": failures},
        inbox={"heartbeats": 40, "seconds_since_heartbeat": 30.0, "received": []},
        missing_metrics=[],
        errors=[],
    )


# ---------------------------------------------------------------- rules


def test_every_starter_alert_reports_a_known_symptom_and_a_first_check() -> None:
    groups = yaml.safe_load((ROOT / "rules/starter.yaml").read_text(encoding="utf-8"))["groups"]
    rules = [rule for group in groups for rule in group["rules"]]
    for rule in rules:
        assert rule["labels"]["symptom"] in load().symptoms, rule["alert"]
        assert rule["annotations"]["summary"] and rule["annotations"]["first_check"], rule["alert"]
    assert len({r["alert"] for r in rules}) == len(rules) == 7


def test_prometheus_never_collects_the_test_tools() -> None:
    config = yaml.safe_load((ROOT / "testbed/prometheus.yaml").read_text(encoding="utf-8"))
    targets = [t for job in config["scrape_configs"] for s in job["static_configs"] for t in s["targets"]]
    assert targets == ["exporter:9300"]


# ---------------------------------------------------------------- stand-in model


def test_the_model_answers_the_document_on_the_page() -> None:
    answers = Answers([BILL, OTHER])
    assert answers.find("Asha Traders\nInvoice No.: INV-10002\nGrand Total Rs 11,800.00") is OTHER


def test_the_model_does_not_guess() -> None:
    answers = Answers([BILL, OTHER])
    assert answers.find("Asha Traders Grand Total Rs 11,800.00") is None, "two documents fit equally"
    assert answers.find("something else entirely") is None


def test_a_receipt_with_only_two_values_is_recognised() -> None:
    receipt = {
        "doc_type": "expense_receipt",
        "truth": {"merchant_name": "Ravi Stores", "total_amount": "480.00"},
    }
    answers = Answers([BILL, receipt])
    assert answers.find("Ravi Stores CASH RECEIPT Date: 04/11/2026 Total: Rs 480.00") is receipt
    assert answers.find("Ravi Stores CASH RECEIPT") is None


def test_one_error_on_request_then_answers_again() -> None:
    client = TestClient(create_app(Answers([BILL]), seconds=0))
    body = {"model": "m", "messages": [{"role": "user", "content": "Asha Traders INV-10001 11,800.00"}]}
    client.post("/control/fail-once")
    assert client.post("/api/chat", json=body).status_code == 500
    assert client.post("/api/chat", json=body).json()["done_reason"] == "stop"
    assert client.get("/control/stats").json() == {"answered": 1, "unknown": 0, "failed_on_purpose": 1}


# ---------------------------------------------------------------- the day


def test_traffic_follows_the_catalogue() -> None:
    assert len(schedule(DAYS["H1"])) == (10 + 30) * 4
    assert len(schedule(DAYS["H2"])) == 10 * 4, "the evening before, then nothing"
    rush = schedule(DAYS["H3"])
    assert len([t for t in rush if 900 <= t < 1500]) == 200
    assert len([t for t in rush if t >= 1500]) == 30 * 4
    assert rush == sorted(rush)


@pytest.mark.parametrize("day", DAYS.values(), ids=DAYS)
def test_a_quiet_day_passes(day: HealthyDay) -> None:
    assert judge(day, good(day)) == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda r: r.inbox["received"].append(NOISE), "NOISY: ModelSlow"),
        (lambda r: r.inbox.update(heartbeats=0), "silence proves nothing"),
        (lambda r: r.inbox.update(seconds_since_heartbeat=500), "silence proves nothing"),
        (lambda r: r.missing_metrics.append("smokebell_jobs"), "metrics missing"),
        (lambda r: r.model.update(unknown=2), "did not know 2 documents"),
        (lambda r: r.model.update(failed_on_purpose=3), "3 model errors, expected 0"),
        (lambda r: setattr(r, "handled", 6), "only 6 of 10"),
        (lambda r: r.errors.append("doc-0001.pdf could not be delivered"), "could not be delivered"),
    ],
)  # fmt: skip
def test_silence_alone_is_not_a_pass(change, message: str) -> None:
    result = copy.deepcopy(good(DAYS["H1"]))
    change(result)
    [problem] = judge(DAYS["H1"], result)
    assert message in problem


def test_an_app_that_never_tries_again_may_lose_only_the_call_that_failed() -> None:
    result = good(DAYS["H6"])
    result.handled = 9
    assert judge(DAYS["H6"], result) == ["only 9 of 10 documents were handled"]
    result.left_to_staff = 1
    assert judge(DAYS["H6"], result) == []
    result.handled = 8
    assert judge(DAYS["H6"], result) != []
