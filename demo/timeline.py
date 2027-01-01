"""Works out when each scene and sentence starts, so that picture, voice and captions share one clock.

python demo/timeline.py --voice demo/voice --out demo/out
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

LEAD, BETWEEN, TAIL = 0.7, 0.32, 0.9  # seconds before, between and after the sentences of a scene
LAST_TAIL = 4.0


def timeline(narration: dict) -> dict:
    now, scenes = 0.0, []
    for name, scene in narration["scenes"].items():
        start, sentences = now, []
        now += LEAD
        for row in scene["sentences"]:
            sentences.append({**row, "start": round(now, 3), "end": round(now + row["seconds"], 3)})
            now += row["seconds"] + BETWEEN
        now += TAIL - BETWEEN
        scenes.append({"id": name, "start": round(start, 3), "end": round(now, 3), "sentences": sentences})
    scenes[-1]["end"] = round(now + LAST_TAIL - TAIL, 3)
    return {"seconds": scenes[-1]["end"], "scenes": scenes}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    result = timeline(json.loads((args.voice / "narration.json").read_text(encoding="utf-8")))
    (args.out / "timeline.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(f"{result['seconds']:.1f} s")


if __name__ == "__main__":
    main()
