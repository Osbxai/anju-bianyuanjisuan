import json
import unittest
from types import SimpleNamespace

from device_agent.automation import Automation
from device_agent.device_service import DeviceService
from device_agent.mqtt_provider import MqttProvider


class MqttProviderTests(unittest.TestCase):
    def setUp(self):
        self.service = DeviceService(":memory:")
        self.addCleanup(self.service.db.close)
        self.service.create_product(
            {
                "id": "p",
                "deviceSpec": {
                    "name": "Lamp",
                    "description": "",
                    "commands": {"power": {"description": "Power", "parameters": {}}},
                    "properties": {"temperature": {"type": "float", "description": "C"}},
                    "events": {},
                },
            }
        )
        self.automation = Automation(self.service, None)
        self.client = SimpleNamespace(is_connected=lambda: True, publish=self.publish)
        self.provider = MqttProvider(self.service, self.client, self.automation)

    def publish(self, topic, body, qos):
        self.assertEqual(topic, "device-agent/p/device/d/commands")
        self.assertEqual(qos, 1)
        request = json.loads(body)
        self.provider.receive(
            "device-agent/p/device/d/responses",
            json.dumps({"requestId": request["requestId"], "code": 0, "state": {"on": True}}),
        )
        return SimpleNamespace(rc=0)

    def test_telemetry_auto_registers_deduplicates_and_commands_correlate(self):
        packet = json.dumps({"id": "reading", "payload": {"temperature": 25.5}})
        self.assertTrue(self.provider.receive("v1/p/d/telemetry", packet))
        self.provider.receive("v1/p/d/telemetry", packet)
        self.assertEqual(
            self.service.db.execute("SELECT count(*) FROM device_events").fetchone()[0], 1
        )
        device = self.service.inspect("p", "d")
        self.assertEqual(device["provider"], "mqtt")
        self.assertEqual(device["status"], "online")
        self.assertEqual(device["state"]["temperature"], 25.5)
        result = self.service.command("p", "d", {"id": "power"}, "once", self.provider.execute)
        self.assertEqual(result["status"], "succeeded")
        self.assertTrue(self.service.inspect("p", "d")["state"]["on"])
        self.assertTrue(self.provider.process_one())
        self.assertFalse(self.provider.process_one())

    def test_invalid_telemetry_does_not_change_shadow_and_timeouts_are_terminal(self):
        self.provider.receive("v1/p/d/telemetry", json.dumps({"payload": {"temperature": 25}}))
        self.provider.receive("v1/p/d/telemetry", json.dumps({"payload": {"temperature": "hot"}}))
        self.assertEqual(self.service.inspect("p", "d")["state"]["temperature"], 25)
        self.assertEqual(
            self.service.db.execute(
                "SELECT count(*) FROM device_events WHERE kind='validation_error'"
            ).fetchone()[0],
            1,
        )
        self.client.publish = lambda *args, **kwargs: SimpleNamespace(rc=0)
        result = self.service.command(
            "p", "d", {"id": "power", "timeoutMs": 1}, "timeout", self.provider.execute
        )
        self.assertEqual(result["status"], "expired")
        self.provider.receive(
            "device-agent/p/device/d/responses",
            json.dumps({"requestId": result["requestId"], "code": 0, "state": {"on": True}}),
        )
        self.assertNotIn("on", self.service.inspect("p", "d")["state"])

    def test_command_lifecycle_and_offline_before_publish_are_distinct(self):
        self.provider.receive("v1/p/d/telemetry", json.dumps({"payload": {"temperature": 25}}))
        completed = self.service.command(
            "p", "d", {"id": "power"}, "tracked", self.provider.execute
        )
        self.assertEqual(
            [row["state"] for row in completed["states"]], ["queued", "published", "succeeded"]
        )
        self.client.is_connected = lambda: False
        offline = self.service.command("p", "d", {"id": "power"}, "offline", self.provider.execute)
        self.assertEqual(offline["status"], "timeout_before_publish")
        self.assertNotIn("published", [row["state"] for row in offline["states"]])

    def test_failed_device_receipt_preserves_error_message(self):
        self.provider.receive("v1/p/d/telemetry", json.dumps({"payload": {"temperature": 25}}))

        def rejected(topic, body, qos):
            request = json.loads(body)
            self.provider.receive(
                "device-agent/p/device/d/responses",
                json.dumps(
                    {"requestId": request["requestId"], "code": 7, "message": "actuator blocked"}
                ),
            )
            return SimpleNamespace(rc=0)

        self.client.publish = rejected
        result = self.service.command("p", "d", {"id": "power"}, "reject", self.provider.execute)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["result"]["code"], 7)
        self.assertEqual(result["result"]["message"], "actuator blocked")
