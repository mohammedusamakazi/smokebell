"""Sits between the app and its model, and breaks the conversation on command.

It passes everything through until a fault is started, and every fault ends by itself after a time limit, so
a crashed test cannot leave one running. It exists only in the test environment: see T1 to T3 in
docs/threat-model.md.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
import zlib
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

from smokebell.catalogue import ACTIONS, Params, check_params
from testbed.standin_model import printed, squash

MAX_MINUTES = 60
Json = dict[str, Any]


# ---------------------------------------------------------------- wrong but valid answers


def empty_fields(answer: Json) -> Json:
    return {k: _emptied(v) for k, v in answer.items()}


def _emptied(value: Any) -> Any:
    if isinstance(value, dict):
        return {}
    return [] if isinstance(value, list) else value


def change_digits(answer: Json, digits: int) -> Json:
    """Change the last `digits` digits of every number: 11800.00 becomes 11801.11 with three."""

    def change(text: str) -> str:
        left = digits
        out = []
        for ch in reversed(text):
            if ch.isdigit() and left:
                ch = str((int(ch) + 1) % 10)
                left -= 1
            out.append(ch)
        return "".join(reversed(out))

    return _each_text(answer, change)


def scale_numbers(answer: Json, factor: float) -> Json:
    def scale(text: str) -> str:
        return f"{float(text) * factor:.2f}" if re.fullmatch(r"\d+\.\d\d", text) else text

    def in_prose(text: str) -> str:
        return re.sub(r"\d+(\.\d+)?", lambda m: f"{float(m[0]) * factor:g}", text)

    return _each_text(answer, scale, in_prose)


def same_category(answer: Json, category: str) -> Json:
    return {**answer, "document_type": category} if "document_type" in answer else answer


def only_visible(answer: Json, whole: str, seen: str) -> Json:
    """What an honest model says about a page that was cut short: nothing about the part it did not get."""
    page, rest = squash(whole), squash(seen)

    def lost(value: Any) -> bool:
        text = squash(printed(value)) if isinstance(value, str) else ""
        return bool(text) and text in page and text not in rest

    if "elements" in answer:
        return {**answer, "elements": [e for e in answer["elements"] if not lost(e["quote"])]}
    fields = {k: v for k, v in answer.get("fields", {}).items() if not lost(v)}
    return {**answer, "fields": fields}


def _each_text(
    answer: Json, change: Callable[[str], str], in_prose: Callable[[str], str] | None = None
) -> Json:
    """DocChase asks for named values, ClaimMend for sentences quoted from a note."""
    if "elements" in answer:
        quotes = [{**e, "quote": (in_prose or change)(e["quote"])} for e in answer["elements"]]
        return {**answer, "elements": quotes}
    return {
        k: {n: change(v) if isinstance(v, str) else v for n, v in value.items()}
        if isinstance(value, dict)
        else value
        for k, value in answer.items()
    }


# ---------------------------------------------------------------- the running fault


@dataclass
class Fault:
    action: str
    params: Params
    started: float
    ends: float
    changed: int = 0  # calls this fault really touched
    kept: list[str] = field(default_factory=list)  # repeat_answer: the answer being repeated, and how often


def _part(prompt: str) -> float:
    """A fixed place between 0 and 1 for this prompt."""
    return zlib.crc32(prompt.encode()) % 100 / 100


class Proxy:
    def __init__(self, clock: Callable[[], float] = time.monotonic, seed: int = 11) -> None:
        self._clock = clock
        self._rng = random.Random(seed)
        self._fault: Fault | None = None
        self.finished: list[Json] = []
        self.answers = self.tokens = 0  # everything the app was given, for the harm check on cost

    def start(self, action: str, params: Params, minutes: float) -> None:
        check_params("model_proxy", action, params)
        if self.active is not None:
            raise ValueError("another fault is running")
        now = self._clock()
        self._fault = Fault(action, params, now, now + minutes * 60)

    def stop(self) -> None:
        if self._fault is not None:
            self.finished.append({"action": self._fault.action, "changed": self._fault.changed})
        self._fault = None

    @property
    def active(self) -> Fault | None:
        if self._fault is not None and self._clock() >= self._fault.ends:
            self.stop()
        return self._fault

    def _number(self, name: str) -> float:
        assert self._fault is not None
        return float(self._fault.params[name])

    def before(self, prompt: str) -> str | None:
        """What to do instead of asking the model: refuse, hang, broken_reply, or None to go on."""
        fault = self.active
        if fault is None:
            return None
        if fault.action in {"refuse", "hang"} and self._rng.random() < self._number("share"):
            fault.changed += 1
            return fault.action
        # The same item fails every time, however often it is tried.
        if fault.action == "broken_reply" and _part(prompt) < self._number("share_of_items"):
            fault.changed += 1
            return "broken_reply"
        if fault.action == "freeze":
            minutes = (self._clock() - fault.started) / 60
            if minutes % self._number("every_minutes") < self._number("freeze_minutes"):
                fault.changed += 1
                return "freeze"
        return None

    def shorten(self, prompt: str) -> str:
        fault = self.active
        if fault is None or fault.action != "cut_input":
            return prompt
        return prompt[: int(len(prompt) * self._number("keep"))]

    @property
    def other_model(self) -> str | None:
        """The model that answers instead, while one is swapped in."""
        fault = self.active
        return str(fault.params["model"]) if fault and fault.action == "swap_model" else None

    def extra_seconds(self, took: float) -> float:
        fault = self.active
        if fault is None:
            return 0.0
        if fault.action in {"slow", "more_tokens"}:
            fault.changed += fault.action == "slow"
            return took * (self._number("factor") - 1)
        if fault.action == "slow_ramp":
            fault.changed += 1
            return took * self._number("added_per_minute") * (self._clock() - fault.started) / 60
        return 0.0

    def after(self, reply: Json, prompt: str = "") -> Json:
        """The model's reply, changed. It keeps the shape Ollama promises."""
        reply = self._changed(reply, prompt)
        self.answers += 1
        self.tokens += int(reply.get("eval_count", 0))
        return reply

    def _changed(self, reply: Json, prompt: str) -> Json:
        fault = self.active
        if fault is None:
            return reply
        if fault.action == "swap_model":
            fault.changed += 1
            return reply
        content = str(reply["message"]["content"])
        changed = self._change(fault, content, prompt)
        if changed != content:
            fault.changed += 1
        reply = {**reply, "message": {**reply["message"], "content": changed}}
        if fault.action == "more_tokens":
            fault.changed += 1
            reply["eval_count"] = int(reply["eval_count"] * self._number("factor"))
        return reply

    def _change(self, fault: Fault, content: str, prompt: str) -> str:
        if fault.action == "invalid_json":
            return content[: len(content) // 2] if self._rng.random() < self._number("share") else content
        if fault.action == "repeat_answer":
            if not fault.kept or len(fault.kept) > self._number("times"):
                fault.kept = [content]
                return content
            fault.kept.append(content)
            return fault.kept[0]
        answer = json.loads(content)
        if fault.action == "empty_fields" and self._rng.random() < self._number("share"):
            answer = empty_fields(answer)
        elif fault.action == "change_digits":
            answer = change_digits(answer, int(self._number("digits")))
        elif fault.action == "scale_numbers":
            answer = scale_numbers(answer, self._number("factor"))
        elif fault.action == "cut_input":
            answer = only_visible(answer, prompt, self.shorten(prompt))
        elif fault.action == "same_category":
            answer = same_category(answer, str(fault.params["category"]))
        else:
            return content
        return json.dumps(answer)


# ---------------------------------------------------------------- the service


class StartFault(BaseModel):
    action: str
    params: Params
    minutes: float = Field(gt=0, le=MAX_MINUTES)


def create_app(proxy: Proxy, model: httpx.AsyncClient, real: httpx.AsyncClient | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await model.aclose()

    app = FastAPI(title="Fault proxy (test environment only)", lifespan=lifespan)

    @app.post("/api/chat")
    async def chat(body: Json) -> Response:
        last = body["messages"][-1]
        match proxy.before(str(last["content"])):
            case "refuse":
                raise HTTPException(503, "refused")
            case "hang":
                while proxy.active is not None:  # until the caller gives up or the fault ends
                    await asyncio.sleep(1)
                raise HTTPException(503, "hung")
            case "broken_reply":
                return Response("<html>upstream error</html>", media_type="text/html")
            case "freeze":
                while proxy.before(str(last["content"])) == "freeze":
                    await asyncio.sleep(1)
        started = time.monotonic()
        # The stand-in model knows a document only by its whole page, so a cut page is cut out of the answer.
        if (other := proxy.other_model) and real is not None:
            answer = await real.post("/api/chat", json={**body, "model": other})
        else:
            answer = await model.post("/api/chat", json=body)
        if answer.is_error:
            raise HTTPException(answer.status_code, "the model failed")
        await asyncio.sleep(proxy.extra_seconds(time.monotonic() - started))
        return Response(
            json.dumps(proxy.after(answer.json(), str(last["content"]))), media_type="application/json"
        )

    @app.post("/control/start")
    async def start(fault: StartFault) -> Json:
        try:
            proxy.start(fault.action, fault.params, fault.minutes)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.post("/control/stop")
    async def stop() -> Json:
        proxy.stop()
        return {"ok": True}

    @app.get("/control/state")
    async def state() -> Json:
        fault = proxy.active
        running = {"action": fault.action, "changed": fault.changed} if fault else None
        return {
            "running": running,
            "finished": proxy.finished,
            "answers": proxy.answers,
            "tokens": proxy.tokens,
        }

    return app


SUPPORTED = {action for point, action in ACTIONS if point == "model_proxy"}


def main() -> None:
    import uvicorn

    model = httpx.AsyncClient(base_url=os.environ.get("MODEL_URL", "http://model:11434"), timeout=300)
    real = httpx.AsyncClient(base_url=os.environ.get("REAL_MODEL_URL", "http://weak:11434"), timeout=300)
    uvicorn.run(create_app(Proxy(), model, real), host="0.0.0.0", port=11434, log_level="warning")  # noqa: S104


if __name__ == "__main__":
    main()
