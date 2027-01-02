"""A stand-in for the model server: Ollama's chat API, with the right answer to every known document.

It makes healthy days repeatable on a small CI machine. It is not a model: it says nothing about how well a
real one reads. A document it does not recognise is an error, never a made-up answer.
"""

from __future__ import annotations

import json
import os
import random
import re
import threading
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException


def printed(value: str) -> str:
    """How a value appears on the page: amounts carry thousands separators."""
    try:
        return f"{Decimal(value):,.2f}" if re.fullmatch(r"\d+\.\d\d", value) else value
    except InvalidOperation:
        return value


def squash(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


class Answers:
    def __init__(self, documents: list[dict[str, Any]]) -> None:
        self._documents = [
            ({squash(printed(v)) for k, v in d["truth"].items() if len(v) >= 4 and v != "0.00"}, d)
            for d in documents
            if "key" not in d
        ]
        self._by_key = {squash(d["key"]): d for d in documents if "key" in d}

    def find(self, prompt: str) -> dict[str, Any] | None:
        """The document with the most values on the page. A scan loses some, so not all must match, but at
        least two must (a receipt has no more), and no other document may fit as well."""
        text = squash(prompt)
        if self._by_key:  # notes carry a number
            return next((d for key, d in self._by_key.items() if key in text), None)
        scored = sorted(
            ((sum(v in text for v in values), i) for i, (values, _) in enumerate(self._documents)),
            reverse=True,
        )
        if not scored or scored[0][0] < 2 or (len(scored) > 1 and scored[0][0] == scored[1][0]):
            return None
        return self._documents[scored[0][1]][1]


def reply(document: dict[str, Any], prompt: str) -> dict[str, Any]:
    """In the form that the app asks for. ClaimMend lists the parts it wants; nothing else may come back."""
    if "key" not in document:
        return {"document_type": document["doc_type"], "fields": document["truth"]}
    wanted = re.findall(r"^- ([a-z-]+):", prompt.split("<note>")[0], re.MULTILINE)
    found = [(e, document["truth"][e]) for e in wanted if e in document["truth"]]
    return {"elements": [{"element": e, "quote": quote, "value": None} for e, quote in found]}


def create_app(answers: Answers, seconds: float) -> FastAPI:
    app = FastAPI(title="Stand-in model")
    lock = threading.Lock()
    stats = {"answered": 0, "unknown": 0, "failed_on_purpose": 0}
    pending_failures = [0]
    rng = random.Random(7)

    @app.post("/api/chat")
    def chat(body: dict[str, Any]) -> dict[str, Any]:
        with lock:
            fail = pending_failures[0] > 0
            pending_failures[0] -= int(fail)
            stats["failed_on_purpose"] += int(fail)
            wait = seconds * rng.uniform(0.7, 1.3)
        if fail:
            raise HTTPException(500, "one brief error")
        prompt = body["messages"][-1]["content"]
        document = answers.find(prompt)
        if document is None:
            with lock:
                stats["unknown"] += 1
            raise HTTPException(500, "the stand-in model does not know this document")
        content = json.dumps(reply(document, prompt), ensure_ascii=False)
        time.sleep(wait)
        with lock:
            stats["answered"] += 1
        return {
            "model": body["model"],
            "message": {"role": "assistant", "content": content},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": len(prompt) // 4,
            "eval_count": len(content) // 4,
        }

    @app.post("/control/fail-once")
    def fail_once() -> dict[str, bool]:
        with lock:
            pending_failures[0] += 1
        return {"ok": True}

    @app.get("/control/stats")
    def read_stats() -> dict[str, int]:
        with lock:
            return dict(stats)

    return app


def main() -> None:
    import uvicorn

    documents = json.loads(Path("/work/documents.json").read_text(encoding="utf-8"))
    seconds = float(os.environ.get("ANSWER_SECONDS", "5"))
    uvicorn.run(create_app(Answers(documents), seconds), host="0.0.0.0", port=11434, log_level="warning")  # noqa: S104


if __name__ == "__main__":
    main()
