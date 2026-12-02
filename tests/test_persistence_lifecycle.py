import os
import tempfile
import unittest
from pathlib import Path

from device_agent.automation import Automation
from device_agent.device_service import DeviceService, ServiceError
from device_agent.schedules import Schedules

SPEC = {"name": "Sensor", "description": "", "commands": {}, "properties": {}, "events": {}}


class PersistenceLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "db.sqlite"
        self.service = DeviceService(self.path)
        self.service.create_product({"id": "p", "deviceSpec": SPEC})
        self.service.register("p", {"id": "d"})

    def tearDown(self):
        self.service.db.close()
        self.temp.cleanup()

    def test_cross_product_registration_is_rejected_without_changing_owner(self):
        self.service.create_product({"id": "other", "deviceSpec": SPEC})
        with self.assertRaises(ServiceError) as error:
            self.service.register("other", {"id": "d"})
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(len(self.service.devices("p")), 1)
        self.assertEqual(self.service.devices("other"), [])

    def test_cursor_stays_consistent_while_events_arrive_and_cleanup_is_bounded(self):
        with self.service.db:
            for i in range(30):
                self.service.db.execute(
                    "INSERT INTO device_events VALUES(?,?,?,?,?,?)",
                    (str(i), "p", "d", "telemetry", 0, "{}"),
                )
        first = self.service.events("p", "d", 15)
        with self.service.db:
            self.service.db.execute(
                "INSERT INTO device_events VALUES('new','p','d','telemetry',9999999999,'{}')"
            )
        second = self.service.events("p", "d", 15, first[-1]["cursor"])
        self.assertEqual(len({e["id"] for e in first + second}), 30)
        self.assertEqual(self.service.cleanup_events(batch_size=7, max_batches=2), 14)
        self.assertEqual(
            self.service.db.execute("SELECT count(*) FROM device_events").fetchone()[0], 17
        )
        with self.assertRaises(ServiceError):
            self.service.cleanup_events(batch_size=5001)

    def test_delete_product_removes_its_automation_but_preserves_other_product(self):
        automation = Automation(self.service, lambda _: None)
        timers = Schedules(self.service, lambda *_: None)
        automation.save(
            {
                "id": "rule",
                "name": "Rule",
                "productId": "p",
                "enabled": True,
                "trigger": {"kind": "telemetry"},
                "actions": [{"type": "log_event", "message": "ok"}],
            }
        )
        automation.ingest({"id": "event", "productId": "p", "deviceId": "d", "kind": "telemetry"})
        timers.create(
            {
                "productId": "p",
                "deviceId": "d",
                "instruction": "inspect",
                "scheduleKind": "interval",
                "scheduleExpr": "60s",
            }
        )
        self.service.create_product({"id": "other", "deviceSpec": SPEC})
        self.service.register("other", {"id": "other-device"})
        self.service.delete_product("p")
        for table in (
            "workflows",
            "workflow_runs",
            "workflow_run_steps",
            "agent_timers",
            "devices",
        ):
            self.assertEqual(
                self.service.db.execute("SELECT count(*) FROM " + table).fetchone()[0],
                1 if table == "devices" else 0,
            )
        self.assertEqual(self.service.devices("other")[0]["id"], "other-device")

    @unittest.skipIf(
        os.name == "nt",
        "Windows prevents unlinking an open SQLite database; closed database probes are tested separately",
    )
    def test_health_detects_unlinked_database(self):
        self.assertTrue(self.service.check_health())
        self.path.unlink()
        self.assertFalse(self.service.check_health())

    def test_same_device_commands_never_overlap(self):
        import threading
        import time
        from concurrent.futures import ThreadPoolExecutor

        self.service.update_product(
            "p",
            {
                "deviceSpec": {
                    **SPEC,
                    "commands": {"power": {"description": "switch", "parameters": {}}},
                }
            },
        )
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def execute(command):
            calls.append(command["requestId"])
            if len(calls) == 1:
                entered.set()
                release.wait(2)
            return {"requestId": command["requestId"], "code": 0}

        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.service.command, "p", "d", {"id": "power"}, "first", execute)
            self.assertTrue(entered.wait(1))
            second = pool.submit(self.service.command, "p", "d", {"id": "power"}, "second", execute)
            time.sleep(0.05)
            self.assertEqual(len(calls), 1)
            release.set()
            self.assertEqual(first.result()["status"], "succeeded")
            self.assertEqual(second.result()["status"], "succeeded")
        self.assertEqual(len(calls), 2)
