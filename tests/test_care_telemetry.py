import json
import time
import unittest

from device_agent.device_service import DeviceService
from device_agent.telemetry import CareTelemetry


class CareTelemetryTests(unittest.TestCase):
    def test_recent_ordered_summary_preserves_state_and_excludes_keypoints(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        service.create_product(
            {
                "id": "edge-care",
                "deviceSpec": {
                    "name": "Care",
                    "description": "",
                    "commands": {},
                    "properties": {},
                    "events": {},
                },
            }
        )
        service.register("edge-care", {"id": "home-monitor"})
        telemetry = CareTelemetry(service)
        event = {
            "event_id": "one",
            "input_source": "local pose inference",
            "observed_at": time.time(),
            "quality": "valid",
            "vision": {"posture": "upright", "person_count": 1, "keypoints": [[1, 2, 3]]},
        }
        self.assertTrue(telemetry.receive(json.dumps(event)))
        self.assertFalse(telemetry.receive(json.dumps(event)))
        device = service.inspect("edge-care", "home-monitor")
        self.assertTrue(device["observationFresh"])
        self.assertNotIn("keypoints", device["state"])
        event.update(event_id="old", observed_at=time.time() - 60)
        self.assertFalse(telemetry.receive(json.dumps(event)))
        self.assertEqual(service.db.execute("SELECT count(*) FROM device_events").fetchone()[0], 1)
