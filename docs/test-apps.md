# What the two test apps really do

Read from the code of [DocChase v1.1.0](https://github.com/mohammedusamakazi/docchase/tree/v1.1.0) and
[ClaimMend v0.1.0](https://github.com/mohammedusamakazi/claimmend/tree/v0.1.0), not yet observed in a run. The versions are
pinned in `versions.env`. Later versions may behave differently, and that is fine: we test what was released.

## What shapes the catalogue
| | DocChase | ClaimMend |
|---|---|---|
| A model call fails | The document is read from its printed labels alone, and is **often filed as complete with values missing** if the supplier is known | The note stays unread and the claim waits for staff |
| The model never answers | Gives up after 180 seconds | Gives up after 120 seconds |
| The model server sends a reply in the wrong format | The job crashes, retries four times over 7.5 minutes, then is given up | The same note is read and fails on **every pass** |
| The worker dies or restarts mid-job | The job stays "running" for ever, so even a routine upgrade can lose one | Recovers alone |
| The answer is cut off at the token limit | Not checked | Rejected |
| A quoted value is not in the source | Lowers confidence, so a person reviews it | The value is dropped, so the doctor may be asked again |

## What a dead model does to DocChase
Measured by running DocChase's own reading code on 80 synthetic documents, with suppliers it already knows:

| Model | Documents with a value wrong or missing | Filed anyway | Sent to a person |
|---|---|---|---|
| Healthy | 0% | 0% | 29% |
| **Down** | **75%** | **75%** | 25% |
| Answers with empty fields | 75% | 75% | 25% |
| One digit changed | 100% | 0% | 100% |

DocChase catches wrong numbers well: its checks send all of them to a person. It does not notice a missing name, so
an outage looks like *less* work for people, not more. The catalogue first assumed that these documents would go to a
person; this measurement corrected it before any run was scored.

## Traps for the metrics
- Neither app exports metrics. SmokeBell reads their databases with a read-only account.
- **DocChase stores a time of zero for failed calls**, so averages look *faster* during an outage. Failed calls must be
  left out of timings.
- **A reply in the wrong format leaves no record of the call** in either app, because the work is rolled back. Only the
  job (DocChase) or the audit log (ClaimMend) shows it.
- Rows appear only when a unit of work is saved, so a call that hangs is invisible until it gives up.
- Demo mode can move the app's clock. Runs use real time and must not advance it.
- Both workers have a health check, but nothing in the Compose files tells anyone when it fails.

## What the test traffic must contain
- **DocChase:** documents whose values are *not* all printed with clear labels, because rules read labelled values and
  would hide a wrong answer from the model.
- **ClaimMend:** free-text notes, because the model is only asked when headings do not answer the question.
- **DocChase, for F17:** a scenario that lets the app file documents alone, as its own demo does. By default it starts by
  only watching.
- **DocChase:** many clients. It ignores a client whose checklist is complete, so each one sends four documents.
- **DocChase:** a person who clears the review queue. New suppliers always go to review, so without one the queue would
  grow on a perfectly healthy day.
