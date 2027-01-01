"""Offline regression tests for the getUpdates deadline."""
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import relay


class TestPollTimeout(unittest.TestCase):
    def test_stalled_poll_exits(self):
        # Exercise the real watchdog in a child so an exit can't kill the suite.
        script = """
import io, sys, threading, time, urllib.error
from unittest.mock import patch
import relay

class Trickle(io.BytesIO):
    def read(self):
        while super().read(1):
            time.sleep(0.01)
        return b""

def urlopen(req, timeout):
    print("opened", flush=True)
    if sys.argv[1] == "blocked":
        threading.Event().wait()
    body = Trickle(b"x" * 1000)
    if sys.argv[1] == "error":
        raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, body)
    return body

relay.POLL_TIMEOUT = 0
relay.POLL_MARGIN = 0.15
with patch("urllib.request.urlopen", urlopen):
    relay._get_updates(42)
sys.exit(2)
"""
        for mode in ("blocked", "body", "error"):
            with self.subTest(mode=mode):
                child = subprocess.run(
                    [sys.executable, "-B", "-c", script, mode],
                    cwd=Path(__file__).resolve().parent,
                    env={"TELEGRAM_BOT_TOKEN": "123:fake-token"},
                    capture_output=True, text=True, timeout=3)
                self.assertEqual(child.stdout, "opened\n")
                self.assertEqual(child.stderr, "getUpdates watchdog expired, exiting for restart\n")
                self.assertEqual(child.returncode, 1)

    def test_success(self):
        with patch("urllib.request.urlopen", return_value=io.BytesIO(
                b'{"ok": true, "result": [{"update_id": 42}]}')) as open_url, \
             patch.dict(os.environ, TELEGRAM_BOT_TOKEN="123:fake-token"):
            self.assertEqual(relay._get_updates(42), [{"update_id": 42}])
        self.assertEqual(open_url.call_args.kwargs["timeout"], 40)
        self.assertEqual(relay.POLL_TIMEOUT + relay.POLL_MARGIN, 50)

    def test_retry_and_handle_after_disarming(self):
        bot = relay.Bot.__new__(relay.Bot)
        offsets = []
        handled = []

        def poll(method, params, timeout):
            self.assertEqual((method, params["timeout"], timeout), ("getUpdates", 0, 40))
            offsets.append(params["offset"])
            if len(offsets) == 1:
                raise relay.TgError(0, "network: TimeoutError")
            if len(offsets) == 2:
                return [{"update_id": 42}]
            raise KeyboardInterrupt

        real_sleep = time.sleep

        def handle(update):
            # A handler longer than the deadline must run to completion.
            real_sleep(0.2)
            handled.append(update["update_id"])

        with tempfile.TemporaryDirectory() as directory, \
             patch.object(relay, "STATE", os.path.join(directory, "state.json")), \
             patch.object(relay, "LOCK", os.path.join(directory, "state.lock")), \
             patch.object(relay, "tg", side_effect=poll), \
             patch.object(relay, "log"), \
             patch.object(relay, "POLL_TIMEOUT", 0), \
             patch.object(relay, "POLL_MARGIN", 0.15), \
             patch.object(relay.os, "_exit") as exit_process, \
             patch.object(relay.time, "sleep", return_value=None) as sleep:
            with relay.state() as state:
                state["offset"] = 42
            bot.handle = handle
            with self.assertRaises(KeyboardInterrupt):
                bot.poll_forever()
            with relay.state(write=False) as state:
                self.assertEqual(state["offset"], 43)
        self.assertEqual(offsets, [42, 42, 43])
        self.assertEqual(handled, [42])
        sleep.assert_called_once_with(1)
        exit_process.assert_not_called()


if __name__ == "__main__":
    unittest.main()
