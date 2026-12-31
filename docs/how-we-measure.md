# How we measure

## One run
```mermaid
flowchart LR
  classDef st fill:#FFFFFF,stroke:#121A2B,color:#121A2B
  classDef key fill:#0E7C6B,stroke:#0E7C6B,color:#F6F5F1
  A["Healthy traffic"]:::st --> B["Fault starts"]:::key --> C["First harm confirmed<br/>the clock starts"]:::st --> D["Alert reaches the inbox<br/>the clock stops"]:::key --> E["Fault removed<br/>clean-up checked"]:::st
```

A fault starts after ten healthy minutes unless a held-out variation says otherwise.

## Verdicts
| Verdict | Meaning |
|---|---|
| **DETECTED** | A relevant alert arrived before the time limit. An alert that arrives before the harm also counts |
| **LATE** | A relevant alert arrived after the limit |
| **SILENT** | A metric showed the problem, but no relevant alert arrived |
| **BLIND** | No metric showed the problem. A new alert cannot help; something new must be measured first |
| **NOISY** | An alert fired on a healthy day |
| **INVALID** | The fault did no real harm, so the run does not count for or against anybody |

## A relevant alert
Every alert names **one** symptom, such as `work_stuck`. It counts for a fault only if the catalogue lists that symptom
for the fault. Without this rule, one alert that fires for everything would score 100%.

## Confirming harm
A fault that hurts nobody proves nothing. So a separate check compares what the test sent in with what the app
produced. The validator also refuses a fault weaker than its own harm check.
No alert may use these checks, and the AI that drafts alerts never sees them.

| Check | What it compares |
|---|---|
| `work_done` | Share of items the app did not finish on its own |
| `finish_time` | Time to finish an item, against a healthy run |
| `tokens_per_item` | Model output per item, against a healthy run |
| `fields_correct` | Share of documents where the app's own reading, before anybody corrects it, has a known value wrong or missing |
| `needless_queries` | Share of notes that hold the facts, where the doctor is asked anyway |
| `waiting_for_people` | Items waiting for a person, against a healthy run |
| `probe_alert_lost` | An alert that worked before no longer arrives. For broken alarms only: we also cause the failure that the alert normally catches |

## Time limits
They are our judgement, not an industry standard: 5 to 10 minutes when work stops, up to 30 when answers are wrong and
several are needed to be sure. Fixing them now matters more than their exact value.

## Changing the catalogue
`catalogue/catalogue.lock.json` holds a checksum for every fault, variation and healthy day, and CI fails if one changes
without `make freeze`. Experiments may show that an entry is wrong. The commit that changes it must say why, and results
from before and after are not compared.

## Limits
- One author wrote the faults, the tool and both test apps.
- Traffic is synthetic. Quiet test days do not prove a low false-alarm rate on real traffic.
- A "healthy day" is a pattern lasting 30 to 45 minutes, not 24 hours.
- The hidden exam is hidden from the AI in our process, but this repository may one day be training data for a model.
