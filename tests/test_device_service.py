import tempfile
import unittest
from pathlib import Path

from device_agent.device_service import DeviceService, ServiceError


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = DeviceService(Path(self.tmp.name) / "db")
        self.s.create_product(
            {
                "id": "light",
                "deviceSpec": {
                    "name": "Light",
                    "description": "",
                    "commands": {
                        "power": {
                            "description": "Switch",
                            "parameters": {
                                "on": {"type": "bool", "description": "Power", "required": True}
                            },
                        }
                    },
                    "properties": {},
                    "events": {},
                },
            }
        )
        self.s.register("light", {"id": "one"})

    def tearDown(self):
        self.s.db.close()
        self.tmp.cleanup()

    def test_receipt_keeps_transition_order_when_clock_ties_or_reverses(self):
        from unittest.mock import patch

        for key, clock in (("tied", {"return_value": 100}),
                           ("reversed", {"side_effect": [40, 30, 20, 10]})):
            with self.subTest(clock=key), patch("device_agent.device_service.time.time", **clock):
                receipt = self.s.command("light", "one", {
                    "id": "power", "input": {"on": True}}, key,
                    lambda command: {"requestId": command["requestId"], "code": 0})
            self.assertEqual([state["state"] for state in receipt["states"]],
                             ["queued", "published", "succeeded"])

    def test_receipt_and_idempotency(self):
        calls = []

        def run(c):
            calls.append(c)
            return {"requestId": c["requestId"], "code": 0, "state": {"on": True}}

        a = self.s.command("light", "one", {"action": "power", "input": {"on": True}}, "key", run)
        b = self.s.command("light", "one", {"action": "power", "input": {"on": True}}, "key", run)
        self.assertEqual(a, b)
        self.assertEqual(len(calls), 1)
        self.assertEqual(a["status"], "succeeded")
        with self.assertRaises(ServiceError):
            self.s.command("light", "one", {"action": "power", "input": {"on": False}}, "key", run)

    def test_timeout_is_not_success(self):
        def run(c):
            raise TimeoutError()

        self.assertEqual(
            self.s.command("light", "one", {"action": "power", "input": {"on": True}}, "key", run)[
                "status"
            ],
            "expired",
        )

    def test_mismatched_response_fails(self):
        r = self.s.command(
            "light",
            "one",
            {"action": "power", "input": {"on": True}},
            "key",
            lambda c: {"requestId": "wrong", "code": 0},
        )
        self.assertEqual(r["status"], "failed")
        self.assertEqual(self.s.inspect("light", "one")["state"], {})

    def test_invalid_input_never_executes(self):
        with self.assertRaises(ServiceError):
            self.s.command(
                "light",
                "one",
                {"action": "power", "input": {"on": "yes"}},
                "key",
                lambda c: self.fail("executed"),
            )

    def test_invalid_or_future_observation_time_never_becomes_fresh(self):
        import json
        import time

        for value in ["invalid", True, None, time.time() + 1000]:
            with self.s.db:
                self.s.db.execute(
                    "UPDATE devices SET state=?", (json.dumps({"observedAt": value}),)
                )
            device = self.s.inspect("light", "one")
            self.assertFalse(device["observationFresh"])
            self.assertIsNone(device["observationAgeSeconds"])
