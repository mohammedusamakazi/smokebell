"""Freezes the catalogue: a checksum per entry, so no fault, budget or healthy day changes unnoticed."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from smokebell.catalogue import CATALOGUE_DIR, load, load_held_out

LOCK_NAME = "catalogue.lock.json"


def checksums(folder: Path = CATALOGUE_DIR) -> dict[str, str]:
    catalogue, held_out = load(folder), load_held_out(folder)
    entries: dict[str, Any] = {"symptoms": catalogue.symptoms}
    entries |= {f.id: f.model_dump(mode="json") for f in [*catalogue.faults, *held_out.unseen]}
    entries |= {day.id: day.model_dump(mode="json") for day in catalogue.healthy_days}
    entries |= {f"{fault_id} held out": changes for fault_id, changes in held_out.variations.items()}
    return {
        name: hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()[:16]
        for name, entry in entries.items()
    }


def changed(folder: Path = CATALOGUE_DIR) -> list[str]:
    now = checksums(folder)
    path = folder / LOCK_NAME
    before = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return sorted(k for k in now.keys() | before.keys() if now.get(k) != before.get(k))


def freeze(folder: Path = CATALOGUE_DIR) -> None:
    (folder / LOCK_NAME).write_text(json.dumps(checksums(folder), indent=2) + "\n", encoding="utf-8")
