"""The demo video may only say what the recorded runs show."""

from __future__ import annotations

import pytest
import yaml

from demo import facts


def test_the_script_matches_the_recorded_runs() -> None:
    script = yaml.safe_load((facts.ROOT / "demo/narration.yaml").read_text(encoding="utf-8"))
    said = " ".join(s["text"] for s in script["scenes"])
    found = facts.collect()
    facts.check(found, said)
    with pytest.raises(SystemExit, match="144"):
        facts.check({**found, "before": {**found["before"], "wrong": 145}}, said)
    with pytest.raises(SystemExit, match="All nine"):
        facts.check(found, said.replace("All nine", "All ten"))
