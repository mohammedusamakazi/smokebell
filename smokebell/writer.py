"""The AI drafts an alert for a failure nobody was told about, and recorded runs decide if it is any good.

    python -m smokebell.writer ask F10   ask the model about one failure, or `alone` (CI, label `run-writer`)
    python -m smokebell.writer join      put the answers together, judge them and write the alerts
    python -m smokebell.writer replay    judge the kept answers again; fails if anything comes out differently

The model is an open one, running in Ollama on the same machine: no key, no cost per call, and nothing leaves
the machine. It gets metric names and numbers, never the name or settings of the failure, and never the exam.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol

import httpx
import yaml
from pydantic import ValidationError

from smokebell.catalogue import Catalogue, Fault, load
from smokebell.draft import METRICS, READINGS, Draft, Kind, MetricInfo, Reading, plain, problems, rules_file
from smokebell.replay import Replay, replay

ROOT = Path(__file__).resolve().parent.parent
ANSWERS = ROOT / "results" / "writer" / "answers.json"
OUTCOME = ROOT / "results" / "writer" / "outcome.json"
PARTS = ROOT / "out" / "writer"  # one file of answers for each part of the work
WRITTEN = ROOT / "rules" / "written.yaml"
STARTER = ROOT / "rules" / "starter.yaml"
MODEL = "qwen3:8b"
APP = "docchase"
# The failures that no starter alert noticed. F09, F11 and F14 were missed too, but the alert that the model
# had already written for F10 notices them, so it is not asked again (docs/written-alert.md).
GAPS = ["F07", "F10", "F13", "F16", "F18"]
ALONE = "alone"  # the comparison: the model writes alerts with no feedback
TRIES = 3
ROUNDS = 5  # a small model varies, so each approach is tried this often
HELD = 300  # seconds; shorter jumps are left out of what the model is told
ROOM = 0.25  # a limit keeps this part of the way from normal to the problem free, on both sides
BLIND_ALERTS = 5  # how many alerts the model may write when it gets no feedback

SYSTEM = (
    "You write alerts for the team that runs an AI service. The app reads documents with an AI model, using "
    "background jobs. A good alert fires soon after people are harmed and stays quiet on every healthy day, "
    "busy ones included. Answer only with the requested JSON."
)
FIELDS = """An alert fires when a reading of one metric stays above a number for some minutes.
- reading "now": the current value (gauges only)
- reading "increase": growth over the window (all but histograms)
- reading "share": growth of one label value as a part of all growth, from 0 to 1 (counters and totals)
- reading "largest_share": the same for whichever label value grew most; label_value must be ""
- reading "average": mean over the window (histograms only)
- label_value: only series with this value, or "" for all
- window_minutes: 5 to 30; for_minutes: 0 to 15
- name: letters only, like QueueTooLong
- summary: what is wrong, for a person who was just woken up; first_check: the first thing to look at.
  Each is one full sentence of at most 140 characters, without digits"""


class Model(Protocol):
    def ask(self, prompt: str, schema: dict[str, Any], seed: int) -> str: ...


def _key(prompt: str, schema: dict[str, Any], seed: int) -> str:
    text = json.dumps([MODEL, SYSTEM, prompt, schema, seed], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


class Ollama:
    def __init__(self, url: str) -> None:
        self._client = httpx.Client(base_url=url, timeout=900)
        self.answers: dict[str, str] = {}

    def ask(self, prompt: str, schema: dict[str, Any], seed: int) -> str:
        body = {
            "model": MODEL,
            "stream": False,
            "think": False,
            "format": schema,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
            "options": {"temperature": 0.7, "seed": seed, "num_ctx": 8192, "num_predict": 1500},
        }
        reply = self._client.post("/api/chat", json=body).raise_for_status().json()
        answer = str(reply["message"]["content"])
        print(f"--- seed {seed}, {reply.get('eval_count')} tokens\n{answer}", flush=True)
        self.answers[_key(prompt, schema, seed)] = answer
        return answer


class Recorded:
    def __init__(self, answers: dict[str, str]) -> None:
        self._answers = answers

    def ask(self, prompt: str, schema: dict[str, Any], seed: int) -> str:
        key = _key(prompt, schema, seed)
        if key not in self._answers:
            raise SystemExit("the prompt has changed since the answers were recorded: record them again")
        return self._answers[key]


# ---------------------------------------------------------------- what the model is told


def _metric_list() -> str:
    lines = []
    for name, info in METRICS.items():
        values = ", ".join(v for found in info.labels.values() for v in found)
        lines.append(f"- {name} ({info.kind}): {info.help}" + (f" [label_value: {values}]" if values else ""))
    return "\n".join(lines)


def _existing() -> list[dict[str, Any]]:
    groups = yaml.safe_load(STARTER.read_text(encoding="utf-8"))["groups"]
    return [r for g in groups for r in g["rules"] if r["alert"] != "Heartbeat"]


def _common(catalogue: Catalogue) -> str:
    existing = "\n".join(f"- {r['alert']}: {r['annotations']['summary']}" for r in _existing())
    symptoms = "\n".join(f"- {name}: {meaning}" for name, meaning in catalogue.symptoms.items())
    return (
        f"Metrics:\n{_metric_list()}\n\nAlerts that already exist:\n{existing}\n\n"
        f"Symptoms, of which every alert names exactly one:\n{symptoms}\n\n{FIELDS}\n"
    )


def _probe(metric: str, reading: Reading, label: str) -> Draft:
    """An alert that is only used to read a value."""
    return Draft(
        name="Probe",
        metric=metric,
        label_value=label,
        reading=reading,
        window_minutes=10,
        above=0,
        for_minutes=0,
        symptom="none",
        summary="only used to read",
        first_check="only used to read",
    )


def _readings(info: MetricInfo) -> Iterator[tuple[Reading, str]]:
    values = [v for found in info.labels.values() for v in found]
    plain = Reading.AVERAGE if info.kind is Kind.HISTOGRAM else Reading.INCREASE
    plain = Reading.NOW if info.kind is Kind.GAUGE else plain
    yield from ((plain, value) for value in values or [""])
    if values and Reading.SHARE in READINGS[info.kind]:
        yield from ((Reading.SHARE, value) for value in values)
        yield Reading.LARGEST_SHARE, ""


def observations(runs: Replay, fault: Fault) -> str:
    """For every metric: the highest value it kept on healthy days, and while people were being harmed. What
    rose most comes first, because a small model overlooks a clear sign at the end of a long list."""
    lines: list[tuple[float, str]] = []
    for metric, info in METRICS.items():
        for reading, label in _readings(info):
            probe = _probe(metric, reading, label)
            healthy = max(runs.highest(probe, day, held=HELD) for day in runs.healthy_days)
            during = runs.highest(probe, fault.id, during_fault=True, held=HELD)
            if healthy == during == 0:
                continue
            rise = (during - healthy) / max(during, healthy)
            lines.append(
                (rise, f"- {metric} {label} ({reading}): healthy {plain(healthy)}, problem {plain(during)}")
            )
    return "\n".join(line for _, line in sorted(lines, key=lambda found: -found[0]))


def gap_prompt(catalogue: Catalogue, runs: Replay, fault: Fault, feedback: list[str]) -> str:
    harm = fault.harms[APP].harm  # type: ignore[index]
    text = (
        f"{_common(catalogue)}\nA problem happened and no alert told anybody.\nWhat people noticed: {harm}\n"
        f"An alert must arrive within {fault.budget_minutes} minutes of the first harm.\n\n"
        "Highest value that each reading kept for 5 minutes, over 10-minute windows, on healthy days "
        f"and during the problem, with the largest rise first:\n{observations(runs, fault)}\n\n"
        "Write one alert that would have caught it."
    )
    if feedback:
        attempts = "\n".join(feedback)
        text += f"\n\nYour earlier attempts failed:\n{attempts}\nWrite one with other numbers."
    return text


def blind_prompt(catalogue: Catalogue) -> str:
    return (
        f"{_common(catalogue)}\nWrite the {BLIND_ALERTS} alerts that are most needed in addition to the "
        "existing ones, for problems the existing alerts would miss."
    )


def schema_for(catalogue: Catalogue) -> dict[str, Any]:
    text = {"type": "string"}
    readings = sorted({str(r) for allowed in READINGS.values() for r in allowed})
    labels = {v for info in METRICS.values() for values in info.labels.values() for v in values}
    fields: dict[str, Any] = {
        "metric": {"type": "string", "enum": list(METRICS)},
        "label_value": {"type": "string", "enum": ["", *sorted(labels)]},
        "reading": {"type": "string", "enum": readings},
        "window_minutes": {"type": "integer"},
        "above": {"type": "number"},
        "for_minutes": {"type": "integer"},
        "symptom": {"type": "string", "enum": list(catalogue.symptoms)},
        "name": text,
        "summary": text,
        "first_check": text,
    }
    return {"type": "object", "properties": fields, "required": list(fields)}


# ---------------------------------------------------------------- judging


def read_draft(raw: Any, catalogue: Catalogue, taken: set[str]) -> tuple[Draft | None, str]:
    try:
        draft = Draft.model_validate(raw)
    except ValidationError as exc:
        return None, "; ".join(f"{'.'.join(map(str, e['loc']))} {e['msg']}".strip() for e in exc.errors())
    if found := problems(draft, catalogue.symptoms, taken):
        return None, "; ".join(found)
    return draft, ""


def judge(runs: Replay, draft: Draft, fault: Fault) -> tuple[bool, str]:
    noisy = runs.false_alarms(draft)
    if noisy:
        top = max(runs.highest(draft, day) for day in runs.healthy_days)
        return False, (
            f"it fired on {len(noisy)} of {len(runs.healthy_days)} healthy days, "
            f"where the reading goes up to {plain(top)}"
        )
    passed, reason = runs.verdict(draft, fault)
    if not passed:
        return False, f"{reason}: {runs.timing(draft, fault)}"
    if METRICS[draft.metric].alike and draft.label_value:
        return False, (
            f"it watches only {draft.label_value!r}, but the same problem could show up in any other value"
        )
    if wrong := _too_close(runs, draft, fault):
        return False, wrong
    if others := runs.misleading(draft, load().faults):
        top = max(runs.highest(draft, other, during_fault=True) for other in others)
        return False, (
            f"it also fired during a different problem, which is not {draft.symptom!r}, "
            f"where the reading goes up to {plain(top)}"
        )
    return True, reason


def _too_close(runs: Replay, draft: Draft, fault: Fault) -> str:
    """Six quiet days do not show every healthy value, and the next failure may be milder than this one.
    So a limit just above normal, or just below what was recorded, is refused even if the replay passes."""
    normal = max(runs.highest(draft, day, held=HELD) for day in runs.healthy_days)
    problem = runs.highest(draft, fault.id, during_fault=True, held=HELD)
    room = (problem - normal) * ROOM
    between = f"healthy days reach {plain(normal)} and the problem {plain(problem)}"
    if draft.above < normal + room:
        return f"{draft.above:g} is too close to normal: {between}"
    if draft.above > problem - room:
        return f"{draft.above:g} is too high to notice a milder case: {between}"
    return ""


def with_loop(model: Model, catalogue: Catalogue, runs: Replay, fault: Fault, seed: int) -> dict[str, Any]:
    taken = {r["alert"] for r in _existing()}
    feedback: list[str] = []
    attempts: list[dict[str, Any]] = []
    for number in range(TRIES):
        answer = model.ask(
            gap_prompt(catalogue, runs, fault, feedback), schema_for(catalogue), seed * 10 + number
        )
        raw = _json(answer)
        draft, wrong = read_draft(raw, catalogue, taken)
        passed, reason = judge(runs, draft, fault) if draft else (False, wrong)
        attempts.append({"draft": raw, "passed": passed, "reason": reason})
        if passed:
            break
        feedback.append(f"- {json.dumps(raw)[:600]}\n  Result: {reason}")
    return {"seed": seed, "passed": attempts[-1]["passed"], "attempts": attempts}


def without_feedback(model: Model, catalogue: Catalogue, runs: Replay, seed: int) -> dict[str, Any]:
    schema = {
        "type": "object",
        "properties": {"alerts": {"type": "array", "items": schema_for(catalogue), "maxItems": BLIND_ALERTS}},
        "required": ["alerts"],
    }
    raw = _json(model.ask(blind_prompt(catalogue), schema, seed))
    taken = {r["alert"] for r in _existing()}
    alerts = []
    for item in (raw.get("alerts") or [])[:BLIND_ALERTS] if isinstance(raw, dict) else []:
        draft, wrong = read_draft(item, catalogue, taken)
        noisy = runs.false_alarms(draft) if draft else []
        caught = [g for g in GAPS if draft and judge(runs, draft, catalogue.by_id[g])[0]]
        alerts.append({"draft": item, "invalid": wrong, "false_alarms": noisy, "caught": caught})
    usable = [a for a in alerts if not a["invalid"]]
    return {
        "seed": seed,
        "alerts": alerts,
        "caught": sorted({g for a in usable if not a["false_alarms"] for g in a["caught"]}),
        "noisy_alerts": sum(bool(a["false_alarms"]) for a in usable),
        "invalid_alerts": len(alerts) - len(usable),
    }


def _json(answer: str) -> Any:
    try:
        return json.loads(answer)
    except json.JSONDecodeError:
        return {}


def _add(chosen: list[Draft], draft: Draft, runs: Replay, fault: Fault) -> None:
    """One alert may close two gaps, and then a second one would only make more noise."""
    if any(judge(runs, earlier, fault)[0] for earlier in chosen):
        return
    while draft.name in {d.name for d in chosen}:
        draft = draft.model_copy(update={"name": f"{draft.name}B"})
    chosen.append(draft)


def ask_about(model: Model, catalogue: Catalogue, runs: Replay, fault: Fault) -> list[dict[str, Any]]:
    return [with_loop(model, catalogue, runs, fault, seed) for seed in range(1, ROUNDS + 1)]


def ask_alone(model: Model, catalogue: Catalogue, runs: Replay) -> list[dict[str, Any]]:
    return [without_feedback(model, catalogue, runs, 100 + n) for n in range(1, ROUNDS + 1)]


def ask(part: str) -> None:
    """One part of the work, so that CI can do the parts side by side."""
    catalogue = load()
    model = Ollama(os.environ.get("OLLAMA_URL", "http://localhost:11434"))
    with replay() as runs:
        if part == ALONE:
            ask_alone(model, catalogue, runs)
        else:
            ask_about(model, catalogue, runs, catalogue.by_id[part])
    PARTS.mkdir(parents=True, exist_ok=True)
    (PARTS / f"{part}.json").write_text(json.dumps(model.answers, indent=1) + "\n", encoding="utf-8")


def join() -> tuple[dict[str, Any], str]:
    answers: dict[str, str] = {}
    for part in (*GAPS, ALONE):
        answers |= json.loads((PARTS / f"{part}.json").read_text(encoding="utf-8"))
    outcome, rules = run(Recorded(answers))
    for path, content in ((ANSWERS, answers), (OUTCOME, outcome)):
        path.write_text(json.dumps(content, indent=1) + "\n", encoding="utf-8")
    WRITTEN.write_text(rules, encoding="utf-8")
    return outcome, rules


def run(model: Model) -> tuple[dict[str, Any], str]:
    catalogue = load()
    chosen: list[Draft] = []
    loops: dict[str, list[dict[str, Any]]] = {}
    with replay() as runs:
        for gap in GAPS:
            fault = catalogue.by_id[gap]
            loops[gap] = ask_about(model, catalogue, runs, fault)
            # Decided beforehand: the first round that passes is used, not the best-looking one.
            winner = next((r for r in loops[gap] if r["passed"]), None)
            if winner:
                _add(chosen, Draft.model_validate(winner["attempts"][-1]["draft"]), runs, fault)
        once = ask_alone(model, catalogue, runs)
    outcome = {"model": MODEL, "with_loop": loops, "one_attempt": once}
    note = "Written by an AI model and passed by recorded runs. Generated: do not edit by hand."
    return outcome, rules_file(chosen, note)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="smokebell.writer")
    parser.add_argument("command", choices=["ask", "join", "replay"])
    parser.add_argument("part", nargs="?", choices=[*GAPS, ALONE])
    given = parser.parse_args(argv)
    if (given.command == "ask") != bool(given.part):
        parser.error("`ask` needs a part, and nothing else takes one")
    if given.command == "ask":
        ask(given.part)
        return 0
    if given.command == "join":
        outcome, rules = join()
    else:
        outcome, rules = run(Recorded(json.loads(ANSWERS.read_text(encoding="utf-8"))))
        if json.loads(OUTCOME.read_text(encoding="utf-8")) != outcome:
            print("results/writer/outcome.json no longer matches the recorded answers", file=sys.stderr)
            return 1
        if WRITTEN.read_text(encoding="utf-8") != rules:
            print("rules/written.yaml is not what the model wrote", file=sys.stderr)
            return 1
    for gap, rounds in outcome["with_loop"].items():
        print(f"{gap}, with the loop: {sum(r['passed'] for r in rounds)} of {ROUNDS} rounds passed")
    print(
        f"one attempt: {sum(bool(o['caught']) for o in outcome['one_attempt'])} of {ROUNDS} rounds caught it"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
