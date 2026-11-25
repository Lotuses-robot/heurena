#!/bin/bash
# Wait for the sandbox to stop backing off, then show what it did.
#
# The service retries on a 30 s schedule after a failure, so "is it fine now"
# is not answerable the instant the server comes back -- the next poll may be
# 29 seconds away. This polls the log instead of guessing at a sleep.
set -u

LOG=/var/log/heurena-sandbox.log

for i in $(seq 1 25); do
    last=$(tail -1 "$LOG")
    case "$last" in
        *"poll failed"*|*"poll still failing"*)
            sleep 3
            ;;
        *)
            echo "reconnected (checked ${i} times)"
            echo "--- last 6 lines ---"
            tail -6 "$LOG"
            exit 0
            ;;
    esac
done

echo "still backing off after ~75s"
tail -3 "$LOG"
exit 1