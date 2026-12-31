# 0004 · A broken alarm needs a watchdog outside it

Status: accepted

## Context
If Alertmanager sends alerts to the wrong place, an alert about that would go to the wrong place too.

## Decision
One alert fires all the time, as a heartbeat. The inbox, which is outside Alertmanager, raises the alarm when the
heartbeat stops. The catalogue marks these faults `outside_watchdog`.

## Consequences
The AI cannot fix these faults by writing an alert, so they are scored apart from the alerts it writes.
