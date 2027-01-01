# SmokeBell

[![ci](https://github.com/mohammedusamakazi/smokebell/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mohammedusamakazi/smokebell/actions/workflows/ci.yml) [![security](https://github.com/mohammedusamakazi/smokebell/actions/workflows/security.yml/badge.svg?branch=main)](https://github.com/mohammedusamakazi/smokebell/actions/workflows/security.yml)

**You test a smoke alarm by pressing the button, not by waiting for a fire.** SmokeBell does that for the alerts
around an AI service. It causes a known failure in a test copy, checks whether the right alert arrives, drafts the
missing alert, then causes the failure again to prove the alert works.

> **Status: early development.** SmokeBell has broken a real app in eight ways, found three failures that nobody was
> told about, and proved new alerts for all three. Twelve more failures and a second app are still to come: see the
> [roadmap](#roadmap).

## The demo

https://github.com/user-attachments/assets/5adf0e76-2c25-481b-9dd0-2236644e871a

Two minutes, drawn from two recorded runs. The voice is computer-made.
[Full quality](https://github.com/mohammedusamakazi/smokebell/releases/download/v0.1.0/smokebell-demo.mp4) · [captions](https://github.com/mohammedusamakazi/smokebell/releases/download/v0.1.0/captions.vtt) · [transcript](https://github.com/mohammedusamakazi/smokebell/releases/download/v0.1.0/transcript.md) · [how it was made, and what is real](demo/README.md)

## Results

DocChase v1.1.0 with a fair set of starter alerts, before SmokeBell wrote anything:

| | |
|---|---|
| Failures noticed in time | **5 of 8** |
| Healthy days without a false alarm | **6 of 6** |

The three it missed:

| Failure | What users would have seen | Why nobody was told |
|---|---|---|
| Worker dies halfway through a job | A document stuck for good | The metric rose past 22 minutes, but **no alert watched it** |
| Digits changed in every answer | Every document needs correcting | **Nothing measured it** at first |
| Every document gets the same category | Documents of the wrong type, with values missing | **Nothing measured it** at first |

**Then it closed all three gaps.** We added two counts that show wrong answers, and a free, open model wrote two alerts:
one for answers that people keep correcting, one for stuck jobs. SmokeBell then caused each failure again, live:

| | |
|---|---|
| The same three failures again | **3 of 3** noticed, after 10 to 12 minutes |
| Six versions the model never saw | **6 of 6** noticed, after 10 to 13 minutes |
| Six healthy days with the new alerts | **No false alarm** |

The limits are 30 minutes for wrong answers and 15 for stuck work. The path was not straight: the model's early alerts
were poor, our judge let two of them pass, and a number format in our own prompt misled the model.
[What we changed, and why](docs/written-alert.md#what-we-changed-on-the-way).

These are small numbers on one app with test traffic, and the alert on wrong answers works only where people check
documents and correct them.

[Every result, with its CI run and its limits](docs/results.md) · [How the alerts were written](docs/written-alert.md)

## The problem

An AI service can fail while everything looks healthy. The model answers quickly, in valid JSON, with the wrong
content. Uptime, errors and speed all stay green, and a customer notices first.

| | |
|---|---|
| **The pain** | In [a Microsoft study](https://arxiv.org/html/2504.08865v2), people rather than monitors reported 38.3% of generative AI incidents, against 13.7% for its other cloud services |
| **Who carries it** | The on-call engineer who hears it from a customer, and the lead who has to explain why no alert fired |
| **What teams do today** | Write alerts, and find out during an incident whether they work |

## How it works

```mermaid
flowchart LR
  classDef ext fill:#F6F5F1,stroke:#121A2B,color:#121A2B
  classDef core fill:#121A2B,stroke:#121A2B,color:#F6F5F1
  classDef key fill:#0E7C6B,stroke:#0E7C6B,color:#F6F5F1
  B["Break it<br/>in a test copy"]:::key --> H["Confirm real harm<br/>code, not a model"]:::core
  H --> D["Did the right<br/>alert arrive?"]:::core
  D -- "no" --> W["Draft an alert<br/>AI, no write access"]:::ext
  W --> A["Break it again,<br/>in ways it has not seen"]:::key
  A --> Q["Stay quiet on<br/>healthy days"]:::core
  Q --> P["A person reviews<br/>the pull request"]:::ext
```

1. **Failures first.** The [20 failures and 6 healthy days](docs/catalogue.md) were written and frozen before any alert.
2. **Code decides.** An AI may draft an alert. Repeated tests decide whether it works.
3. **A hidden exam.** The AI never sees 40 variations and four further failures.
4. **Quiet matters too.** An alert that fires on a busy, healthy day is rejected.

It is tested on real applications, used exactly as released: first
[DocChase](https://github.com/mohammedusamakazi/docchase) v1.1.0, later
[ClaimMend](https://github.com/mohammedusamakazi/claimmend) v0.1.0.

## Check the test plan

Needs Python 3.12 or later. It connects to nothing and breaks nothing.

```bash
python3 -m venv .venv && . .venv/bin/activate
make install
make check
```

```text
ok: 20 faults, 6 healthy days, 40 held-out variations, 4 unseen faults
```

## What to look at

| If you have | Read |
|---|---|
| 2 minutes | [The results](docs/results.md), [the written alerts](docs/written-alert.md) and [the failure catalogue](docs/catalogue.md) |
| 10 minutes | [How we measure](docs/how-we-measure.md) and [the threat model](docs/threat-model.md) |
| Longer | [The test environment](docs/test-environment.md), [what the two test apps really do](docs/test-apps.md) and [design decisions](docs/adr/README.md) |

## Roadmap

| Phase | Contents | Status |
|---|---|---|
| 0 | Failures, healthy days, time limits, hidden exam, threat model | Done |
| 1 | [Metrics, starter alerts and an alert inbox](docs/test-environment.md) around DocChase | Done: six healthy days, no false alarm |
| 2 | Cause failures and publish the [first score](docs/results.md) | Done: 8 of 20 failures |
| 3 | [Draft an alert and prove it](docs/written-alert.md) | Done for all three missed failures |
| 4 | [Signs of wrong answers](docs/adr/0006-corrections-show-wrong-answers.md), then the other 12 failures and the second app | Signs of wrong answers done, the rest planned |
| 5 | [Demo video](demo/README.md) and first release, then packaging for other apps | Video and v0.1.0 done, packaging planned |

We had agreed to stop after phase 2 if the starter alerts caught almost everything. They missed three of eight, so the
work goes on.

MIT licensed. Built by Mohammed Usama Kazi.
