# 0002 · Code decides whether an alert works

Status: accepted

## Context
A model can write a convincing alert, and an equally convincing explanation of why it works.

## Decision
Verdicts come from code that compares three facts: when harm began, which alerts arrived, and when. A model may only
draft alerts.

## Consequences
The same run always gives the same verdict. Every fault needs a harm check, which is most of the work.
