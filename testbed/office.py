"""The world around DocChase: clients who send documents, and staff who clear what waits for a person."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import httpx
import psycopg

from smokebell.harm import Item
from testbed.world import WORK, World

SIMULATOR = "http://localhost:8090"
ITEM_CODES = {
    "bank_statement": "bank_statement",
    "purchase_bill": "purchase_bills",
    "sales_invoice": "sales_register",
    "expense_receipt": "expense_receipts",
}


class Office(World):
    name = "docchase"
    database = "postgresql://docchase:demo-postgres-password@localhost:55432/docchase"  # its demo password

    def __init__(self) -> None:
        super().__init__()
        self._simulator = httpx.Client(base_url=SIMULATOR, timeout=60)

    def _begin(self) -> None:
        self._app.post("/api/periods", json={"period": "2026-11"}).raise_for_status()

    def send(self, document: dict[str, Any]) -> None:
        name = document["filename"]
        file = (name, (WORK / name).read_bytes(), document["media_type"])
        self.items[name] = Item(name, document["truth"], time.time())
        tries = 30 if self._kept is None else 1
        for _ in range(tries):  # WhatsApp delivers again when the business does not answer
            try:
                response = self._simulator.post(
                    "/sim/send", data={"phone": document["phone"]}, files={"file": file}
                )
                if response.is_success and response.json()["status"] == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(3)
        if self._kept is None:  # otherwise being refused is the failure we caused: the item stays unhandled
            self.errors.append(f"{name} could not be delivered")

    def _observe(self, connection: psycopg.Connection[Any]) -> None:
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

    def waiting(self) -> int:
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT (SELECT count(*) FROM documents WHERE status = 'needs_review')"
                " + (SELECT count(*) FROM proposals WHERE status = 'pending')"
            ).fetchone()
            return int(row[0]) if row else 0

    def lower_autonomy(self, level: int) -> Callable[[], None]:
        """Through DocChase's own settings page. Back again only in its database: it lets nobody raise a level
        by hand that the app has not earned."""
        levels = self._app.get("/api/settings").raise_for_status().json()["autonomy"]
        lowered = [name for name, now in levels.items() if now > level]
        for name in lowered:
            body = {"action_type": name, "level": level, "reason": "trying something out"}
            self._app.post("/api/settings/autonomy", json=body).raise_for_status()

        def restore() -> None:
            with psycopg.connect(self.database, connect_timeout=5) as connection:
                connection.execute(
                    "UPDATE settings SET value = %s WHERE key = 'autonomy'", (json.dumps(levels),)
                )

        return restore

    def jobs(self, status: str) -> int:
        with psycopg.connect(self.database, connect_timeout=5) as connection:
            row = connection.execute("SELECT count(*) FROM jobs WHERE status = %s", (status,)).fetchone()
            return int(row[0]) if row else 0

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
