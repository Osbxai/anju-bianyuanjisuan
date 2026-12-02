"""Real MQTT guide-topic telemetry and correlated virtual actuator acceptance."""

import argparse
import json
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import paho.mqtt.client as mqtt

from device_agent.automation import Automation
from device_agent.device_service import DeviceService
from device_agent.mqtt_contract import TOPICS, render_topic
from device_agent.mqtt_provider import MqttProvider


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=21885)
    args = parser.parse_args()
    pid = "protocol-" + uuid4().hex[:12]
    did = "virtual-lamp"
    service = DeviceService(":memory:")
    service.create_product(
        {
            "id": pid,
            "deviceSpec": {
                "name": "Protocol test",
                "description": "",
                "commands": {"power": {"description": "Switch", "parameters": {}}},
                "properties": {"temperature": {"type": "float", "description": "C"}},
                "events": {},
            },
        }
    )
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    actuator = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    provider = MqttProvider(service, client, Automation(service, None))
    subscriptions = []
    ready = threading.Event()
    actuator_ready = threading.Event()
    client.on_connect = lambda *unused: provider.subscribe()

    def subscribed(c, u, mid, reasons, properties):
        subscriptions.append(mid)
        if len(subscriptions) >= 4:
            ready.set()

    client.on_subscribe = subscribed
    client.on_message = lambda c, u, message: provider.receive(message.topic, message.payload)
    commands = render_topic(TOPICS["deviceCommands"], {"productId": pid, "deviceId": did})
    responses = render_topic(TOPICS["deviceResponses"], {"productId": pid, "deviceId": did})
    actuator.on_connect = lambda c, *unused: c.subscribe(commands, qos=1)
    actuator.on_subscribe = lambda *unused: actuator_ready.set()

    def execute(c, u, message):
        command = json.loads(message.payload)
        c.publish(
            responses,
            json.dumps(
                {
                    "requestId": command["requestId"],
                    "code": 0,
                    "state": {"on": True},
                    "virtual": True,
                }
            ),
            qos=1,
        )

    actuator.on_message = execute
    try:
        for connection in (client, actuator):
            connection.connect(args.host, args.port)
            connection.loop_start()
        if not ready.wait(5) or not actuator_ready.wait(5):
            raise TimeoutError("MQTT subscriptions not ready")
        topic = render_topic(TOPICS["deviceTelemetry"], {"productId": pid, "deviceId": did})
        message = json.dumps({"id": "telemetry-one", "payload": {"temperature": 25.5}})
        actuator.publish(topic, message, qos=1).wait_for_publish(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with service.lock:
                count = service.db.execute("SELECT count(*) FROM device_connections").fetchone()[0]
            if count:
                break
            time.sleep(0.02)
        else:
            raise TimeoutError("Telemetry did not register device")
        result = service.command(pid, did, {"id": "power"}, "once", provider.execute)
        assert result["status"] == "succeeded" and result["result"]["transport"] == "mqtt"
        assert service.inspect(pid, did)["state"]["on"] is True
        print(
            json.dumps(
                {
                    "transport": "real MQTT TCP",
                    "topicContracts": "guide default v1/device-agent",
                    "telemetryRegistered": True,
                    "commandStatus": result["status"],
                    "virtualActuator": True,
                    "physicalExecutionVerified": False,
                }
            )
        )
    finally:
        for connection in (client, actuator):
            connection.disconnect()
            connection.loop_stop()
        service.db.close()


if __name__ == "__main__":
    main()
