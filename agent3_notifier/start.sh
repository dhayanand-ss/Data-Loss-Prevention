#!/usr/bin/env bash
set -euo pipefail

# Start the review UI in the background, then the A2A server in the foreground.
# Bash trap forwards SIGTERM to children so docker stop is clean.
python -m agent3_notifier.review_ui.app &
REVIEW_PID=$!

trap 'kill -TERM $REVIEW_PID 2>/dev/null || true' TERM INT

python -m agent3_notifier.server &
A2A_PID=$!

wait -n $REVIEW_PID $A2A_PID
EXIT=$?
kill -TERM $REVIEW_PID $A2A_PID 2>/dev/null || true
exit $EXIT
