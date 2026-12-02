"""Real MQTT freshness/watchdog integration, temporary amqtt broker.
Run: uv run --no-project --with amqtt python scripts/check_stream_faults.py
"""

import asyncio
import json
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from amqtt.broker import Broker
from amqtt.client import MQTTClient

ROOT = Path(__file__).resolve().parents[1]


async def wait_for(check, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        await asyncio.sleep(0.1)
    raise AssertionError("Condition not reached")


async def main():
    broker = Broker(
        {
            "listeners": {"default": {"type": "tcp", "bind": "127.0.0.1:21884"}},
            "plugins": {
                "amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}
            },
        }
    )
    await broker.start()
    edge = None
    publisher = MQTTClient()
    try:
        with tempfile.TemporaryDirectory() as temp:
            dbpath = Path(temp) / "edge.sqlite"
            log = open(Path(temp) / "edge.log", "w+", encoding="utf-8")
            try:
                edge = await asyncio.create_subprocess_exec(
                    sys.executable,
                    str(ROOT / "mqtt_edge.py"),
                    "edge",
                    "--port",
                    "21884",
                    "--db",
                    str(dbpath),
                    "--response-timeout",
                    "2",
                    stdout=log,
                    stderr=log,
                    cwd=ROOT,
                )
                await publisher.connect("mqtt://127.0.0.1:21884")
                await asyncio.sleep(1)

                def scalar(sql):
                    try:
                        with closing(sqlite3.connect(dbpath)) as db:
                            row = db.execute(sql).fetchone()
                            return row[0] if row else None
                    except sqlite3.OperationalError:
                        return None

                async def publish(smoke=0, age=0, reset=False):
                    obs = {
                        "event_id": uuid4().hex,
                        "room": "bedroom",
                        "observed_at": time.time() - age,
                        "input_source": "integration feature fixture",
                        "fall_confidence": 0,
                        "smoke_confidence": smoke,
                        "still_seconds": 0,
                        "response_seconds": 0,
                        "night": False,
                        "motion_level": 1,
                        "reset_session": reset,
                    }
                    await publisher.publish("care/observations", json.dumps(obs).encode(), qos=1)
                    return obs["event_id"]

                await publish()
                await wait_for(lambda: scalar("SELECT state FROM events") == "normal")
                await publish(smoke=0.99, age=60)
                await asyncio.sleep(0.3)
                assert scalar("SELECT state FROM events") == "normal", (
                    "Stale evidence opened incident"
                )
                assert scalar("SELECT COUNT(*) FROM commands") == 0
                await wait_for(lambda: scalar("SELECT state FROM events") == "fault", timeout=8)
                await publish(smoke=0.99)
                await wait_for(lambda: scalar("SELECT state FROM events") == "active")
                incident = scalar("SELECT id FROM events")
                reset_frame = await publish(reset=True)
                await wait_for(
                    lambda: scalar(f"SELECT COUNT(*) FROM seen WHERE id='{reset_frame}'") == 1
                )
                assert scalar("SELECT state FROM events") == "active"
                assert scalar("SELECT id FROM events") == incident, (
                    "Camera reset lost active incident"
                )
                await wait_for(
                    lambda: scalar("SELECT state FROM events") == "active_fault", timeout=8
                )
                await publish(smoke=0.99)
                await wait_for(lambda: scalar("SELECT state FROM events") == "active")
                assert scalar("SELECT id FROM events") == incident, (
                    "Recovery changed active incident ID"
                )
                request = {
                    "event_id": "voice-feedback",
                    "observed_at": time.time(),
                    "transcript": "救命",
                }
                await publisher.publish("care/help", json.dumps(request).encode(), qos=1)
                await wait_for(
                    lambda: (
                        scalar("SELECT status FROM workflows WHERE id='voice-feedback'")
                        == "waiting"
                    )
                )
                await publisher.publish(
                    "care/feedback",
                    json.dumps({"event_id": "voice-feedback", "response": "safe"}).encode(),
                    qos=1,
                )
                await wait_for(
                    lambda: (
                        scalar("SELECT status FROM workflows WHERE id='voice-feedback'")
                        == "acknowledged_followup"
                    )
                )
                await publisher.publish(
                    "care/help",
                    json.dumps(
                        {
                            "event_id": "voice-timeout",
                            "observed_at": time.time(),
                            "transcript": "需要帮助",
                        }
                    ).encode(),
                    qos=1,
                )
                await wait_for(
                    lambda: (
                        scalar("SELECT status FROM workflows WHERE id='voice-timeout'")
                        == "escalate"
                    )
                )
                log.flush()
                log.seek(0)
                assert "Traceback" not in log.read()
                print(
                    json.dumps(
                        {
                            "transport": "real MQTT",
                            "broker": "amqtt, not EMQX",
                            "stale_does_not_trigger": True,
                            "silence_detected": True,
                            "active_incident_preserved_on_recovery": True,
                            "camera_reset_preserves_incident": True,
                            "voice_help_feedback_and_timeout": True,
                        }
                    )
                )
            finally:
                if edge and edge.returncode is None:
                    edge.terminate()
                    await edge.wait()
                log.close()
    finally:
        await publisher.disconnect()
        await broker.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
