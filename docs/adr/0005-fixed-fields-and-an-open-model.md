# 0005 · The AI fills in fixed fields, and it is an open model

Status: accepted

## Context
A model that writes free PromQL can produce a query that is invalid, expensive or aimed at the test itself. A paid
model would also need a key and a budget from everybody who wants to repeat our results.

## Decision
The model chooses a metric, a reading, a number, a duration and the words. Code checks them and writes the PromQL. The
model is `qwen3:8b`, running in Ollama on the CI machine. Its answers are kept, and every pull request judges them again.

## Consequences
No key, no cost per call, and no data leaves the machine. An alert that joins several metrics cannot be written this way.
A larger model might do better; we have not measured that.
