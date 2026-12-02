import json
import unittest
from types import SimpleNamespace

from device_agent.device_service import DeviceService
from device_agent.mqtt_chat import MqttChat


class MqttChatTests(unittest.TestCase):
    def test_durable_chat_replays_cached_reply_without_repeating_agent(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        service.create_product(
            {
                "id": "p",
                "deviceSpec": {
                    "name": "p",
                    "description": "",
                    "commands": {},
                    "properties": {},
                    "events": {},
                },
            }
        )
        service.register("p", {"id": "d"})
        turns = []
        published = []

        def turn(*args, **kwargs):
            turns.append(args)
            yield {"type": "complete", "content": "device checked"}

        def publish(topic, body, qos):
            published.append((topic, json.loads(body)))
            return SimpleNamespace(
                rc=0, wait_for_publish=lambda **unused: None, is_published=lambda: True
            )

        channel = MqttChat(
            service,
            SimpleNamespace(is_connected=lambda: True, publish=publish),
            SimpleNamespace(turn=turn),
        )
        packet = json.dumps({"id": "one", "text": "inspect"})
        self.assertTrue(channel.receive("device-agent/p/in", packet))
        self.assertTrue(channel.process_one())
        self.assertEqual(published[0][0], "device-agent/p/out")
        self.assertEqual(published[0][1]["text"], "device checked")
        self.assertEqual(published[0][1]["requestId"], "one")
        channel.receive("device-agent/p/in", packet)
        channel.process_one()
        self.assertEqual(len(turns), 1)
        self.assertEqual(published[0], published[1])
        self.assertFalse(
            channel.receive("device-agent/p/device/d/in", json.dumps({"status": "online"}))
        )
