"""python -m smokebell check | docs | freeze | results | healthy"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from pathlib import Path

import yaml

from smokebell import lock, page, report
from smokebell.catalogue import Catalogue, load, load_held_out
from smokebell.replay import RECORDINGS
from smokebell.signals import SIGNALS, Metrics, highest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="smokebell")
    parser.add_argument("command", choices=["check", "docs", "freeze", "results", "healthy"])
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
    results = report.render(
        catalogue,
        report.read(report.RESULTS / "days"),
        report.read(report.RESULTS / "faults"),
        report.read(report.RESULTS / "unseen"),
        {f.id: f.name for f in held_out.unseen},
    )
    pages = {report.PAGE: results}
    if (report.RESULTS / "writer" / "outcome.json").exists():
        pages[report.WRITER_PAGE] = _written(catalogue, {f.id: f.name for f in held_out.unseen})
    second = report.RESULTS / "claimmend"
    pages[report.CLAIMMEND_PAGE] = report.render_claimmend(
        catalogue,
        report.read(second / "faults"),
        report.read(second / "unseen"),
        report.read(report.RESULTS / "faults") + report.read(report.RESULTS / "unseen"),
        report.read(second / "proof"),
        report.read(second / "days"),
        {f.id: f.name for f in held_out.unseen},
    )
    if command == "results":
        for path, content in pages.items():
            path.write_text(content, encoding="utf-8")
        return 0
    if command == "healthy":
        return _healthy_ranges()
    problems = []
    for path, content in pages.items():
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            problems.append(f"docs/{path.name} is out of date (`make results`)")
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


def _written(catalogue: Catalogue, unseen: dict[str, str]) -> str:
    folder = report.RESULTS / "writer"
    now, *earlier = (
        json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
        for name in (
            "outcome",
            *(f"{n}-version" for n in ("first", "second", "third", "fourth", "withdrawn")),
        )
    )
    return report.render_writer(
        catalogue,
        now,
        earlier,
        yaml.safe_load(report.RULES.read_text(encoding="utf-8"))["groups"][0]["rules"],
        report.read(report.RESULTS / "proof"),
        report.read(report.RESULTS / "proof-days"),
        unseen,
    )


def _healthy_ranges() -> int:
    """The highest value of every signal over all recorded healthy days, for signals/healthy.json."""
    return max(_healthy_range(RECORDINGS, ""), _healthy_range(RECORDINGS / "claimmend", "-claimmend"))


def _healthy_range(folder: Path, suffix: str) -> int:
    top = {s.name: 0.0 for s in SIGNALS}
    days = sorted(folder.glob("H*.json.gz"))
    for path in days:
        metrics = Metrics(json.loads(gzip.decompress(path.read_bytes()))["series"])
        for name, value in highest(metrics, metrics.times[0], metrics.times[-1]).items():
            top[name] = round(max(top[name], value), 3)
    text = json.dumps({"days": [p.name.split(".")[0] for p in days], "highest": top}, indent=2)
    (report.RESULTS.parent / "signals" / f"healthy{suffix}.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if len(days) == 6 else 1


if __name__ == "__main__":
    raise SystemExit(main())
