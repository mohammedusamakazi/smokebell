"""Every fault changes what it should, keeps the shape Ollama promises, and ends by itself."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from smokebell.catalogue import load, load_held_out, settings
from testbed.fault_proxy import SUPPORTED, Proxy, create_app

ANSWER = {
    "document_type": "purchase_bill",
    "fields": {"invoice_number": "INV-10099", "total_amount": "11800.00", "supplier_name": "Asha"},
}


PAGE = "Extract the fields.\nAsha\nInvoice INV-10099\nmany lines\nof goods\nand services\nTotal 11,800.00"


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def reply(answer: dict = ANSWER) -> dict:
    return {"message": {"role": "assistant", "content": json.dumps(answer)}, "eval_count": 100}


def changed(action: str, params: dict) -> dict:
    proxy = Proxy(Clock())
    proxy.start(action, params, minutes=10)
    return json.loads(proxy.after(reply())["message"]["content"])


def test_without_a_fault_nothing_is_touched() -> None:
    proxy = Proxy(Clock())
    assert proxy.before("p") is None and proxy.after(reply()) == reply()
    assert proxy.shorten("prompt") == "prompt" and proxy.extra_seconds(5) == 0


def test_wrong_answers_stay_valid() -> None:
    assert changed("empty_fields", {"share": 1.0}) == {"document_type": "purchase_bill", "fields": {}}
    digits = changed("change_digits", {"digits": 1})["fields"]
    assert digits == {"invoice_number": "INV-10090", "total_amount": "11800.01", "supplier_name": "Asha"}
    assert changed("scale_numbers", {"factor": 100.0})["fields"]["total_amount"] == "1180000.00"
    assert changed("same_category", {"category": "other"})["document_type"] == "other"


def test_a_cut_page_loses_only_what_was_on_the_lost_part() -> None:
    proxy = Proxy(Clock())
    proxy.start("cut_input", {"keep": 0.5}, minutes=10)
    answer = {**ANSWER, "fields": {**ANSWER["fields"], "gstin": "misread by the scan"}}
    fields = json.loads(proxy.after(reply(answer), PAGE)["message"]["content"])["fields"]
    assert set(fields) == {"invoice_number", "supplier_name", "gstin"}, "a value never on the page is kept"


def test_what_the_app_was_given_is_counted() -> None:
    proxy = Proxy(Clock())
    proxy.after(reply())
    proxy.start("more_tokens", {"factor": 3.0}, minutes=10)
    proxy.after(reply())
    assert (proxy.answers, proxy.tokens) == (2, 400)


def test_another_model_answers_only_while_it_is_swapped_in() -> None:
    def server(name: str) -> httpx.AsyncClient:
        def answer(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={**reply(), "model": name + json.loads(request.content)["model"]})

        return httpx.AsyncClient(base_url="http://model", transport=httpx.MockTransport(answer))

    body = {"model": "big", "messages": [{"role": "user", "content": "p"}]}
    with TestClient(create_app(Proxy(), server("standin:"), server("real:"))) as client:
        assert client.post("/api/chat", json=body).json()["model"] == "standin:big"
        start = {"action": "swap_model", "params": {"model": "small"}, "minutes": 5}
        client.post("/control/start", json=start).raise_for_status()
        assert client.post("/api/chat", json=body).json()["model"] == "real:small"
        state = client.get("/control/state").json()
        assert state["running"]["changed"] == 1 and state["answers"] == 2


def test_old_answers_are_repeated_then_refreshed() -> None:
    proxy = Proxy(Clock())
    proxy.start("repeat_answer", {"times": 2}, minutes=10)
    seen = [json.loads(proxy.after(reply({"n": i}))["message"]["content"])["n"] for i in range(6)]
    assert seen == [0, 0, 0, 3, 3, 3]


def test_the_same_item_fails_however_often_it_is_tried() -> None:
    proxy = Proxy(Clock())
    proxy.start("broken_reply", {"share_of_items": 0.25}, minutes=10)
    broken = {p for p in map(str, range(1000)) if proxy.before(p)}
    assert broken == {p for p in map(str, range(1000)) if proxy.before(p)}
    assert 200 < len(broken) < 300


def test_slowing_down() -> None:
    proxy = Proxy(clock := Clock())
    proxy.start("slow", {"factor": 4.0}, minutes=10)
    assert proxy.extra_seconds(5) == 15
    proxy.stop()
    proxy.start("slow_ramp", {"added_per_minute": 0.1}, minutes=30)
    clock.now += 600
    assert proxy.extra_seconds(5) == pytest.approx(5)


def test_a_fault_ends_by_itself() -> None:
    proxy = Proxy(clock := Clock())
    proxy.start("refuse", {"share": 1.0}, minutes=10)
    assert proxy.before("p") == "refuse"
    clock.now += 600
    assert proxy.before("p") is None and proxy.active is None
    assert proxy.finished == [{"action": "refuse", "changed": 1}]


def test_two_faults_never_run_together() -> None:
    proxy = Proxy(Clock())
    proxy.start("refuse", {"share": 1.0}, minutes=10)
    with pytest.raises(ValueError, match="another fault"):
        proxy.start("hang", {"share": 1.0}, minutes=10)


def test_every_version_of_every_proxy_fault_really_does_something() -> None:
    held_out = load_held_out()
    versions = [(f, None) for f in [*load().faults, *held_out.unseen]]
    versions += [
        (load().by_id[i], change) for i, changes in held_out.variations.items() for change in changes
    ]
    tried = 0
    for fault, change in versions:
        if fault.inject.point != "model_proxy" or fault.inject.action not in SUPPORTED:
            continue
        params = {k: v for k, v in settings(fault, change).items() if k != "start_after_minutes"}
        proxy = Proxy(clock := Clock())
        proxy.start(fault.inject.action, params, minutes=60)
        clock.now += 30
        for number in range(60):
            if proxy.before(str(number)) is None:
                proxy.extra_seconds(5)
                proxy.after(reply({**ANSWER, "fields": {**ANSWER["fields"], "n": str(number)}}), PAGE)
        assert proxy.active and proxy.active.changed > 0, (fault.id, change)
        tried += 1
    assert tried == 14 * 3 + 2


def test_the_service_passes_calls_through_and_breaks_them_on_command() -> None:
    model = httpx.AsyncClient(
        base_url="http://model", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply()))
    )
    body = {"model": "m", "messages": [{"role": "user", "content": "p"}]}
    with TestClient(create_app(Proxy(), model)) as client:
        assert client.post("/api/chat", json=body).json() == reply()
        start = {"action": "broken_reply", "params": {"share_of_items": 1.0}, "minutes": 5}
        assert client.post("/control/start", json=start).status_code == 200
        broken = client.post("/api/chat", json=body)
        assert broken.status_code == 200 and "html" in broken.text
        assert client.post("/control/start", json=start).status_code == 409
        assert client.get("/control/state").json()["running"] == {"action": "broken_reply", "changed": 1}
        client.post("/control/stop")
        assert client.post("/api/chat", json=body).json() == reply()
        assert client.post("/control/start", json={**start, "minutes": 600}).status_code == 422
