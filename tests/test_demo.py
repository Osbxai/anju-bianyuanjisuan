import io
import json
import unittest
from unittest.mock import patch

from scripts.demo import gateway_ready


class DemoReadinessTests(unittest.TestCase):
    def probe(self, health):
        ready = io.BytesIO(b"{}")
        ready.status = 200
        status = io.BytesIO(json.dumps(health).encode())
        with patch("scripts.demo.urlopen", side_effect=[ready, status]):
            return gateway_ready("http://127.0.0.1:3010")

    def test_http_ready_does_not_hide_a_disconnected_broker(self):
        self.assertFalse(
            self.probe(
                {
                    "status": "ok",
                    "checks": {"database": {"ready": True}, "mqtt": {"connected": False}},
                }
            )
        )

    def test_both_database_and_mqtt_must_be_ready(self):
        self.assertFalse(
            self.probe(
                {
                    "status": "not_ready",
                    "checks": {"database": {"ready": False}, "mqtt": {"connected": True}},
                }
            )
        )
        self.assertTrue(
            self.probe(
                {
                    "status": "ok",
                    "checks": {"database": {"ready": True}, "mqtt": {"connected": True}},
                }
            )
        )

    def test_invalid_or_unreachable_health_is_not_ready(self):
        with patch("scripts.demo.urlopen", side_effect=OSError("unreachable")):
            self.assertFalse(gateway_ready("http://127.0.0.1:3010"))
