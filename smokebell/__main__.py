"""python -m smokebell check | docs | freeze"""

from __future__ import annotations

import argparse
import sys

from smokebell import lock, page
from smokebell.catalogue import load, load_held_out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="smokebell")
    parser.add_argument("command", choices=["check", "docs", "freeze"])
    command = parser.parse_args(argv).command
    try:
        catalogue, held_out = load(), load_held_out()
    except ValueError as exc:
        print(f"the catalogue is not valid: {exc}", file=sys.stderr)
        return 1
    text = page.render(catalogue, held_out)
    if command == "docs":
        page.PAGE.write_text(text, encoding="utf-8")
        return 0
    if command == "freeze":
        lock.freeze()
        return 0
    problems = []
    if changed := lock.changed():
        problems.append(f"changed since it was frozen (`make freeze`): {', '.join(changed)}")
    if not page.PAGE.exists() or page.PAGE.read_text(encoding="utf-8") != text:
        problems.append("docs/catalogue.md is out of date (`make docs`)")
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        variations = sum(len(v) for v in held_out.variations.values())
        print(
            f"ok: {len(catalogue.faults)} faults, {len(catalogue.healthy_days)} healthy days, "
            f"{variations} held-out variations, {len(held_out.unseen)} unseen faults"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
