import unittest

from device_agent.mqtt_contract import TOPICS, match_topic, render_topic, wildcard_topic


class TopicContractTests(unittest.TestCase):
    def test_all_ten_templates_round_trip_and_wildcard(self):
        self.assertEqual(len(TOPICS), 10)
        for template in TOPICS.values():
            topic = render_topic(template, {"productId": "care", "deviceId": "sensor"})
            captured = match_topic(template, topic)
            self.assertEqual(captured["productId"], "care")
            if "{deviceId}" in template:
                self.assertEqual(captured["deviceId"], "sensor")
            self.assertNotIn("{", wildcard_topic(template))

    def test_wildcard_and_path_injection_rejected(self):
        for value in ("a/b", "+", "#", "\0", " "):
            with self.assertRaises(ValueError):
                render_topic(TOPICS["deviceTelemetry"], {"productId": value, "deviceId": "d"})
        self.assertEqual(render_topic(TOPICS["productIn"], {"productId": ""}), "device-agent/_/in")
        self.assertIsNone(match_topic(TOPICS["deviceTelemetry"], "v1/p/d/event"))
