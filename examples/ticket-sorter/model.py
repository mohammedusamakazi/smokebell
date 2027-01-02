"""A stand-in for the model server, so that the example is free and always gives the same answers."""

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        team = "billing" if "invoice" in body["messages"][-1]["content"] else "support"
        time.sleep(1)
        message = {"role": "assistant", "content": json.dumps({"team": team})}
        answer = {"choices": [{"index": 0, "message": message}], "usage": {"completion_tokens": 8}}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(answer).encode())

    def log_message(self, *_: object) -> None:
        pass


ThreadingHTTPServer(("0.0.0.0", 8001), Handler).serve_forever()
