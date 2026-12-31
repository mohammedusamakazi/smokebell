# 0003 · The AI never sees the exam

Status: accepted

## Context
An alert can be tuned until it passes the one test it was written for, and still miss the same failure next week.

## Decision
Two more versions of every fault, and four further faults, are kept in `catalogue/held_out.yaml`. A separate function
loads that file, and the rule writer is never given it.

## Consequences
We can report how alerts do on failures they were not written for. The file is public, so this protects our process; it
does not stop a future model from having read it.
