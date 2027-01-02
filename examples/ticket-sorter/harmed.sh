#!/usr/bin/env bash
# Are customers being harmed right now? 0 means yes, 1 means no. This looks at results, never at the metrics that
# the alerts use: does the app answer, quickly enough, and did recent tickets reach the right team?
started=$(date +%s)
recent=$(curl -sf --max-time 10 http://127.0.0.1:8000/recent) || exit 0
wrong=$(jq '[.[] | select(.team != "billing")] | length' <<< "$recent") || exit 2
[ "$wrong" -lt 2 ] || exit 0
"$(dirname "$0")/send.sh" > /dev/null || exit 0
[ $(($(date +%s) - started)) -ge 3 ] && exit 0
exit 1
