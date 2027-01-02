#!/usr/bin/env bash
# One support ticket, like a customer would send it.
curl -sf --max-time 30 -H 'Content-Type: application/json' \
  -d '{"text": "My invoice is wrong"}' http://127.0.0.1:8000/tickets
