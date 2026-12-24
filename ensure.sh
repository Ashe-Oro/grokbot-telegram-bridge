#!/usr/bin/env bash
# Idempotent health check: starts the bridge if it is not running.
# Safe to run from cron, a systemd timer, or a scheduled Grok Bot routine
# (for hosts where PID 1 isn't systemd and cron isn't installed).
umask 077
cd "$(dirname "$0")"
. ./pidutil.sh
relay_load_settings || exit 1
DATA_DIR="${GROKBOT_DATA_DIR:-$(pwd)}"
PID="$DATA_DIR/relay.pid"
if relay_is_running "$PID"; then
  echo "ok: running (pid $pid)"
  exit 0
fi
command -v ffmpeg >/dev/null || echo "warn: ffmpeg missing (voice notes and some media decode will fail); install it with your package manager"
ASR_PYTHON="${GROKBOT_ASR_PYTHON:-$(pwd)/.venv-asr/bin/python}"
[ -x "$ASR_PYTHON" ] || echo "warn: ASR venv missing at $ASR_PYTHON"
echo "relay not running; starting"
if [ "${1:-}" = "--pairing-only" ] || [ -f "$DATA_DIR/pairing-only" ] || [ "${GROKBOT_PAIRING_ONLY:-0}" = 1 ]; then
  ./start.sh --pairing-only
else
  ./start.sh
fi
