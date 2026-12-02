"""MQTT ingress role: persist care events into PostgreSQL without an HTTP listener."""

import json
import os
import signal
import sys
import threading
from pathlib import Path
from uuid import uuid4

import paho.mqtt.client as mqtt

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_agent.cloud_store import CloudStore
from device_agent.config import load_local_env


def main():
    load_local_env()
    if os.environ.get("DATABASE_DRIVER") != "postgres":
        raise ValueError("Ingress requires DATABASE_DRIVER=postgres")
    store = CloudStore(os.environ["DATABASE_URL"])
    identity = uuid4().hex
    stop = threading.Event()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)

    def connect(c, u, flags, reason, props):
        if not reason.is_failure:
            c.subscribe("care/events", qos=1)

    def receive(c, u, msg):
        if len(msg.payload) > 16384:
            return
        try:
            event = json.loads(msg.payload)
            if event.get("transition") != "opened":
                return
            incident = event["event_id"]
            if not isinstance(incident, str) or len(incident) > 128:
                return
            payload = {
                "productId": "edge-care",
                "deviceId": "home-monitor",
                "message": "复核以下边缘事件，说明证据和不确定性："
                + json.dumps(event, ensure_ascii=False),
            }
            store.enqueue("care-" + incident, payload, "care-review-v1")
        except (ValueError, KeyError, TypeError):
            return

    client.on_connect = connect
    client.on_message = receive
    client.connect_async(
        os.environ.get("MQTT_HOST", "127.0.0.1"), int(os.environ.get("MQTT_PORT", "21885"))
    )
    client.loop_start()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    try:
        while not stop.is_set():
            store.heartbeat(identity, "cloud-ingress")
            stop.wait(10)
    finally:
        client.disconnect()
        client.loop_stop()
        store.close()


if __name__ == "__main__":
    main()
