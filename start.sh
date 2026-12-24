#!/usr/bin/env bash
# Start the Grok Bot Telegram bridge in the background.
# Reads settings from the environment, from .env next to this script, and from
# a 0600 secrets file (GROKBOT_SECRETS_FILE, default
# /workspace/.secrets/grokbot-telegram.env) so values survive a reboot that
# clears the process environment. Never echo those values.
# Refuses to start unless the webhook URL and key are set, unless --pairing-only is given.
# Launches supervise.sh, which restarts relay.py a few seconds after any exit.
set -eu
umask 077
cd "$(dirname "$0")"
. ./pidutil.sh
relay_load_settings || exit 1
DATA_DIR="${GROKBOT_DATA_DIR:-$(pwd)}"
mkdir -p "$DATA_DIR"
chmod 700 "$DATA_DIR"
PID="$DATA_DIR/relay.pid"
LOG="$DATA_DIR/relay.log"
relay_start_lock
if relay_is_running "$PID"; then echo "already running (pid $pid)"; exit 0; fi
if [ "${1:-}" = "--pairing-only" ] || [ "${GROKBOT_PAIRING_ONLY:-0}" = 1 ]; then
  export GROKBOT_PAIRING_ONLY=1
  : > "$DATA_DIR/pairing-only"
  chmod 600 "$DATA_DIR/pairing-only"
else
  export GROKBOT_PAIRING_ONLY=0
  rm -f "$DATA_DIR/pairing-only"
fi
python3 relay.py --check --require-webhook || exit 1
setsid nohup ./supervise.sh 9>&- >/dev/null 2>&1 < /dev/null &
pid=$!
for _ in {1..100}; do
  started="$(relay_starttime "$pid")" || started=""
  if [ -n "$started" ]; then
    printf '%s\n%s\n' "$pid" "$started" > "$PID"
    chmod 600 "$PID"
    if relay_is_running "$PID"; then
      echo "started pid $pid; log: $LOG"
      exit 0
    fi
  fi
  sleep 0.02
done
rm -f "$PID"
echo "supervisor failed to start"
exit 1
