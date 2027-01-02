"""SmokeBell for your own app: the file you write, the proxy for both chat formats, and the verdicts."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from own.config import MODEL_FAILURES, Config, Failure, load
from own.proxy import AnyProxy, create_app
from own.run import Broken, Experiment, report
from smokebell.catalogue import check_params

ROOT = Path(__file__).parents[1]
BASE: dict[str, Any] = {
    "model_url": "http://model",
    "send": {"command": "true", "every_seconds": 5},
    "harmed": "false",
    "healthy_minutes": 1,
}


def config(*failures: dict[str, Any], **more: Any) -> Config:
    return Config.model_validate({**BASE, "failures": list(failures), **more})


DOWN = {"cause": "model-down", "alerts": ["ModelErrors"], "within_minutes": 5}


# ---------------------------------------------------------------- the file


def test_the_example_is_valid_and_every_cause_is_one_the_proxy_knows() -> None:
    assert len(load(ROOT / "examples/ticket-sorter/smokebell.yaml").failures) == 4
    for action, params in MODEL_FAILURES.values():
        check_params("model_proxy", action, params)


@pytest.mark.parametrize(
    "failure",
    [
        {**DOWN, "cause": "model-dwon"},
        {**DOWN, "alerts": []},
        {**DOWN, "container": "app"},
        {**DOWN, "cause": "container-stopped"},
        {**DOWN, "typo": 1},
    ],
)
def test_mistakes_in_the_file_are_refused(failure: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        config(failure)


def test_a_failure_is_listed_once() -> None:
    with pytest.raises(ValidationError, match="listed twice"):
        config(DOWN, DOWN)


# ---------------------------------------------------------------- the proxy

CONTENT = json.dumps({"team": "billing", "amount": 120, "urgent": True, "tags": ["a"]})
OPENAI = {
    "choices": [{"index": 0, "message": {"role": "assistant", "content": CONTENT}}],
    "usage": {"completion_tokens": 8},
}
OLLAMA = {"message": {"role": "assistant", "content": CONTENT}, "eval_count": 8}
GENERATE = {"response": CONTENT, "eval_count": 8}


def ask(
    action: str | None, answer: dict[str, Any], path: str, **body: Any
) -> tuple[httpx.Response, list[str], list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def model(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=answer)

    proxy, complaints = AnyProxy(), []
    upstream = httpx.AsyncClient(base_url="http://model", transport=httpx.MockTransport(model))
    if action:
        proxy.start(*MODEL_FAILURES[action], minutes=1)
    with TestClient(create_app(proxy, upstream, complaints)) as client:
        sent = {"messages": [{"role": "user", "content": "hi"}], "stream": False, **body}
        return client.post(path, json=sent, headers={"Authorization": "Bearer k"}), complaints, seen


@pytest.mark.parametrize(
    ("answer", "path", "content"),
    [
        (OPENAI, "/v1/chat/completions", lambda a: a["choices"][0]["message"]["content"]),
        (OLLAMA, "/api/chat", lambda a: a["message"]["content"]),
        (GENERATE, "/api/generate", lambda a: a["response"]),
    ],
)
def test_both_formats(answer: dict[str, Any], path: str, content: Callable[[Any], str]) -> None:
    reply, _, seen = ask(None, answer, path)
    assert reply.json() == answer, "without a fault nothing is touched"
    assert seen[0].headers["authorization"] == "Bearer k" and seen[0].url.path == path
    empty = json.loads(content(ask("empty-answers", answer, path)[0].json()))
    assert empty == {"team": "", "amount": None, "urgent": None, "tags": []}
    digits = json.loads(content(ask("changed-digits", answer, path)[0].json()))
    assert digits == {"team": "billing", "amount": 121, "urgent": True, "tags": ["a"]}
    with pytest.raises(ValueError):
        json.loads(content(ask("invalid-json", answer, path)[0].json()))
    dear = ask("model-costs-more", answer, path)[0].json()
    assert dear.get("usage", {}).get("completion_tokens", dear.get("eval_count")) == 24
    assert ask("model-down", answer, path)[0].status_code == 503


def test_plain_text_can_be_wrong_too() -> None:
    plain = {"message": {"content": "You owe 120 rupees"}, "eval_count": 5}
    assert ask("changed-digits", plain, "/api/chat")[0].json()["message"]["content"] == "You owe 121 rupees"
    assert ask("empty-answers", plain, "/api/chat")[0].json()["message"]["content"] == ""


def test_what_it_does_not_know_passes_and_a_stream_is_refused() -> None:
    tool = {"choices": [{"message": {"content": None, "tool_calls": [1]}}], "usage": {"completion_tokens": 1}}
    assert ask("empty-answers", tool, "/v1/chat/completions")[0].json() == tool
    assert ask("model-down", {"data": [1]}, "/v1/embeddings")[0].json() == {"data": [1]}
    for path, body in (("/v1/chat/completions", {"stream": True}), ("/api/chat", {"stream": True})):
        reply, complaints, seen = ask(None, OPENAI, path, **body)
        assert reply.status_code == 400 and complaints and not seen


# ---------------------------------------------------------------- the verdicts


class Pretend:
    """An app that is harmed some time after the cause, and alerts that follow after some more."""

    def __init__(self, harm: float | None = 10, alert: float | None = 30, name: str = "ModelErrors") -> None:
        self.time, self.harm, self.alert, self.name = 0.0, harm, alert, name
        self.since: float | None = None
        self.inbox: list[dict[str, Any]] = []
        self.always_harmed = self.stays_broken = False
        self.complaint: list[str] = []
        self.undone = 0

    def now(self) -> float:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.time += seconds
        due = self.since is not None and self.alert is not None and self.time >= self.since + self.alert
        if due and (not self.inbox or self.inbox[-1]["status"] == "resolved"):
            self.inbox.append({"at": self.time, "name": self.name, "status": "firing"})

    def harmed(self) -> bool:
        broken = self.since is not None and self.harm is not None and self.time >= self.since + self.harm
        return broken or self.always_harmed

    def received(self) -> list[dict[str, Any]]:
        return list(self.inbox)

    def complaints(self) -> list[str]:
        return self.complaint

    def cause(self, failure: Failure, minutes: float) -> Callable[[], None]:
        self.since = self.time

        def undo() -> None:
            self.undone += 1
            if not self.stays_broken:
                self.since = None
                if self.inbox:
                    self.inbox.append({"at": self.time, "name": self.name, "status": "resolved"})

        return undo


def verdict(around: Pretend) -> tuple[str, float | None]:
    experiment = Experiment(config(DOWN), around)
    experiment.run()
    assert around.undone == 1
    return experiment.results[0].verdict, experiment.results[0].minutes


def test_verdicts() -> None:
    assert verdict(Pretend(alert=130)) == ("DETECTED", 2.0)
    assert verdict(Pretend(alert=10 + 330)) == ("LATE", 5.5)
    assert verdict(Pretend(alert=None)) == ("MISSED", None)
    assert verdict(Pretend(name="SomethingElse")) == ("MISSED", None)
    assert verdict(Pretend(harm=None, alert=None)) == ("INVALID", None)


def test_an_alert_before_the_harm_counts_as_noticed() -> None:
    found, minutes = verdict(Pretend(harm=120, alert=30))
    assert found == "DETECTED" and minutes is not None and minutes < 0


def test_a_broken_experiment_says_so_and_undoes_the_failure() -> None:
    noisy = Pretend()
    noisy.inbox.append({"at": 0, "name": "Noise", "status": "firing"})
    harmed = Pretend()
    harmed.always_harmed = True
    streaming = Pretend()
    streaming.complaint = ["no streams"]
    for around, why in ((noisy, "Noise fired"), (harmed, "reports harm"), (streaming, "no streams")):
        with pytest.raises(Broken, match=why):
            Experiment(config(DOWN), around).run()
    stuck = Pretend()
    stuck.stays_broken = True
    experiment = Experiment(config(DOWN), stuck)
    with pytest.raises(Broken, match="did not recover"):
        experiment.run()
    assert stuck.undone == 1 and experiment.results[0].verdict == "DETECTED", "what was measured is kept"
    assert "The experiment broke" in report(experiment.results, "it did not recover")


def test_the_report_counts_only_what_was_scored() -> None:
    experiment = Experiment(config(DOWN, {**DOWN, "cause": "model-slow"}), Pretend(harm=None, alert=None))
    experiment.run()
    assert "**0 of 0**" in report(experiment.results) and "not scored" in report(experiment.results)
