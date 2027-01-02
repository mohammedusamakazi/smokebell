"""Prepares a day's claims and doctor's notes for ClaimMend, with the right answers.

Runs inside ClaimMend's own image, because it uses ClaimMend's synthetic clinic:

    python make_notes.py --count 160 --unusual-share 0.0 --out /work

Every claim lacks a part that only a free-text note can supply, because otherwise the model is never asked.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from claimmend.codes import load_codes
from claimmend.config import ROOT
from claimmend.fhir.build import claim_bundle
from claimmend.notes.reader import read_note
from simulator.month import DEFECT_MIX
from synth.notes import narrative
from synth.scenarios import SCENARIOS
from synth.visits import NARRATIVE, _eligible_patient, make_visit  # ClaimMend v0.1.0
from synth.world import build_clinics

LANGUAGES = (("en", 0.5), ("ar", 0.3), ("mixed", 0.2))  # as in ClaimMend's own generator
ASKED = NARRATIVE[1:]  # the chief complaint needs a code, which a note cannot supply


def make(rng: random.Random, number: int, unusual: bool, clinic: Any, codes: Any) -> dict[str, Any]:
    """One visit. Unusual ones are not in English and lack three parts instead of one."""
    weights = [
        sum(DEFECT_MIX.get(f"missing_{e}_{where}", 0) for where in ("in_note", "not_documented"))
        for e in ASKED
    ]
    while True:
        language = (
            rng.choice(("ar", "mixed"))
            if unusual
            else rng.choices([x for x, _ in LANGUAGES], [w for _, w in LANGUAGES])[0]
        )
        scenario = rng.choice([s for s in SCENARIOS if s.specialty == clinic.specialty])
        patient = _eligible_patient(rng, clinic, scenario, clinic.listed, codes)
        when = datetime(2026, 12, rng.randint(1, 28), rng.randint(9, 19), tzinfo=UTC)
        visit = make_visit(rng, clinic, scenario, number, when, patient, codes, language)
        lacking = rng.sample(ASKED, 3) if unusual else rng.choices(ASKED, weights)
        element = lacking[0]
        absent = DEFECT_MIX.get(f"missing_{element}_not_documented", 0)
        if rng.random() < absent / (absent + DEFECT_MIX[f"missing_{element}_in_note"]):
            visit.truth[element] = None  # the doctor really forgot it
        visit.claim.supporting_info = [i for i in visit.claim.supporting_info if i.category not in lacking]
        note = narrative(visit, rng).note.text
        # A note can begin with a word that ClaimMend takes for a heading. Then it would not ask the model.
        if read_note(note, lacking).unsure == set(lacking):
            break
    return {
        "filename": visit.note.encounter_id,
        "doc_type": "visit_note",
        "claim": json.dumps(claim_bundle(visit.claim), ensure_ascii=False),
        "note": note,
        "key": f"Encounter {visit.note.encounter_id}",
        "truth": {e: visit.truth[e] for e in lacking if visit.truth[e]},
    }


def settings(out: Path) -> None:
    """ClaimMend's demo clinic, with limits that fit a test which sends a month of work in an hour and may
    run at night. Both are ordinary settings of the clinic's profile."""
    for source in (ROOT / "config").rglob("*.yaml"):
        target = out / "config" / source.relative_to(ROOT / "config")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    path = out / "config/clinics/muk-family.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["queries"] |= {"max_per_doctor_per_day": 10_000, "quiet_hours": [0, 0], "clinic_sessions": []}
    path.write_text(yaml.safe_dump(profile, allow_unicode=True), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--unusual-share", type=float, default=0.0)
    parser.add_argument("--unusual-from", type=int, default=0, help="keep the first notes ordinary")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    settings(args.out)  # first: the generator reads them too
    rng = random.Random(2026)
    clinic, codes = build_clinics()[0], load_codes()
    clinic.listed = [i for i, (_, cover) in enumerate(clinic.patients) if cover.payer_license != "DEMO-INS-X"]
    documents = [
        make(rng, 10_000 + n, n >= args.unusual_from and rng.random() < args.unusual_share, clinic, codes)
        for n in range(args.count)
    ]
    (args.out / "documents.json").write_text(
        json.dumps(documents, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    print(f"{len(documents)} notes, {sum(not d['truth'] for d in documents)} without what the claim lacks")


if __name__ == "__main__":
    main()
