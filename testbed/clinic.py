"""The world around ClaimMend: a clinic system that exports claims and notes, and billing staff who decide.

ClaimMend asks its model only for what a claim lacks. So every claim here lacks something, and the doctor's
free-text note holds it, except for some notes that really do not.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import psycopg

from smokebell.harm import Item
from testbed.world import WORK, World

OUTBOX = WORK / "his/outbox"  # the folder that the clinic system writes to and ClaimMend empties
ASK, FIX = "send_doctor_query", "apply_claim_fix"


def same(got: str, want: str) -> bool:
    """Is this the sentence the doctor wrote? As in ClaimMend's evals, a few words more or less are fine."""
    a, b = (re.sub(r"\s+", " ", text).strip(" .").casefold() for text in (got, want))
    return bool(a) and ((a in b and len(a) >= 0.6 * len(b)) or (b in a and len(b) >= 0.6 * len(a)))


def verdict(proposal: dict[str, Any], truth: dict[str, str]) -> bool:
    """What a careful person decides who has the doctor's note open."""
    action = proposal["payload"]
    if proposal["action"] == ASK:
        return not set(action["elements"]) & set(truth)  # no need to ask for what is in the note
    if proposal["action"] == FIX and proposal["source"] == "notes":
        fix = action["fix"]
        return same(str(fix.get("text", "")), truth.get(fix["category"], ""))
    return True


def drop(path: Path, text: str) -> None:
    """Writes a file so that nobody can read half of it."""
    hidden = path.with_name(f".{path.name}")
    hidden.write_text(text, encoding="utf-8")
    hidden.rename(path)


class Clinic(World):
    name = "claimmend"
    database = "postgresql://claimmend:demo-postgres-password@localhost:55432/claimmend"  # its demo password
    tries_again = False  # v0.1.0 leaves such a note unread, for staff to see

    def __init__(self) -> None:
        super().__init__()
        self._case_of: dict[int, str] = {}

    def send(self, document: dict[str, Any]) -> None:
        name = document["filename"]
        self.items[name] = Item(name, document["truth"], time.time())
        drop(OUTBOX / "claims" / f"{name}.json", document["claim"])
        drop(OUTBOX / "notes" / f"{name}.txt", document["note"])

    def _observe(self, connection: psycopg.Connection[Any]) -> None:
        """A note counts as read when the model's answer was usable. Until then, nobody has read it."""
        rows = connection.execute(
            """SELECT c.id, c.encounter,
                 (SELECT json_agg(p.payload) FROM proposals p WHERE p.case_id = c.id AND p.source = 'notes')
               FROM claim_cases c WHERE EXISTS (
                 SELECT FROM audit_log a WHERE a.event = 'note_read' AND a.entity_id = c.id::text
                   AND a.data ->> 'model_failed' = 'false')"""
        ).fetchall()
        now = time.time()
        for case, encounter, proposed in rows:
            self._case_of[case] = encounter
            item = self.items.get(encounter)
            if item is None or item.handled is not None:
                continue
            item.handled, item.fields = now, {}
            for action in proposed or []:
                if action["type"] == ASK:
                    item.asked = item.asked or bool(set(action["elements"]) & set(item.truth))
                elif action["type"] == FIX and "text" in action["fix"]:
                    element, text = action["fix"]["category"], action["fix"]["text"]
                    want = item.truth.get(element, "")
                    item.fields[element] = want if same(text, want) else text

    def _review(self) -> None:
        for proposal in self._app.get("/api/proposals").raise_for_status().json():
            item = self.items.get(self._case_of.get(proposal["case_id"], ""))
            if item is None:
                continue  # not observed yet
            body = {"approve": verdict(proposal, item.truth)}
            response = self._app.post(f"/api/proposals/{proposal['id']}/decide", json=body)
            if response.status_code != 403:  # an earlier decision in this round replaced it
                response.raise_for_status()

    def waiting(self) -> int:
        with self._lock, self._connection() as connection:
            row = connection.execute("SELECT count(*) FROM proposals WHERE status = 'pending'").fetchone()
            return int(row[0]) if row else 0

    def jobs(self, status: str) -> int:
        """Notes are read straight from the folder; a file leaves it when its work is done."""
        if status != "queued":
            return 0
        return sum(1 for kind in ("claims", "notes") for p in (OUTBOX / kind).glob("[!.]*") if p.is_file())
