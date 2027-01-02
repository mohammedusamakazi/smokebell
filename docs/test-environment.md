# The test environment

DocChase v1.1.0 runs from its own source and its own Compose file. Only the model server is replaced.

```mermaid
flowchart LR
  classDef ext fill:#F6F5F1,stroke:#121A2B,color:#121A2B
  classDef core fill:#121A2B,stroke:#121A2B,color:#F6F5F1
  classDef key fill:#0E7C6B,stroke:#0E7C6B,color:#F6F5F1
  T["Synthetic documents<br/>and a stand-in reviewer"]:::ext --> A["DocChase<br/>unchanged"]:::ext
  A --> X["Fault proxy"]:::key --> M["Stand-in model<br/>correct answers"]:::ext
  A -- "database, read-only" --> E["Exporter"]:::core
  E --> P["Prometheus<br/>starter alerts"]:::core --> AM["Alertmanager"]:::core --> I["Alert inbox<br/>and watchdog"]:::key
```

| Part | What it does | Code |
|---|---|---|
| Exporter | Turns database rows into metrics. Its account can read statuses, counts and times; the database refuses it any content | `smokebell/exporter.py`, `testbed/reader-*.sql` |
| Starter alerts | Seven rules for downtime, errors, latency and backlog, including the heartbeat. The baseline that later alerts must beat | `rules/starter.yaml` |
| Inbox | Records what a person would have received, and when. Raises the alarm if the heartbeat stops | `smokebell/inbox.py` |
| Fault proxy | Breaks the conversation between app and model on command | `testbed/fault_proxy.py` |
| Fault runner | Causes one failure, confirms harm, waits for the alert, cleans up | `testbed/run_fault.py` |
| Harm checks and scorer | Decide from facts and times what a run showed | `smokebell/harm.py`, `smokebell/score.py` |
| Stand-in model | Gives the right answer to every known document after about 5 seconds, and an error to any other | `testbed/standin_model.py` |
| Day runner | Sends the traffic, reviews what waits for a person, and judges the day | `testbed/run_day.py` |

## A quiet day must be earned
Silence could also mean that nothing happened. A healthy day passes only if no alert arrived **and** every document was
handled, every metric was present, the model knew every document, and the heartbeat kept coming.

## Rules for the starter alerts
They may change only to stop a false alarm on a healthy day. Changing them to catch a fault would make the baseline
look better, and the comparison meaningless.

## Causing a failure
A small proxy stands where DocChase expects its model. It passes everything through until it is told to break something,
and stops by itself after a time limit. For one failure it asks a real, smaller model instead. Other failures stop a
container, use up the database connections, change a setting of the app, or break the monitoring itself.

One run goes: ten healthy minutes, the failure, the first confirmed harm, then the wait for the right alert. The failure
is always removed again, and the run fails if anything of it is left. [Results](results.md) are published as they come out,
including the missed ones.

## Writing the missing alert
For a failure that a metric showed but no alert noticed, `smokebell/writer.py` asks an open model for one:

1. **It is told** the metrics, the existing alerts, what people noticed, and the highest value of every metric on healthy
   days and during the failure. It is not told which failure we caused, or how.
2. **It fills in fixed fields.** Code checks them and writes the query ([decision 0005](adr/0005-fixed-fields-and-an-open-model.md)).
3. **Recorded runs judge it** in a real Prometheus within seconds. It must fire in time and stay quiet on every healthy day.
   Its limit must also be well away from both normal and broken, and it may not depend on one document type.
4. **If it fails, it is told why** and tries again, three times at most.
5. **The failure is caused again**, live, also in versions the model never saw.

`python -m smokebell.writer replay` judges the kept answers again without a model. It needs `prometheus` and `promtool`.

## Running it
The long runs need Docker and are meant for CI. Add a label to a pull request, or start the workflow by hand:

| Label | What it does | Machine time |
|---|---|---|
| `run-days` | Plays all six healthy days | 5 hours |
| `run-faults` | Causes all 20 failures and the four unseen ones, with the starter alerts only | 14 hours |
| `run-writer` | Asks the AI model for alerts, and judges them on recorded runs | 1 hour |
| `run-proof` | Causes seven missed failures again, three ways each, and two unseen ones, with the written alerts installed | 10 hours |

A change to the alerts, the exporter or the test environment needs the healthy days and the failures before it is merged.

## Limits
- Most clients are new to DocChase, which asks a person about the documents of a supplier it does not know yet. On a
  normal day 82% go to a person. In an office that has used it for months, more wrong readings would be filed unseen.
- The stand-in model is always right, so healthy days say nothing about how accurate a real model is.
- The restart on day H4 waits until no job is running, because DocChase v1.1.0 can lose one otherwise.
- The first ten minutes of every day are ordinary traffic, so that DocChase knows its regular suppliers.
