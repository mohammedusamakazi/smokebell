# 0001 · Failures before alerts

Status: accepted

## Context
A tool that tests alerts is easily made to look good by choosing failures it already handles.

## Decision
The failures, healthy days, time limits and our own predictions are written and frozen before any alert exists.
Checksums make later changes visible in review.

## Consequences
Some entries will turn out to be wrong once they run. They can be corrected, with the reason in the commit.
