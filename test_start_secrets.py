#!/usr/bin/env python3
"""Offline tests for start.sh secrets-file loading. No network, no real secrets."""
import os
import sys
from unittest.mock import patch
import bridge_config
import subprocess
import signal
import shutil
import time
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
START_SH = ROOT / "start.sh"

# Dummy values only. Tests assert these never appear in command output.
TOKEN = "unit-test-token-aaa"
URL = "https://example.invalid/hook"
KEY = "unit-test-webhook-key-bbb"
LLM_KEY = "unit-test-member-key-ccc"
FRESH_TOKEN = "unit-test-token-fresh-zzz"
FRESH_KEY = "unit-test-webhook-key-fresh-yyy"
SENTINELS = (TOKEN, URL, KEY, LLM_KEY, FRESH_TOKEN, FRESH_KEY)


def write_secrets(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Cover existing installations made with the previous Bash printf %q recipe.
    subprocess.run(
        [
            "bash",
            "-c",
            'umask 077; out="$5"; {'
            '  printf "export TELEGRAM_BOT_TOKEN=%q\\n" "$1";'
            '  printf "export GROKBOT_WEBHOOK_URL=%q\\n" "$2";'
            '  printf "export GROKBOT_WEBHOOK_KEY=%q\\n" "$3";'
            '  printf "export GROKBOT_MEMBER_LLM_API_KEY=%q\\n" "$4";'
            '} > "$out" && chmod 600 "$out"',
            "write_secrets",
            TOKEN,
            URL,
            KEY,
            LLM_KEY,
            str(path),
        ],
        check=True,
    )


def run_block(secrets_path, mode, extra_env=None):
    env = os.environ.copy()
    # Drop any real relay secrets from the test process environment.
    for name in (
        "TELEGRAM_BOT_TOKEN",
        "GROKBOT_WEBHOOK_URL",
        "GROKBOT_WEBHOOK_KEY",
        "GROKBOT_MEMBER_LLM_API_KEY",
        "GROKBOT_SECRETS_FILE",
        "SECRETS_FILE",
    ):
        env.pop(name, None)
    # Always override the default path so this test never touches a real secrets file.
    env["GROKBOT_SECRETS_FILE"] = secrets_path
    env["EXPECTED_TOKEN"] = TOKEN
    env["EXPECTED_KEY"] = KEY
    env["EXPECTED_LLM"] = LLM_KEY
    if extra_env:
        env.update(extra_env)
    script = """
import os, bridge_config
bridge_config.load_secrets()
for key, short in zip(bridge_config.CREDENTIALS, ("token", "url", "key", "llm")):
    value = os.environ.get(key)
    print(short + "_set=" + ("yes" if value else "no"))
    print(short + "_match=" + ("yes" if value == os.environ.get("EXPECTED_" + short.upper()) else "no"))
"""
    if secrets_path and os.path.isfile(secrets_path):
        os.chmod(secrets_path, mode)
    return subprocess.run(
        [sys.executable, "-B", "-c", script],
        cwd=str(ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


class TestStartSecrets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.secrets = Path(self.tmp.name) / "grokbot-telegram.env"

    def assert_no_sentinels(self, proc):
        blob = (proc.stdout or "") + (proc.stderr or "")
        for value in SENTINELS:
            self.assertNotIn(value, blob)

    def test_setup_examples_match(self):
        readme = (ROOT / "README.md").read_text()
        prompt = (ROOT / "SETUP-PROMPT.md").read_text().split("\n---\n", 1)[1].strip()
        self.assertIn(prompt, readme)
        setup = (ROOT / "docs" / "SETUP.md").read_text()
        diagram = setup.split("```mermaid", 1)[1].split("```", 1)[0]
        for method in ("sendMessage", "sendPhoto", "sendDocument", "sendVideo", "sendAudio"):
            self.assertIn(method, diagram)
        for doc in (readme, setup):
            self.assertIn("| Regular videos |", doc)
            self.assertIn("GROKBOT_UPLOAD_DIR", doc)
        self.assertNotIn("edits and media replies", (ROOT / "docs" / "HOW-WE-BUILT-IT.md").read_text())
        self.assertIn("photo, video, or voice content", (ROOT / "examples" / "routine-prompt.md").read_text())

    def test_pairing_mode_wiring(self):
        self.assertIn("export GROKBOT_PAIRING_ONLY=1", START_SH.read_text())
        self.assertIn('rm -f "$DATA_DIR/pairing-only"', START_SH.read_text())
        self.assertIn('./start.sh --pairing-only', (ROOT / "ensure.sh").read_text())
        self.assertIn('[ "${1:-}" = "--pairing-only" ]', (ROOT / "ensure.sh").read_text())
        self.assertIn('python3 -u relay.py', (ROOT / "supervise.sh").read_text())

    def test_check_loads_persisted_credentials_in_clean_shell(self):
        write_secrets(self.secrets)
        script = """
import relay, sys
from unittest.mock import patch
sys.argv = ["relay.py", "--check", "--require-webhook"]
with patch.object(relay, "load_dotenv"), patch.object(relay, "tg", return_value={"id": 1}) as tg:
    relay.main()
    tg.assert_called_once_with("getMe", timeout=15)
"""
        proc = subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT,
                              env={"GROKBOT_SECRETS_FILE": str(self.secrets),
                                   "GROKBOT_DATA_DIR": self.tmp.name},
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("webhook configured: True", proc.stdout)
        self.assert_no_sentinels(proc)
        self.assertIn("python3 relay.py --check --require-webhook", START_SH.read_text())

    def test_loads_0600_file_without_echoing(self):
        write_secrets(self.secrets)
        proc = run_block(str(self.secrets), 0o600)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_no_sentinels(proc)
        self.assertIn("token_set=yes", proc.stdout)
        self.assertIn("url_set=yes", proc.stdout)
        self.assertIn("key_set=yes", proc.stdout)
        self.assertIn("llm_set=yes", proc.stdout)
        self.assertIn("token_match=yes", proc.stdout)
        self.assertIn("key_match=yes", proc.stdout)
        self.assertIn("llm_match=yes", proc.stdout)
        self.assertNotIn("warning:", proc.stdout + proc.stderr)
        self.assertEqual(self.secrets.stat().st_mode & 0o777, 0o600)

    def test_env_wins_over_stale_file(self):
        write_secrets(self.secrets)
        proc = run_block(
            str(self.secrets),
            0o600,
            extra_env={
                "TELEGRAM_BOT_TOKEN": FRESH_TOKEN,
                "GROKBOT_WEBHOOK_KEY": FRESH_KEY,
                "EXPECTED_TOKEN": FRESH_TOKEN,
                "EXPECTED_KEY": FRESH_KEY,
                # Member key is unset: the stale file should fill it.
            },
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_no_sentinels(proc)
        self.assertIn("token_match=yes", proc.stdout)
        self.assertIn("key_match=yes", proc.stdout)
        self.assertIn("llm_match=yes", proc.stdout)
        self.assertIn("llm_set=yes", proc.stdout)
        self.assertNotIn("warning:", proc.stdout + proc.stderr)

    def test_file_fills_unset_vars(self):
        write_secrets(self.secrets)
        proc = run_block(str(self.secrets), 0o600, extra_env={"TELEGRAM_BOT_TOKEN": ""})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_no_sentinels(proc)
        self.assertIn("token_match=yes", proc.stdout)
        self.assertIn("key_match=yes", proc.stdout)

    def test_guide_persistence_round_trip(self):
        guide = (ROOT / "docs" / "SETUP-GUIDE.md").read_text()
        block = guide.split("## Persist secrets across reboots", 1)[1].split("```bash", 1)[1].split("```", 1)[0]
        for settings in ({"TELEGRAM_BOT_TOKEN": TOKEN, "GROKBOT_WEBHOOK_KEY": KEY},
                         {"TELEGRAM_BOT_TOKEN": FRESH_TOKEN, "GROKBOT_WEBHOOK_URL": URL,
                          "GROKBOT_MEMBER_LLM_API_KEY": "dummy' key & more"}):
            proc = subprocess.run(["bash", "-ec", block], cwd=self.tmp.name, capture_output=True,
                                  text=True, env=dict(settings, PATH=os.environ["PATH"],
                                                      GROKBOT_SECRETS_FILE=str(self.secrets)))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout + proc.stderr, "")
        self.assertEqual(self.secrets.stat().st_mode & 0o777, 0o600)
        with patch.dict(os.environ, GROKBOT_SECRETS_FILE=str(self.secrets), clear=True):
            bridge_config.load_secrets()
            self.assertEqual([os.environ[k] for k in bridge_config.CREDENTIALS],
                             [FRESH_TOKEN, URL, KEY, "dummy' key & more"])

    def test_unsafe_modes_refused(self):
        write_secrets(self.secrets)
        for mode in (0o644, 0o620, 0o606, 0o777):
            with self.subTest(mode=mode):
                proc = run_block(str(self.secrets), mode)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("Unsafe secrets file", proc.stderr)
                self.assert_no_sentinels(proc)
                self.assertEqual(self.secrets.stat().st_mode & 0o777, mode)

    def test_foreign_owner_refused(self):
        write_secrets(self.secrets)
        with patch.dict(os.environ, GROKBOT_SECRETS_FILE=str(self.secrets)), \
             patch.object(os, "geteuid", return_value=self.secrets.stat().st_uid + 1):
            with self.assertRaisesRegex(SystemExit, "Unsafe secrets file"):
                bridge_config.load_secrets()

    def test_link_and_parent_link_refused(self):
        write_secrets(self.secrets)
        link = self.secrets.with_name("link")
        link.symlink_to(self.secrets)
        parent = link.with_name("directory")
        parent.symlink_to(link.parent)
        for path in (link, parent / self.secrets.name):
            proc = run_block(str(path), 0o600)
            self.assertNotEqual(proc.returncode, 0)
            self.assert_no_sentinels(proc)

    def test_secrets_are_never_shell_code(self):
        marker = self.secrets.with_name("marker")
        for line in (f"touch {marker}", "PATH=/invalid", f"export TELEGRAM_BOT_TOKEN=$(touch {marker})"):
            self.secrets.write_text(line + "\n")
            proc = run_block(str(self.secrets), 0o600)
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(marker.exists())
            self.assertNotIn(line, proc.stderr)
        self.secrets.write_text(r"export GROKBOT_WEBHOOK_KEY=one\&two\ three" + "\n")
        proc = run_block(str(self.secrets), 0o600, {"EXPECTED_KEY": "one&two three"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("key_match=yes", proc.stdout)

    def test_start_rejects_unsafe_file_before_getme(self):
        root = self.secrets.parent
        for name in ("start.sh", "pidutil.sh", "bridge_config.py"):
            shutil.copy(ROOT / name, root / name)
        shutil.copy(ROOT / "relay.py", root / "relay_under_test.py")
        (root / "relay.py").write_text(
            'import relay_under_test as relay\nfrom unittest.mock import patch\n'
            'with patch.object(relay, "tg", side_effect=AssertionError("unexpected API call")):\n'
            '    relay.main()\n')
        write_secrets(self.secrets)
        self.secrets.chmod(0o640)
        proc = subprocess.run(["bash", "start.sh"], cwd=root, text=True, capture_output=True,
                              env={"PATH": os.environ["PATH"], "GROKBOT_SECRETS_FILE": str(self.secrets)})
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Unsafe secrets file", proc.stderr)
        self.assert_no_sentinels(proc)
        self.assertFalse((root / "relay.pid").exists())

    def test_stop_refuses_unsafe_dotenv_before_pid_handling(self):
        root = self.secrets.parent
        for name in ("stop.sh", "pidutil.sh", "bridge_config.py"):
            shutil.copy(ROOT / name, root / name)
        dotenv = root / ".env"
        dotenv.write_text("GROKBOT_PAIRING_ONLY=1\n")
        dotenv.chmod(0o644)
        pid = root / "relay.pid"
        pid.write_text("placeholder\n")
        proc = subprocess.run(["bash", "stop.sh"], cwd=root, capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"]})
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Unsafe .env", proc.stderr)
        self.assertIn("chmod 600", proc.stderr)
        self.assertTrue(pid.exists())
        self.assertFalse((root / "relay.start.lock").exists())

    def test_invalid_upload_timeout_stops_startup_and_check(self):
        import relay
        with patch.dict(os.environ, clear=True, GROKBOT_SECRETS_FILE=str(self.secrets)), \
             patch.object(bridge_config, "DOTENV_PATH", str(self.secrets.parent / ".env")), \
             patch.object(relay, "secure_runtime") as setup, patch.object(relay, "tg") as tg:
            for args in (["relay.py"], ["relay.py", "--check"]):
                for value in ("300s", "2.5", "0", "-1", "9" * 100, "3_00", '" 300 "', "+300", "３００"):
                    Path(bridge_config.DOTENV_PATH).write_text(f"GROKBOT_UPLOAD_TIMEOUT={value}\n")
                    Path(bridge_config.DOTENV_PATH).chmod(0o600)
                    os.environ.pop("GROKBOT_UPLOAD_TIMEOUT", None)
                    with self.subTest(args=args, value=value), patch.object(sys, "argv", args):
                        with self.assertRaisesRegex(SystemExit, "GROKBOT_UPLOAD_TIMEOUT") as error:
                            relay.main()
                        self.assertNotIn(value, str(error.exception))
            setup.assert_not_called()
            tg.assert_not_called()

    def test_missing_file_is_ok(self):
        missing = Path(self.tmp.name) / "missing.env"
        proc = run_block(str(missing), 0o600)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_no_sentinels(proc)
        self.assertIn("token_set=no", proc.stdout)
        self.assertIn("token_match=no", proc.stdout)
        self.assertNotIn("warning:", proc.stdout + proc.stderr)


class TestSupervisorIdentity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ("start.sh", "stop.sh", "ensure.sh", "supervise.sh", "pidutil.sh"):
            shutil.copy(ROOT / name, self.root / name)
        self.data = self.root / "data"
        self.data.mkdir()
        binpath = self.root / "bin"
        binpath.mkdir()
        python = binpath / "python3"
        python.write_text('#!/bin/bash\nif [ "${1:-}" = -u ]; then exec sleep 30; fi\nexit 1\n')
        python.chmod(0o700)
        self.env = dict(os.environ, GROKBOT_DATA_DIR=str(self.data),
                        GROKBOT_SECRETS_FILE=str(self.root / "absent"),
                        TELEGRAM_BOT_TOKEN=TOKEN, GROKBOT_WEBHOOK_URL=URL,
                        GROKBOT_WEBHOOK_KEY=KEY, PATH=str(binpath) + ":" + os.environ["PATH"])

    def run_script(self, name):
        return subprocess.run(["bash", name], cwd=self.root, env=self.env,
                              capture_output=True, text=True, timeout=5)

    def write_pid(self, pid, start=None):
        if start is None:
            start = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()[19]
        (self.data / "relay.pid").write_text(f"{pid}\n{start}\n")

    def test_foreign_live_pid_is_not_relay(self):
        with subprocess.Popen(["sleep", "30"]) as sleeper:
            try:
                for script in ("start.sh", "ensure.sh", "stop.sh"):
                    self.write_pid(sleeper.pid)
                    result = self.run_script(script)
                    self.assertNotIn("already running", result.stdout)
                    self.assertNotIn("ok: running", result.stdout)
                    self.assertIsNone(sleeper.poll())
                self.assertIn("not running", result.stdout)
                self.assertFalse((self.data / "relay.pid").exists())
            finally:
                sleeper.terminate()

    def test_real_supervisor_and_starttime(self):
        proc = subprocess.Popen(["bash", "./supervise.sh"], cwd=self.root,
                                env=self.env, start_new_session=True,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(0.1)
            self.write_pid(proc.pid)
            self.assertIn("ok: running", self.run_script("ensure.sh").stdout)
            self.assertIn("already running", self.run_script("start.sh").stdout)
            self.write_pid(proc.pid, "1")
            self.assertNotIn("ok: running", self.run_script("ensure.sh").stdout)
            self.write_pid(proc.pid)
            self.assertIn("stop requested", self.run_script("stop.sh").stdout)
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)

    def test_supervisor_path_as_unrelated_argument_is_rejected(self):
        proc = subprocess.Popen(["bash", "-c", "sleep 30 & wait", "./supervise.sh"],
                                cwd=self.root, start_new_session=True)
        try:
            self.write_pid(proc.pid)
            result = self.run_script("stop.sh")
            self.assertIn("not running", result.stdout)
            self.assertIsNone(proc.poll())
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)

    def test_concurrent_starts_launch_one_supervisor(self):
        python = self.root / "bin" / "python3"
        python.write_text('#!/bin/bash\nif [ "${1:-}" = -u ]; then exec sleep 30; fi\nexit 0\n')
        processes = [subprocess.Popen(["bash", "start.sh"], cwd=self.root, env=self.env,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for _ in range(2)]
        try:
            output = [p.communicate(timeout=5)[0] for p in processes]
            self.assertTrue(all(p.returncode == 0 for p in processes))
            self.assertEqual(sum("started pid" in out for out in output), 1)
            self.assertEqual(sum("already running" in out for out in output), 1)
            lines = (self.data / "relay.pid").read_text().splitlines()
            self.assertEqual(len(lines), 2)
            for name in ("relay.pid", "relay.start.lock"):
                self.assertEqual((self.data / name).stat().st_mode & 0o777, 0o600)
        finally:
            self.run_script("stop.sh")
            for proc in processes:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=5)

    def test_startup_lock_wiring(self):
        self.assertIn("relay_start_lock", START_SH.read_text())
        self.assertIn('flock -x 9', (ROOT / "pidutil.sh").read_text())
        self.assertIn('9>&-', START_SH.read_text())


if __name__ == "__main__":
    unittest.main()
