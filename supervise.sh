#!/usr/bin/env bash
# Keeps relay.py running: restarts it a few seconds after any crash or exit.
umask 077
cd "$(dirname "$0")"
. ./pidutil.sh
relay_load_settings || exit 1
DATA_DIR="${GROKBOT_DATA_DIR:-$(pwd)}"
mkdir -p "$DATA_DIR"
chmod 700 "$DATA_DIR" || exit 1
LOG="$DATA_DIR/relay.log"
touch "$LOG" && chmod 600 "$LOG" || exit 1
trap 'kill "$child" 2>/dev/null; exit 0' TERM INT
while true; do
  python3 -u relay.py >> "$LOG" 2>&1 &
  child=$!
  wait "$child"
  echo "$(date '+%F %T') supervisor: relay exited (code $?); restarting in 5s" >> "$LOG"
  sleep 5
done
