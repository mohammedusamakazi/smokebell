# Use it on your own app

The GitHub Action in this repository starts a test copy of your app, breaks it on purpose, and checks that the
alert you expect arrives in time. It does not write alerts for you; the [alert writer](written-alert.md) works
only with the two test apps so far.

**Run it only on a test copy.** It makes your model fail and stops containers.

## What you need
- A test copy that starts on a GitHub runner, for example with Docker Compose, with your own Prometheus alerts.
- A model that answers in the format of Ollama or OpenAI's chat completions, without streaming. A small stand-in
  is enough, and free.
- A command that tells whether your users are being harmed.

## Three connections
| From | To | Why |
|---|---|---|
| Your app's model address | `http://host.docker.internal:9401` | SmokeBell stands between your app and its model |
| A webhook in your Alertmanager | `http://host.docker.internal:9402/alerts` | SmokeBell receives the alerts a person would get. Set `send_resolved: true` |
| The label `smokebell.test-environment: "yes"` | Each container it may stop | It never stops one without this label |

On Linux, containers need `extra_hosts: ["host.docker.internal:host-gateway"]` to find the runner.

## The file
```yaml
# smokebell.yaml
model_url: http://127.0.0.1:8001        # the real model, or your stand-in
start: docker compose up -d --wait
stop: docker compose down
send:
  command: ./send.sh                    # gives the app one piece of work
  every_seconds: 3
harmed: ./harmed.sh                     # 0 while users are being harmed, 1 while they are not
failures:
  - {cause: model-down, alerts: [ModelErrors], within_minutes: 5}
  - {cause: container-stopped, container: app, alerts: [AppDown], within_minutes: 5}
```

`harmed` decides when the clock starts, so it must look at results and not at the metrics your alerts use.
Otherwise a blind spot in your metrics hides itself. Any exit code other than 0 or 1 stops the experiment.

| Cause | What happens |
|---|---|
| `model-down` | Every call to the model fails |
| `some-calls-fail` | One call in five fails |
| `model-hangs` | The model never answers |
| `model-slow` | Answers take four times as long |
| `model-costs-more` | The model reports three times the tokens |
| `invalid-json` | Answers are cut in half |
| `empty-answers` | Answers keep their shape, with nothing in them |
| `changed-digits` | The last digit of each value is different |
| `old-answers` | The app gets the answer to an earlier question |
| `container-stopped` | One container stops; name it with `container` |

Optional times in minutes: `healthy_minutes` (5), `harm_minutes` (10) and `recover_minutes` (10).

## The workflow
```yaml
jobs:
  alerts:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v6
      - uses: mohammedusamakazi/smokebell@main   # better: the full commit you have reviewed
        with:
          config: smokebell.yaml
```

The report appears on the run's summary page. The job fails if an alert is missing or late, or if a failure
harmed nobody. Set `allow-missed: "true"` to report without failing. A broken experiment always fails.

| Result | Meaning |
|---|---|
| DETECTED | One of the alerts you listed arrived in time |
| LATE | It arrived after the time you allowed |
| MISSED | None of them arrived |
| INVALID | The failure harmed nobody that `harmed` could see, so it says nothing about your alerts |

## A complete example
[`examples/ticket-sorter`](../examples/ticket-sorter) is a small service with three ordinary alerts. It has no
alert for wrong answers, and SmokeBell reports that gap. The [`action` workflow](../.github/workflows/action.yml)
runs it on every change to the Action.

## Limits
- Streamed answers are refused, with a message that says so.
- Only chat and generate calls are broken. Embeddings and everything else pass through unchanged.
- Each failure is caused once, so a pass is one observation and not a rate.
- Your `start`, `send` and `harmed` commands run as they are. Treat `smokebell.yaml` like a workflow file.
