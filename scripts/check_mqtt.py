"""Real TCP MQTT smoke test with a disposable test broker (not EMQX).
Run: uv run --no-project --with amqtt python scripts/check_mqtt.py
"""

import asyncio
import json
import os
import socket
import sqlite3
import sys
import tempfile
import urllib.request
from pathlib import Path

from amqtt.broker import Broker

ROOT = Path(__file__).resolve().parents[1]


async def main():
    external = "--emqx" in sys.argv
    if external:
        port = int(os.getenv("MQTT_TEST_PORT", "1883"))
    else:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
    broker = Broker(
        {
            "listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{port}"}},
            "plugins": {
                "amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}
            },
        }
    )
    processes, logs = [], []
    if not external:
        await broker.start()
    try:
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            for role in ("actuator", "edge", "replay"):
                log = open(temp / f"{role}.log", "w+", encoding="utf-8")
                logs.append(log)
                proc = await asyncio.create_subprocess_exec(
                    sys.executable,
                    str(ROOT / "mqtt_edge.py"),
                    role,
                    "--port",
                    str(port),
                    "--node",
                    role,
                    "--db",
                    str(temp / f"{role}.sqlite"),
                    stdout=log,
                    stderr=log,
                    cwd=ROOT,
                )
                processes.append(proc)
                await asyncio.sleep(1)
            feedback_test = "--feedback" in sys.argv or "--dashboard" in sys.argv
            if feedback_test:
                await asyncio.sleep(3)
                query = sqlite3.connect(temp / "edge.sqlite")
                incident = query.execute(
                    "SELECT id FROM workflows WHERE status='waiting'"
                ).fetchone()
                query.close()
                assert incident, "No pending feedback incident"
                if "--dashboard" in sys.argv:
                    # Panel must subscribe before the workflow event to expose feedback;
                    # inject the actual persisted pending workflow metadata after it connects.
                    panel = await asyncio.create_subprocess_exec(
                        sys.executable,
                        str(ROOT / "mqtt_dashboard.py"),
                        "--mqtt-port",
                        str(port),
                        "--port",
                        "21889",
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    processes.insert(0, panel)
                    await asyncio.sleep(1)
                    from amqtt.client import MQTTClient

                    publisher = MQTTClient()
                    await publisher.connect(f"mqtt://127.0.0.1:{port}")
                    query = sqlite3.connect(temp / "edge.sqlite")
                    pending = query.execute(
                        "SELECT id,room,deadline FROM workflows WHERE id=?", (incident[0],)
                    ).fetchone()
                    query.close()
                    await publisher.publish(
                        "care/events",
                        json.dumps(
                            {
                                "event_id": pending[0],
                                "room": pending[1],
                                "deadline": pending[2],
                                "transition": "await_response",
                            }
                        ).encode(),
                        qos=1,
                    )
                    await asyncio.sleep(0.3)

                    def post():
                        req = urllib.request.Request(
                            "http://127.0.0.1:21889/api/feedback",
                            data=json.dumps({"event_id": incident[0], "response": "help"}).encode(),
                            headers={
                                "Origin": "http://127.0.0.1:21889",
                                "Content-Type": "application/json",
                            },
                        )
                        with urllib.request.urlopen(req, timeout=5) as response:
                            assert response.status == 202

                    await asyncio.to_thread(post)
                    await publisher.disconnect()
                else:
                    feedback = await asyncio.create_subprocess_exec(
                        sys.executable,
                        str(ROOT / "mqtt_feedback.py"),
                        incident[0],
                        "help",
                        "--port",
                        str(port),
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    stdout, stderr = await feedback.communicate()
                    assert feedback.returncode == 0, stderr.decode()
            await asyncio.wait_for(processes[-1].wait(), timeout=25)
            await asyncio.sleep(2)
            if processes[-1].returncode:
                raise AssertionError("replay exited unsuccessfully")
            db = sqlite3.connect(temp / "edge.sqlite")
            states = db.execute("SELECT state FROM events").fetchall()
            receipts = [json.loads(row[0]) for row in db.execute("SELECT payload FROM receipts")]
            db.close()
            assert states == [("normal",)], states
            assert len(receipts) == (5 if feedback_test else 2) and all(
                r["status"] == "ok" for r in receipts
            ), receipts
            for log in logs:
                log.flush()
                log.seek(0)
                content = log.read()
                assert "Traceback" not in content, content
            print(
                json.dumps(
                    {
                        "transport": "real TCP MQTT",
                        "broker": f"EMQX localhost:{port}"
                        if external
                        else "amqtt test broker, not EMQX",
                        "dashboard_http": "--dashboard" in sys.argv,
                        "feedback_help": feedback_test,
                        "processes": len(processes),
                        "final_state": states[0][0],
                        "virtual_receipts": len(receipts),
                    }
                )
            )
    finally:
        for proc in processes:
            if proc.returncode is None:
                proc.terminate()
        for proc in processes:
            await proc.wait()
        for log in logs:
            log.close()
        if not external:
            await broker.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
