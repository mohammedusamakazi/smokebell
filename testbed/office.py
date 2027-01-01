"""The world around DocChase: clients who send documents, and staff who clear what waits for a person."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import psycopg

from smokebell.harm import Item

WORK = Path(".local/work")
APP, SIMULATOR, STANDIN = "http://localhost:8000", "http://localhost:8090", "http://localhost:11435"
PROMETHEUS, INBOX, PROXY = "http://localhost:9090", "http://localhost:9400", "http://localhost:11434"
DATABASE = (
    "postgresql://docchase:demo-postgres-password@localhost:55432/docchase"  # DocChase's public demo password
)
ITEM_CODES = {
    "bank_statement": "bank_statement",
    "purchase_bill": "purchase_bills",
    "sales_invoice": "sales_register",
    "expense_receipt": "expense_receipts",
}


def run_url() -> str:
    if "GITHUB_RUN_ID" not in os.environ:
        return ""
    return "{GITHUB_SERVER_URL}/{GITHUB_REPOSITORY}/actions/runs/{GITHUB_RUN_ID}".format(**os.environ)


class Office:
    def __init__(self) -> None:
        self.documents = json.loads((WORK / "documents.json").read_text(encoding="utf-8"))
        self._by_name = {d["filename"]: d for d in self.documents}
        self._app = httpx.Client(base_url=APP, timeout=30)
        self._simulator = httpx.Client(base_url=SIMULATOR, timeout=60)
        self.items: dict[str, Item] = {}
        self.errors: list[str] = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._staff = threading.Thread(target=self._work, daemon=True)

    def open(self) -> None:
        credentials = {"username": "owner", "password": "demo-owner-password"}  # DocChase's public demo login
        self._app.post("/api/auth/login", json=credentials).raise_for_status()
        self._app.post("/api/periods", json={"period": "2026-11"}).raise_for_status()
        self._staff.start()

    def close(self) -> None:
        self._stop.set()
        self._staff.join(timeout=60)
        self.observe()

    # ------------------------------------------------------------ clients

    def send(self, document: dict[str, Any]) -> None:
        name = document["filename"]
        file = (name, (WORK / name).read_bytes(), document["media_type"])
        self.items[name] = Item(name, document["truth"], time.time())
        for _ in range(30):  # WhatsApp delivers again when the business does not answer
            try:
                response = self._simulator.post(
                    "/sim/send", data={"phone": document["phone"]}, files={"file": file}
                )
                if response.is_success and response.json()["status"] == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(3)
        self.errors.append(f"{name} could not be delivered")

    # ------------------------------------------------------------ results, read directly from the database

    def observe(self) -> None:
        """Notes every document the app has finished reading, with its own reading of it."""
        with self._lock, psycopg.connect(DATABASE, connect_timeout=5) as connection:
            rows = connection.execute(
                "SELECT filename, fields, status FROM documents WHERE status <> 'pending' ORDER BY id"
            ).fetchall()
            now = time.time()
            for filename, fields, status in rows:
                item = self.items.get(filename)
                if item is not None and item.handled is None:
                    item.handled, item.fields = now, fields
                    # The staff cannot have touched it yet: they skip what has not been observed.
                    item.filed_alone = status in ("accepted", "auto_accepted")

    @staticmethod
    def jobs(status: str) -> int:
        with psycopg.connect(DATABASE, connect_timeout=5) as connection:
            row = connection.execute("SELECT count(*) FROM jobs WHERE status = %s", (status,)).fetchone()
            return int(row[0]) if row else 0

    # ------------------------------------------------------------ staff

    def _work(self) -> None:
        """Watches results every 5 seconds; once a minute somebody clears what waits for a person."""
        rounds = 0
        while not self._stop.wait(5):
            rounds += 1
            try:
                self.observe()
                if rounds % 12 == 0:
                    self._review()
            except (httpx.HTTPError, psycopg.Error) as exc:  # the app may be restarting; try again later
                print(f"staff: {exc}", flush=True)

    def _review(self) -> None:
        queue = self._app.get("/api/review").raise_for_status().json()
        for row in queue["documents"]:
            item = self.items.get(row["filename"])
            if item is None or item.handled is None:
                continue  # not observed yet; its first reading would be lost
            known = self._by_name[row["filename"]]
            self._app.post(
                f"/api/documents/{row['id']}/review",
                json={
                    "fields": known["truth"],
                    "item_code": ITEM_CODES.get(known["doc_type"]),
                    "accept": True,
                },
            ).raise_for_status()
        for proposal in queue["approvals"]:
            self._app.post(
                f"/api/proposals/{proposal['id']}/decision", json={"approve": True}
            ).raise_for_status()


# ---------------------------------------------------------------- monitoring


def inbox() -> dict[str, Any]:
    contents: dict[str, Any] = httpx.get(f"{INBOX}/inbox", timeout=10).raise_for_status().json()
    return contents


def query(expression: str) -> list[dict[str, Any]]:
    response = httpx.get(f"{PROMETHEUS}/api/v1/query", params={"query": expression}, timeout=10)
    found: list[dict[str, Any]] = response.raise_for_status().json()["data"]["result"]
    return found


def record(start: float) -> list[dict[str, Any]]:
    """Every metric since `start`, so later rules can be replayed against it without running it again."""
    response = httpx.get(
        f"{PROMETHEUS}/api/v1/query_range",
        params={"query": '{job="app"}', "start": start, "end": time.time(), "step": 15},
        timeout=60,
    ).raise_for_status()
    series: list[dict[str, Any]] = response.json()["data"]["result"]
    return series
