"""Download the Kokoro voice model at the revision pinned in versions.env.

    python demo/fetch_voice.py --revision <commit> --dir ~/.kokoro

The voice is the one demo/narration.yaml names.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import yaml
from huggingface_hub import hf_hub_download

REPO = "hexgrad/Kokoro-82M"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True, help="a commit of the model repository, never a branch")
    parser.add_argument("--script", type=Path, default=Path(__file__).with_name("narration.yaml"))
    parser.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args()
    if len(args.revision) != 40:
        raise SystemExit("pin the model to a full commit id")
    voice = yaml.safe_load(args.script.read_text(encoding="utf-8"))["voice"]
    for name in ("config.json", "kokoro-v1_0.pth", f"voices/{voice}.pt"):
        path = hf_hub_download(REPO, name, revision=args.revision, local_dir=args.dir)
        print(path)


if __name__ == "__main__":
    main()
