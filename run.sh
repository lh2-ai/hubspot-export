#!/usr/bin/env bash
# Runs the export until it finishes, resuming automatically:
#   exit 0   -> everything exported, stop
#   exit 3   -> paused at the daily API limit: wait, then resume
#   exit 1   -> some steps failed: wait a bit and retry (failed steps resume from checkpoint)
#   exit 2   -> fatal (HubSpot rejected the API key, or a crash): stop, fix, run again
#   exit 130 -> stopped with Ctrl+C / SIGTERM: stop
set -uo pipefail
cd "$(dirname "$0")"
# Settings come from .env (the Python code loads it). Pin RUN_ID for the whole loop so
# every attempt resumes the same export, even if the loop crosses midnight UTC.
if [ -z "${RUN_ID:-}" ] && [ -f .env ]; then
  RUN_ID="$(grep -E '^[[:space:]]*RUN_ID=' .env | tail -1 | cut -d= -f2- | tr -d "\"' ")"
fi
export RUN_ID="${RUN_ID:-$(date -u +%Y-%m-%d)}"

MAX_FAILED_RETRIES="${MAX_FAILED_RETRIES:-5}"
PAUSE_SLEEP_SEC="${PAUSE_SLEEP_SEC:-3600}"
FAILED_SLEEP_SEC="${FAILED_SLEEP_SEC:-300}"
failed=0

while true; do
  python3 -m hubspot_export run "$@"
  rc=$?
  case $rc in
    0) echo "Export $RUN_ID complete."; exit 0 ;;
    3) echo "Paused at the daily API limit. Resuming in ${PAUSE_SLEEP_SEC}s."; sleep "$PAUSE_SLEEP_SEC" ;;
    2) echo "Fatal error (see the last lines of the log). Fix it, then run ./run.sh again."; exit 2 ;;
    130) echo "Stopped. Run ./run.sh again to resume."; exit 130 ;;
    *) failed=$((failed + 1))
       if [ "$failed" -gt "$MAX_FAILED_RETRIES" ]; then
         echo "Steps still failing after $MAX_FAILED_RETRIES retries. Check: python3 -m hubspot_export status"; exit 1
       fi
       echo "Some steps failed (rc=$rc). Retry $failed/$MAX_FAILED_RETRIES in ${FAILED_SLEEP_SEC}s."; sleep "$FAILED_SLEEP_SEC" ;;
  esac
done
