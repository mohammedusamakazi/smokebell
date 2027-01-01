"""Puts picture, voice, a quiet background chord and captions together. Needs ffmpeg.

python demo/assemble.py --voice demo/voice --out demo/out
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf

RATE = 48_000
CHORD_SECONDS = 12.0
# Made here from plain sine waves, so there is no music licence to look after. Notes in Hz.
CHORDS = [(73.42, 146.83, 220.0, 293.66), (58.27, 116.54, 233.08, 293.66),
          (87.31, 130.81, 220.0, 261.63), (65.41, 130.81, 196.0, 293.66)]  # fmt: skip


def background(seconds: float) -> np.ndarray:
    total = np.zeros((int(seconds * RATE), 2))
    long = int((CHORD_SECONDS + 4) * RATE)  # each chord fades over into the next
    clock = np.arange(long) / RATE
    fade = np.clip(np.minimum(clock / 4, (clock[-1] - clock) / 4), 0, 1)
    swell = np.sin(fade * np.pi / 2) ** 2
    for number, start in enumerate(np.arange(0, seconds, CHORD_SECONDS)):
        sound = np.zeros((long, 2))
        for i, note in enumerate(CHORDS[number % len(CHORDS)]):
            for side, detune in enumerate((0.9985, 1.0015)):
                wave = np.sin(2 * np.pi * note * detune * clock + i) + 0.18 * np.sin(4 * np.pi * note * clock)
                sound[:, side] += wave * (1 + 0.25 * np.sin(2 * np.pi * clock / (7 + i))) / (i + 1.5)
        at = int(start * RATE)
        part = (sound * swell[:, None])[: len(total) - at]
        total[at : at + len(part)] += part
    edge = np.clip(np.minimum(np.arange(len(total)), np.arange(len(total))[::-1]) / (2.5 * RATE), 0, 1)
    return total / np.abs(total).max() * edge[:, None]


def voice(timeline: dict, folder: Path) -> np.ndarray:
    track = np.zeros(int(timeline["seconds"] * RATE) + RATE)
    for scene in timeline["scenes"]:
        for sentence in scene["sentences"]:
            sound, rate = sf.read(folder / sentence["file"])
            steps = np.arange(int(len(sound) * RATE / rate)) * rate / RATE
            sound = np.interp(steps, np.arange(len(sound)), sound)
            at = int(sentence["start"] * RATE)
            track[at : at + len(sound)] += sound
    return track[: int(timeline["seconds"] * RATE)]


def stamp(seconds: float) -> str:
    minutes, rest = divmod(seconds, 60)
    return f"00:{int(minutes):02d}:{rest:06.3f}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sound-only", action="store_true")
    args = parser.parse_args()
    out = args.out
    timeline = json.loads((out / "timeline.json").read_text(encoding="utf-8"))
    spoken = [s for scene in timeline["scenes"] for s in scene["sentences"]]

    speech = voice(timeline, args.voice)
    speech = speech / np.abs(speech).max() * 0.85
    chord = background(timeline["seconds"])[: len(speech)] * 0.035
    sf.write(out / "sound.wav", speech[:, None] + chord, RATE)

    cues = [f"{stamp(s['start'])} --> {stamp(s['end'] + 0.2)}\n{s['text']}\n" for s in spoken]
    (out / "captions.vtt").write_text("WEBVTT\n\n" + "\n".join(cues), encoding="utf-8")
    paragraphs = [" ".join(s["text"] for s in scene["sentences"]) for scene in timeline["scenes"]]
    (out / "transcript.md").write_text(
        "# Transcript of the demo video\n\n" + "\n\n".join(paragraphs) + "\n", encoding="utf-8"
    )
    if args.sound_only:
        return

    def ffmpeg(*options: str) -> None:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *options], check=True)

    film, small = str(out / "smokebell-demo.mp4"), str(out / "smokebell-demo-readme.mp4")
    parts = ["-f", "concat", "-safe", "0", "-i", str(out / "parts.txt")]
    ffmpeg(*parts, "-i", str(out / "sound.wav"), "-i", str(out / "captions.vtt"),
           "-map", "0:v", "-map", "1:a", "-map", "2:s", "-c:v", "copy",
           "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", str(RATE), "-c:a", "aac", "-b:a", "192k",
           "-c:s", "mov_text", "-metadata:s:s:0", "language=eng", "-disposition:s:0", "0",
           "-movflags", "+faststart", film)  # fmt: skip
    # GitHub plays videos in a README only up to 10 MB.
    rate = int(9.3 * 8_000_000 / timeline["seconds"] / 1000) - 128
    ffmpeg("-i", film, "-map", "0:v", "-map", "0:a", "-c:v", "libx264", "-preset", "slow",
           "-b:v", f"{min(rate, 3000)}k", "-maxrate", f"{min(rate, 3000) * 2}k", "-bufsize", "6M",
           "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", small)  # fmt: skip


if __name__ == "__main__":
    main()
