# Threat model

SmokeBell breaks things on purpose, so its first duty is to break only the right thing. The last
column says which phase builds each answer; phases 0 to 3 are built, and phase 4 for the first app.

## What we protect
Any system that is not our test copy, the honesty of the published results, private data, and the model budget.

## Who we do not trust
| Party | Assumption |
|---|---|
| **The AI that drafts alerts** | May be wrong, may take shortcuts, and will optimise for whatever we score |
| **Text from the apps** (documents, logs, errors) | May contain hidden instructions |
| **Ourselves** | We want good numbers, so the exam is frozen before there is anything to score |

## Threats
| # | Threat | Answer | Phase |
|---|---|---|---|
| T1 | A fault reaches a real system | The runner starts only if it finds a marker that our test environment sets, and only targets containers it created | 3 |
| T2 | A fault is left running | Every fault has a time limit, and clean-up is checked after each run | 2 |
| T3 | The fault proxy ends up in a normal installation | It exists only in the test Compose file | 2 |
| T4 | An alert is written to fit one test | 40 hidden variations and four unseen faults | 0 (written), 3 (used) |
| T5 | An alert watches the test instead of the problem | Proxy metrics and test labels are never collected, and the checker refuses alerts that use them | 1, 3 |
| T6 | One alert that fires for everything | One symptom per alert, and six healthy days | 0 (rules), 2 |
| T7 | The exam is changed to improve a score | Checksums, checked in CI; every change is explained in a commit | 0 |
| T8 | A fault does nothing, and silence is counted as a miss | Harm is confirmed separately, or the run is INVALID | 2 |
| T9 | Private data reaches the AI | It gets metric names, labels and numbers only. Test data is synthetic | 3 |
| T10 | Hidden instructions steer the AI | Logs and document text are never sent, and its output must match a schema | 3 |
| T11 | An alert overloads Prometheus | Query limits in the checker, and a time limit | 3 |
| T12 | Runaway model cost | Three tries per gap, and an open model on the CI machine, which costs nothing per call | 3 |
| T13 | An alert that hides other alerts | The AI can add alerts, never delete or silence them, and cannot merge | 3 |

| T14 | The GitHub Action breaks a real system | It runs only in CI, or with a switch that promises a test copy; model faults reach only an app that was pointed at its proxy; it stops only containers with its label; model faults end by themselves, and the run starts a stopped container again. If the run itself is killed, that container stays stopped | 5 |
| T15 | Commands in someone else's `smokebell.yaml` | They run as written, so the file deserves the same review as a workflow | 5 |

## Accepted limits
- Someone with access to this repository can change the exam and its checksums together. Review of the commit is the
  protection.
- An alert that works in a test copy may still fail in production, where traffic and settings differ.
