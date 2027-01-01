# 0006 · People's corrections show that answers are wrong

Status: accepted

## Context
A wrong answer in valid JSON looks like a good one. Errors, speed and uptime do not change, so no alert on them can
notice. Asking a second model to grade answers would add cost and another source of mistakes.

## Decision
Count what the app already stores: whether a person had to correct a document, and which type the model gave it. The
exporter reads these counts with a read-only account that cannot see names, amounts or text. The app is not changed.

## Consequences
- Two failures that nothing measured can now raise an alert.
- It works only where people check answers and correct them. An app that files everything alone needs another sign,
  such as a sample that is checked by hand.
- We chose these counts knowing both failures. How well they show failures we did not have in mind is not yet tested.
