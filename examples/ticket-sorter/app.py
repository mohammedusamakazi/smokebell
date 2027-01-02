"""A very small AI service: it asks a model which team a support ticket belongs to. Standard library only."""

import json
import os
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock

MODEL = os.environ["MODEL_URL"] + "/v1/chat/completions"
LOCK = Lock()
CALLS = {"ok": 0, "error": 0}
SECONDS = [0.0]
SORTED: list[dict] = []  # what became of each ticket, newest last


def sort(ticket: dict) -> str | None:
    body = {"model": "any", "messages": [{"role": "user", "content": ticket["text"]}]}
    request = urllib.request.Request(MODEL, json.dumps(body).encode(), {"Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            content = json.load(answer)["choices"][0]["message"]["content"]
        team, outcome = json.loads(content)["team"], "ok"
    except (OSError, ValueError, KeyError):
        team, outcome = None, "error"
    with LOCK:
        CALLS[outcome] += 1
        SECONDS[0] += time.monotonic() - started
    return team


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        ticket = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        team = sort(ticket)
        with LOCK:
            SORTED.append({"ticket": ticket["text"], "team": team})
        self.reply(json.dumps({"team": team}))

    def do_GET(self) -> None:
        if self.path == "/metrics":
            with LOCK:
                lines = [f'tickets_model_calls_total{{outcome="{k}"}} {v}' for k, v in CALLS.items()]
                lines.append(f"tickets_model_seconds_total {SECONDS[0]}")
            self.reply("\n".join(lines) + "\n", "text/plain; version=0.0.4")
        else:
            with LOCK:
                self.reply(json.dumps(SORTED[-3:]))

    def reply(self, text: str, kind: str = "application/json") -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)  # Prometheus refuses metrics without one
        self.end_headers()
        self.wfile.write(text.encode())

    def log_message(self, *_: object) -> None:
        pass


ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
