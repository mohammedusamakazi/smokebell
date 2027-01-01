"""Speaks demo/narration.yaml with Kokoro, an open voice model (Apache-2.0) that runs on a CPU.

    python demo/narrate.py --model-dir <Kokoro-82M files> --out demo/voice

Writes one WAV per sentence and demo/voice/narration.json: the caption text and length of
every sentence, which sets the pace of the picture.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import numpy as np
import soundfile as sf
import yaml

SAMPLE_RATE = 24_000
SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'])")


def sentences(text: str) -> list[str]:
    return [s.strip() for s in SENTENCE.split(" ".join(text.split())) if s.strip()]


def spoken(text: str, say: dict[str, str]) -> str:
    for written, sound in sorted(say.items(), key=lambda kv: -len(kv[0])):
        text = re.sub(rf"(?<![\w-]){re.escape(written)}(?![\w-])", sound, text)
    return text


def trimmed(audio: np.ndarray) -> np.ndarray:
    """Without the silence around a sentence; demo/timeline.py sets the pauses."""
    loud = np.flatnonzero(np.abs(audio) > 0.01 * np.abs(audio).max())
    edge = SAMPLE_RATE // 16
    return audio[max(0, loud[0] - edge) : loud[-1] + 2 * edge] if len(loud) else audio


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--script", type=Path, default=Path(__file__).with_name("narration.yaml"))
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path(__file__).with_name("voice"))
    args = parser.parse_args()

    from kokoro import KModel, KPipeline  # heavy imports after argument parsing

    script = yaml.safe_load(args.script.read_text(encoding="utf-8"))
    model = KModel(
        repo_id="hexgrad/Kokoro-82M",
        config=str(args.model_dir / "config.json"),
        model=str(args.model_dir / "kokoro-v1_0.pth"),
    ).eval()
    pipeline = KPipeline(lang_code="a", repo_id="hexgrad/Kokoro-82M", model=model)
    voice = str(args.model_dir / "voices" / f"{script['voice']}.pt")
    audio_dir = args.out / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    scenes: dict[str, dict] = {}
    total = 0.0
    for scene in script["scenes"]:
        rows = []
        for number, text in enumerate(sentences(scene["text"]), start=1):
            chunks = [
                np.asarray(result.audio, dtype=np.float32)
                for result in pipeline(
                    spoken(text, script.get("say", {})), voice=voice, speed=script["speed"]
                )
                if result.audio is not None
            ]
            audio = np.concatenate(chunks) if chunks else np.zeros(SAMPLE_RATE // 2, dtype=np.float32)
            audio = trimmed(audio)
            path = audio_dir / f"{scene['id']}-{number:02d}.wav"
            sf.write(path, audio, SAMPLE_RATE)
            seconds = round(len(audio) / SAMPLE_RATE, 3)
            total += seconds
            rows.append({"text": text, "file": str(path.relative_to(args.out)), "seconds": seconds})
        scenes[scene["id"]] = {"sentences": rows}
        print(f"{scene['id']}: {len(rows)} sentence(s), {sum(r['seconds'] for r in rows):.1f} s")

    (args.out / "narration.json").write_text(
        json.dumps({"sample_rate": SAMPLE_RATE, "voice": script["voice"], "scenes": scenes}, indent=1),
        encoding="utf-8",
    )
    print(f"narration: {total / 60:.1f} minutes")


if __name__ == "__main__":
    main()
