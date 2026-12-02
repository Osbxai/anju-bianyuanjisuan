"""Exercise the real process lifecycle, without operator secrets or state."""

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class GatewayLifecycleTests(unittest.TestCase):
    def test_state_directory_and_sigterm_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env = dict(
                os.environ,
                EDGE_CARE_STATE_DIR=str(state),
                EDGE_CARE_ENV_FILE=str(Path(tmp) / "absent.env"),
                DATABASE_DRIVER="sqlite",
                HTTP_TLS_ENABLED="false",
                VOICE_TLS_ENABLED="false",
                TELEGRAM_BOT_TOKEN="invalid-test-token",
                TELEGRAM_CHAT_BINDINGS="invalid-json",
                FEISHU_APP_ID="invalid-test-id",
                FEISHU_APP_SECRET="invalid-test-secret",
                FEISHU_CHAT_BINDINGS="invalid-json",
            )
            process = subprocess.Popen(
                [sys.executable, str(ROOT / "gateway.py"), "--port", str(port), "--mqtt-port", "1"],
                cwd=tmp,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
            )
            try:
                deadline = time.monotonic() + 10
                while True:
                    if process.poll() is not None:
                        self.fail(process.stderr.read().decode())
                    try:
                        with urllib.request.urlopen(
                            f"http://127.0.0.1:{port}/readyz", timeout=1
                        ) as response:
                            self.assertEqual(response.status, 200)
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            self.fail("Readiness timeout")
                        time.sleep(0.1)
                self.assertTrue((state / "device-agent.sqlite").is_file())
                process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
                self.assertEqual(process.wait(timeout=10), 0)
                self.assertFalse((state / "device-agent.sqlite-wal").exists())
                logs = [
                    json.loads(line)
                    for path in (state / "logs").glob("device-agent-*.log*")
                    for line in path.read_text(encoding="utf-8").splitlines()
                ]
                messages = [item["msg"] for item in logs]
                self.assertIn("Feishu channel disabled by invalid configuration", messages)
                expected = [
                    "Loading configuration",
                    "Starting gateway",
                    "MQTT connecting",
                    "HTTP listening",
                    "Gateway ready",
                ]
                positions = [messages.index(message) for message in expected]
                self.assertEqual(positions, sorted(positions))
                closing_messages = [
                    "draining",
                    "closing channels",
                    "stopping timers",
                    "closing db",
                    "Gateway stopped",
                ]
                self.assertEqual(
                    [messages.index(message) for message in closing_messages],
                    sorted(messages.index(message) for message in closing_messages),
                )
                self.assertTrue(
                    all({"time", "level", "module", "msg"} <= set(item) for item in logs)
                )
                with closing(sqlite3.connect(state / "device-agent.sqlite")) as db:
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                process.stderr.close()

    def test_log_sink_fatal_threshold_stops_gateway_and_closes_database(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            state = root / "state"
            state.mkdir()
            (state / "logs").write_text("blocked log directory", encoding="utf-8")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env = dict(
                os.environ,
                DEVICE_AGENT_HOME=str(state),
                EDGE_CARE_STATE_DIR=str(state),
                EDGE_CARE_ENV_FILE=str(root / "absent.env"),
                TELEGRAM_BOT_TOKEN="",
                DATABASE_DRIVER="sqlite",
                HTTP_TLS_ENABLED="false",
                VOICE_TLS_ENABLED="false",
            )
            process = subprocess.Popen(
                [sys.executable, str(ROOT / "gateway.py"), "--port", str(port), "--mqtt-port", "1"],
                cwd=temp,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
            )
            try:
                deadline = time.monotonic() + 10
                responses = 0
                while time.monotonic() < deadline and process.poll() is None:
                    try:
                        with urllib.request.urlopen(
                            f"http://127.0.0.1:{port}/health", timeout=1
                        ) as response:
                            response.read()
                            responses += 1
                    except OSError:
                        pass
                    time.sleep(0.02)
                stdout, stderr = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 1, stderr.decode())
                self.assertGreater(responses, 0)
                records = [json.loads(line) for line in stdout.decode().splitlines()]
                self.assertTrue(
                    any(row["msg"] == "Log sink fatal threshold reached" for row in records)
                )
                self.assertFalse((state / "device-agent.sqlite-wal").exists())
                with closing(sqlite3.connect(state / "device-agent.sqlite")) as db:
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                process.stdout.close()
                process.stderr.close()
