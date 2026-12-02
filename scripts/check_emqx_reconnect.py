"""Stop/start ONLY the dedicated eldercare-check Broker; verify SQLite retry.
Requires: EMQX_MQTT_PORT=21885 EMQX_DASHBOARD_PORT=21886 docker compose
-p eldercare-check -f deploy/compose.yaml up -d
"""

import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import paho.mqtt.client as mqtt

from edge_runtime import EdgeRuntime
from mqtt_edge import flush

CONTAINER = "eldercare-check-emqx-1"


def wait(check, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError("MQTT reconnect condition timed out")


def main():
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2, client_id=f"outbox-check-{uuid4().hex[:8]}"
    )
    received = []
    topic = f"care/test/reconnect/{uuid4().hex}"
    client.on_connect = lambda c, u, f, r, p: c.subscribe(topic, qos=1)
    client.on_message = lambda c, u, m: received.append(json.loads(m.payload))
    client.connect_async("127.0.0.1", 21885)
    client.reconnect_delay_set(1, 3)
    client.loop_start()
    stopped = False
    try:
        wait(client.is_connected)
        time.sleep(0.2)
        with tempfile.TemporaryDirectory() as temp:
            store = EdgeRuntime(Path(temp) / "outbox.sqlite")
            try:
                subprocess.run(["docker", "stop", CONTAINER], check=True, capture_output=True)
                stopped = True
                wait(lambda: not client.is_connected())
                with store.db:
                    store.emit(topic, {"test": "queued_while_offline"})
                flush(store, client)
                assert len(store.pending()) == 1
                store.close()
                store = EdgeRuntime(Path(temp) / "outbox.sqlite")
                assert len(store.pending()) == 1, "Queue did not survive store restart"
                subprocess.run(["docker", "start", CONTAINER], check=True, capture_output=True)
                stopped = False

                def broker_tcp_ready():
                    try:
                        with socket.create_connection(("127.0.0.1", 21885), timeout=0.2):
                            return True
                    except OSError:
                        return False

                wait(broker_tcp_ready, timeout=45)
                broker_ready_at = time.monotonic()
                wait(client.is_connected, timeout=5)
                reconnect_ms = round((time.monotonic() - broker_ready_at) * 1000)
                assert reconnect_ms <= 5000
                time.sleep(0.5)
                flush(store, client)
                wait(lambda: bool(received))
                assert len(store.pending()) == 0
                assert received[0]["test"] == "queued_while_offline"
                print(
                    json.dumps(
                        {
                            "broker": "EMQX 5.8.8 dedicated test instance",
                            "offline_message_persisted": True,
                            "sqlite_reopen_preserved": True,
                            "reconnected_and_delivered": True,
                            "reconnectAfterBrokerTcpReadyMs": reconnect_ms,
                            "scope": "dedicated broker and disposable test client; not network SLA",
                        }
                    )
                )
            finally:
                store.close()
    finally:
        if stopped:
            subprocess.run(["docker", "start", CONTAINER], capture_output=True)
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    main()
