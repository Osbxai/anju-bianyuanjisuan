import tempfile
import unittest
from pathlib import Path

from device_agent.automation import Automation, condition
from device_agent.device_service import DeviceService, ServiceError


class AutomationTests(unittest.TestCase):
    def test_trigger_interval_survives_restart_and_isolates_devices(self):
        from unittest.mock import patch

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        service = DeviceService(Path(tmp.name) / "db")
        self.addCleanup(service.db.close)
        engine = Automation(service, None)
        engine.save({"id": "limited", "name": "limited", "enabled": True,
                     "trigger": {"kind": "telemetry"},
                     "actions": [{"type": "log_event", "message": "seen"}]})
        def event(identity, device="one"):
            return {"id": identity, "kind": "telemetry", "productId": "p", "deviceId": device}
        with patch("device_agent.automation.time.time", return_value=100):
            first = engine.ingest(event("a"))
            self.assertEqual(len(first), 1)
            self.assertEqual(engine.ingest(event("a")), first)
            self.assertEqual(engine.ingest(event("b")), [])
            self.assertEqual(len(engine.ingest(event("c", "two"))), 1)
            engine = Automation(service, None)
            self.assertEqual(engine.ingest(event("d")), [])
        with patch("device_agent.automation.time.time", return_value=110):
            self.assertEqual(len(engine.ingest(event("e"))), 1)
        rule = engine.get("limited")
        for invalid in (-1, True, "10", float("inf"), float("nan")):
            with self.assertRaises(ServiceError):
                engine.save({**rule, "minTriggerIntervalSeconds": invalid})

    def test_delete_device_clears_only_its_trigger_interval(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        service.create_product({"id": "p", "deviceSpec": {
            "name": "p", "description": "", "commands": {}, "properties": {}, "events": {}}})
        engine = Automation(service, None)
        engine.save({"id": "r", "name": "r", "enabled": True,
                     "trigger": {"kind": "telemetry"},
                     "actions": [{"type": "log_event", "message": "seen"}]})
        for device in ("one", "two"):
            service.register("p", {"id": device})
            engine.ingest({"id": device, "kind": "telemetry", "productId": "p", "deviceId": device})
        service.delete_device("p", "one")
        remaining = service.db.execute("SELECT device_id FROM workflow_trigger_limits").fetchall()
        self.assertEqual([row[0] for row in remaining], ["two"])
        service.delete_product("p")
        self.assertEqual(service.db.execute("SELECT count(*) FROM workflow_trigger_limits").fetchone()[0], 0)

    def test_conditions(self):
        self.assertTrue(
            condition({"payload": {"temp": 32}}, {"path": "payload.temp", "op": "gt", "value": 30})
        )
        self.assertFalse(
            condition({"payload": {"temp": True}}, {"path": "payload.temp", "op": "gt", "value": 0})
        )

    def test_workflow_persistence_dedupe_and_exact_device(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = DeviceService(Path(tmp) / "db")
            a = Automation(s, lambda c: None)
            a.save(
                {
                    "id": "test",
                    "name": "test",
                    "enabled": True,
                    "trigger": {"kind": "telemetry", "deviceId": "one"},
                    "actions": [{"type": "log_event", "message": "Observed"}],
                }
            )
            self.assertEqual(
                a.ingest({"id": "event", "kind": "telemetry", "deviceId": "one-other"}), []
            )
            event = {"id": "event", "kind": "telemetry", "deviceId": "one"}
            first = a.ingest(event)
            second = a.ingest(event)
            self.assertEqual(first, second)
            self.assertEqual(first[0]["status"], "completed")
            self.assertEqual(len(first[0]["steps"]), 1)
            self.assertEqual(len(Automation(s, lambda c: None).runs()), 1)
            s.db.close()

    def test_desired_state_action_does_not_execute_device_command(self):
        s = DeviceService(":memory:")
        self.addCleanup(s.db.close)
        s.create_product(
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
        s.register("p", {"id": "d"})
        engine = Automation(s, lambda command: self.fail("Unexpected device effect"))
        engine.save(
            {
                "id": "desired",
                "name": "Desired",
                "enabled": True,
                "trigger": {"kind": "telemetry"},
                "actions": [{"type": "update_device_state", "state": {"on": True}}],
            }
        )
        run = engine.ingest({"id": "one", "kind": "telemetry", "productId": "p", "deviceId": "d"})[
            0
        ]
        self.assertEqual(run["status"], "completed")
        self.assertTrue(s.inspect("p", "d")["state"]["desiredState"]["on"])

    def test_all_condition_operators_reject_incompatible_types(self):
        event = {"value": 3, "text": "care room", "items": ["care", 3]}
        for op, value, expected in [
            ("exists", None, True),
            ("eq", 3, True),
            ("neq", 4, True),
            ("gt", 2, True),
            ("gte", 3, True),
            ("lt", 4, True),
            ("lte", 3, True),
        ]:
            self.assertEqual(
                condition(event, {"path": "value", "op": op, "value": value}), expected, op
            )
        for op in ["eq", "neq", "gt", "gte", "lt", "lte", "contains"]:
            self.assertFalse(condition(event, {"path": "value", "op": op, "value": "3"}), op)
        self.assertTrue(condition(event, {"path": "text", "op": "contains", "value": "care"}))
        self.assertTrue(condition(event, {"path": "items", "op": "contains", "value": 3}))
        self.assertFalse(condition(event, {"path": "missing", "op": "exists"}))

    def test_invalid_workflow_shape_is_rejected_before_persistence(self):
        import copy

        from device_agent.device_service import ServiceError

        s = DeviceService(":memory:")
        self.addCleanup(s.db.close)
        engine = Automation(s, None)
        base = {
            "id": "r",
            "name": "Rule",
            "enabled": True,
            "trigger": {"kind": "telemetry"},
            "actions": [{"type": "log_event"}],
        }
        for field, value in [
            ("trigger", []),
            ("actions", [None]),
            ("conditions", {}),
            ("conditions", [None]),
        ]:
            invalid = copy.deepcopy(base)
            invalid[field] = value
            with self.assertRaises(ServiceError):
                engine.save(invalid)
        self.assertEqual(engine.rules(), [])

    def test_all_five_trigger_kinds_and_event_fields(self):
        from device_agent.device_service import ServiceError

        s = DeviceService(":memory:")
        self.addCleanup(s.db.close)
        engine = Automation(s, None)
        for kind in ["telemetry", "device_event", "status", "command_response", "validation_error"]:
            trigger = {"kind": kind}
            if kind == "device_event":
                trigger.update(eventName="alert", eventType="alert")
            rule = {
                "id": kind,
                "name": kind,
                "enabled": True,
                "trigger": trigger,
                "actions": [{"type": "log_event", "message": "observed"}],
            }
            engine.save(rule)
            run = engine.ingest({"id": kind, **trigger})[0]
            self.assertEqual(run["workflowId"], kind)
            self.assertEqual(run["status"], "completed")
            if kind != "device_event":
                with self.assertRaises(ServiceError):
                    engine.save(
                        {**rule, "id": "invalid", "trigger": {**trigger, "eventName": "bad"}}
                    )

    def test_workflow_running_record_is_recovered_after_process_crash(self):
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "db"
            script = "from device_agent.device_service import DeviceService;from device_agent.automation import Automation;import os,json,sys;s=DeviceService(sys.argv[1]);a=Automation(s,None);s.db.execute('INSERT INTO workflow_runs VALUES(?,?,?,?,?)',('crashed','rule','event','running',json.dumps({})));s.db.commit();os._exit(7)"
            process = subprocess.run([sys.executable, "-c", script, str(path)], capture_output=True)
            self.assertEqual(process.returncode, 7)
            s = DeviceService(path)
            try:
                engine = Automation(s, None)
                self.assertEqual(engine.run("crashed")["status"], "failed")
            finally:
                s.db.close()
