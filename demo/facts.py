"""Collects what the demo video shows from the recorded runs, and refuses a script that says something else.

python -m demo.facts --out demo/out
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
from pathlib import Path
from typing import Any

import yaml

from smokebell.signals import CALLS, DECISIONS, SECONDS, Metrics, _ratio, _share

ROOT = Path(__file__).resolve().parent.parent
FAULT_MINUTE = 10.0
IN_THE_VIDEO = ("F01", "F05", "F08", "F10", "F13", "F15", "F16", "F20")  # run before it was made
ALERTS = "results/writer/fourth-version-alerts.yaml"  # the alerts of that time


def _json(path: str) -> Any:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def run(recording: str, result: dict[str, Any]) -> dict[str, Any]:
    """One recorded run, minute by minute."""
    data = json.loads(gzip.decompress((ROOT / recording).read_bytes()))
    metrics = Metrics(data["series"])
    first, rows = metrics.times[0], []
    for at in metrics.times:
        rows.append(
            {
                "minute": round((at - first) / 60, 2),
                "corrected": metrics.value(at, DECISIONS, decision="person_corrected"),
                "share": round(_share(metrics, at, DECISIONS, decision="person_corrected"), 3),
                "failed": round(
                    _ratio(metrics.growth(at, CALLS, outcome="error"), metrics.growth(at, CALLS)), 3
                ),
                "seconds": round(
                    _ratio(metrics.growth(at, f"{SECONDS}_sum"), metrics.growth(at, f"{SECONDS}_count")), 1
                ),
                "up": metrics.value(at, "smokebell_app_up"),
            }
        )
    harm = FAULT_MINUTE + result["harm"]["minutes_after_start"]
    late = result["minutes_after_harm"]
    return {
        "rows": rows,
        "end": rows[-1]["minute"],
        "fault": FAULT_MINUTE,
        "harm": harm,
        "alert": None if late is None else round(harm + late, 2),
        "wrong": result["wrong_documents"],
        "received": [r["name"] for r in result["received"]],
    }


def collect() -> dict[str, Any]:
    before, after = _json("results/faults/F10.json"), _json("demo/recorded/proof/F10-0.json")
    proofs = [_json(f"demo/recorded/proof/{f}-{v}.json") for f in ("F10", "F13", "F16") for v in range(3)]
    days = [_json(f"demo/recorded/proof-days/H{n}.json") for n in range(1, 7)]
    first = [_json(f"results/faults/{f}.json") for f in IN_THE_VIDEO]
    rules = yaml.safe_load((ROOT / ALERTS).read_text(encoding="utf-8"))["groups"][0]["rules"]
    return {
        "before": run("recordings/F10.json.gz", before),
        "after": run("demo/recorded/F10-proof.json.gz", after),
        "message": after["received"][0]["summary"],
        "alert": after["alert"],
        "limit": float(next(r["expr"] for r in rules if r["alert"] == after["alert"]).rsplit(">", 1)[1]),
        "proofs": [
            {"fault": p["fault"], "verdict": p["verdict"], "minutes": round(p["minutes_after_harm"])}
            for p in proofs
        ],
        "quiet": sum(d["quiet"] for d in days),
        "missed": sum(f["verdict"] == "SILENT" for f in first),
    }


def check(facts: dict[str, Any], script: str) -> None:
    """Every claim in the script that a recorded run can prove or disprove."""
    before, after = facts["before"], facts["after"]
    broken = [r for r in before["rows"] if r["minute"] >= before["fault"]]
    claims = {
        "144 documents have been read wrong": before["wrong"] == 144,
        "nobody was told": not before["received"],
        "No model call fails": all(r["failed"] == 0 for r in broken),
        "The app is up": all(r["up"] == 1 for r in before["rows"]),
        "about five seconds": all(4.5 <= r["seconds"] <= 5.5 for r in broken),
        "Ten minutes after the first wrong answers": round(after["alert"] - after["harm"]) == 10,
        "three failures went unnoticed": facts["missed"] == 3,
        "six versions the model had never seen": len(facts["proofs"]) - 3 == 6,
        "All nine were noticed in time": [p["verdict"] for p in facts["proofs"]] == ["DETECTED"] * 9,
        "six healthy days stayed quiet": facts["quiet"] == 6,
    }
    words = re.sub(r"\s+", " ", script)
    wrong = [c for c, true in claims.items() if not true or c not in words]
    if wrong:
        raise SystemExit(f"the script and the recorded runs disagree: {wrong}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    facts = collect()
    script = yaml.safe_load((ROOT / "demo/narration.yaml").read_text(encoding="utf-8"))
    check(facts, " ".join(s["text"] for s in script["scenes"]))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "facts.json").write_text(json.dumps(facts), encoding="utf-8")
    print("every number in the script matches the recorded runs")


if __name__ == "__main__":
    main()
