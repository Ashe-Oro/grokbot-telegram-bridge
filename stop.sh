#!/usr/bin/env bash
# Stop the bridge started by start.sh (the supervisor and its relay child).
cd "$(dirname "$0")"
. ./pidutil.sh
relay_load_settings || exit 1
DATA_DIR="${GROKBOT_DATA_DIR:-$(pwd)}"
PIDFILE="$DATA_DIR/relay.pid"
relay_start_lock
if relay_is_running "$PIDFILE"; then
  group="$(ps -o pgid= -p "$pid" | tr -d ' ')"
  if [ "$group" = "$pid" ]; then
    kill -TERM -- "-$pid" 2>/dev/null || true
  else
    kill -TERM "$pid" 2>/dev/null || true
  fi
  # Wait briefly for the supervisor. No second signal or check for surviving children.
  for _ in 1 2 3 4 5; do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.2
  done

  echo "stop requested"
else
  echo "not running"
fi
rm -f "$PIDFILE"
