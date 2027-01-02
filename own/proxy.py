"""Stands between your app and its model. Understands Ollama and every server with OpenAI's chat format.

Whatever it does not know it passes on unchanged.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response

from testbed.fault_proxy import Fault, Json, Proxy

CHAT = {"/api/chat", "/api/generate", "/v1/chat/completions", "/chat/completions"}
NOT_PASSED_ON = {"host", "content-length", "connection", "transfer-encoding", "accept-encoding"}


def emptied(value: Any) -> Any:
    """The same shape with nothing in it."""
    if isinstance(value, dict):
        return {k: emptied(v) for k, v in value.items()}
    if isinstance(value, list):
        return []
    return "" if isinstance(value, str) else None


def other_digits(value: Any) -> Any:
    """The last digit of every text and number, changed."""
    if isinstance(value, dict):
        return {k: other_digits(v) for k, v in value.items()}
    if isinstance(value, list):
        return [other_digits(v) for v in value]
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return value
    text = list(str(value))
    for i in range(len(text) - 1, -1, -1):
        if text[i].isdigit():
            text[i] = str((int(text[i]) + 1) % 10)
            break
    return type(value)("".join(text))


class AnyProxy(Proxy):
    """The same faults for answers of any shape, and for plain text."""

    def _change(self, fault: Fault, content: str, prompt: str) -> str:
        if fault.action in {"invalid_json", "repeat_answer"}:
            return super()._change(fault, content, prompt)
        if fault.action not in {"empty_fields", "change_digits"}:
            return content
        change = emptied if fault.action == "empty_fields" else other_digits
        try:
            return json.dumps(change(json.loads(content)), ensure_ascii=False)
        except ValueError:
            return str(change(content))

    def edit(self, reply: Json, prompt: str) -> Json:
        """Takes the text and the token count out of either format, changes them, and puts them back."""
        if reply.get("choices"):
            usage, count = reply.get("usage") or {}, "completion_tokens"
            first, *others = reply["choices"]
            text = first.get("message", {}).get("content")
        else:
            usage, count = reply, "eval_count"
            text = reply.get("message", reply).get("content", reply.get("response"))
        if not isinstance(text, str):
            return reply  # a tool call, for example
        plain = {"message": {"content": text}, "eval_count": int(usage.get(count) or 0)}
        edited = self.after(plain, prompt)
        text, tokens = edited["message"]["content"], edited["eval_count"]
        if reply.get("choices"):
            choice = {**first, "message": {**first["message"], "content": text}}
            reply = {**reply, "choices": [choice, *others]}
            return {**reply, "usage": {**usage, count: tokens}} if usage else reply
        reply = {**reply, count: tokens} if count in reply else reply
        return (
            {**reply, "message": {**reply["message"], "content": text}}
            if "message" in reply
            else {**reply, "response": text}
        )


def prompt_of(body: Json) -> str:
    return str((body.get("messages") or [{}])[-1].get("content", body.get("prompt", "")))


def create_app(proxy: AnyProxy, model: httpx.AsyncClient, complaints: list[str]) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await model.aclose()

    app = FastAPI(title="SmokeBell fault proxy (test copies only)", lifespan=lifespan)

    async def pass_on(request: Request, content: bytes) -> httpx.Response:
        headers = {k: v for k, v in request.headers.items() if k.lower() not in NOT_PASSED_ON}
        url = httpx.URL(path=request.url.path, query=request.url.query.encode())
        return await model.request(request.method, url, headers=headers, content=content)

    def returned(answer: httpx.Response) -> Response:
        return Response(answer.content, answer.status_code, media_type=answer.headers.get("content-type"))

    @app.api_route("/{path:path}", methods=["GET", "POST", "HEAD", "DELETE"])
    async def any_call(path: str, request: Request) -> Response:
        content = await request.body()
        if request.method != "POST" or request.url.path not in CHAT:
            return returned(await pass_on(request, content))
        body = json.loads(content)
        if body.get("stream", request.url.path.startswith("/api/")):
            complaints.append("the app asks its model for a stream; SmokeBell needs `stream: false`")
            return Response(complaints[-1], 400)
        prompt = prompt_of(body)
        match proxy.before(prompt):
            case "refuse":
                return Response("refused", 503)
            case "hang":
                while proxy.active is not None:
                    await asyncio.sleep(1)
                return Response("hung", 503)
        started = time.monotonic()
        answer = await pass_on(request, content)
        if answer.is_error:
            return returned(answer)
        await asyncio.sleep(proxy.extra_seconds(time.monotonic() - started))
        edited = proxy.edit(answer.json(), prompt)
        return Response(json.dumps(edited, ensure_ascii=False), media_type="application/json")

    return app
