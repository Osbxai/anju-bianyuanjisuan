import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from device_agent.device_service import DeviceService
from device_agent.schedules import Schedules, next_run


class ScheduleTests(unittest.TestCase):
    def test_interval_clamped(self):
        self.assertEqual(next_run("interval", "5s", "Asia/Shanghai", 0), (60, "60s"))

    def test_cron_timezone(self):
        due, _ = next_run("cron", "0 8 * * *", "Asia/Shanghai", 0)
        self.assertEqual(datetime.fromtimestamp(due, timezone.utc).hour, 0)

    def test_once_claim_and_failure_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = DeviceService(Path(tmp) / "db")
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
            calls = []

            def execute(data, rid):
                calls.append(rid)
                raise RuntimeError("no model")

            timers = Schedules(s, execute)
            timer = timers.create(
                {
                    "productId": "p",
                    "deviceId": "d",
                    "instruction": "check",
                    "scheduleKind": "once",
                    "scheduleExpr": "1970-01-01T00:01:00+00:00",
                },
                now=0,
            )
            self.assertEqual(timers.tick(60), 1)
            self.assertEqual(timers.tick(61), 0)
            self.assertEqual(timers.runs(timer["id"])[0]["status"], "failed")
            self.assertEqual(len(calls), 1)
            s.db.close()

    def test_policy_snapshot_and_bounded_transient_retry(self):
        import json
        from unittest.mock import patch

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
        calls = []

        def execute(data, rid):
            calls.append(data["executionPolicy"]["toolNames"])
            if len(calls) < 3:
                raise TimeoutError()
            return "checked"

        schedules = Schedules(s, execute)
        policy = {"toolNames": ["inspect_device"], "skillNames": []}
        timer = schedules.create(
            {
                "productId": "p",
                "deviceId": "d",
                "instruction": "check",
                "scheduleKind": "interval",
                "scheduleExpr": "60s",
                "executionPolicy": policy,
            },
            now=0,
        )
        policy["toolNames"].append("use_command")
        with patch("device_agent.schedules.time.sleep"):
            schedules.tick(60)
        result = json.loads(schedules.runs(timer["id"])[0]["result"])
        self.assertEqual(calls, [["inspect_device"]] * 3)
        self.assertEqual(result["output"], "checked")
        self.assertEqual(len(result["attempts"]), 3)
        self.assertGreaterEqual(result["durationMs"], 0)

    def test_misfire_skip_catch_up_and_deleted_timer_cannot_resume(self):
        from device_agent.device_service import ServiceError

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
        called = []
        timers = Schedules(s, lambda data, rid: called.append(data["misfirePolicy"]))
        common = {
            "productId": "p",
            "deviceId": "d",
            "instruction": "check",
            "scheduleKind": "interval",
            "scheduleExpr": "60s",
        }
        skipped = timers.create({**common, "misfirePolicy": "skip"}, now=0)
        catching = timers.create({**common, "misfirePolicy": "catch_up"}, now=0)
        self.assertEqual(timers.tick(600), 1)
        self.assertEqual(timers.runs(skipped["id"])[0]["status"], "skipped")
        self.assertEqual(timers.get(catching["id"])["nextRunAt"], 120)
        self.assertEqual(timers.get(skipped["id"])["nextRunAt"], 660)
        timers.delete(catching["id"])
        with self.assertRaises(ServiceError):
            timers.pause(catching["id"], True)

    def test_cron_or_semantics_and_dst_gap(self):
        now = datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc).timestamp()
        due, _ = next_run("cron", "0 8 15 * 1", "UTC", now)
        self.assertEqual(
            datetime.fromtimestamp(due, timezone.utc), datetime(2026, 11, 2, 8, tzinfo=timezone.utc)
        )
        # 02:30 does not exist on the spring-forward date in New York.
        now = datetime(2026, 3, 8, 5, 0, tzinfo=timezone.utc).timestamp()
        due, _ = next_run("cron", "30 2 * * *", "America/New_York", now)
        self.assertEqual(
            datetime.fromtimestamp(due, timezone.utc),
            datetime(2026, 3, 9, 6, 30, tzinfo=timezone.utc),
        )

    def test_invalid_schedules_rejected_before_storage_and_tick_is_bounded(self):
        from device_agent.device_service import ServiceError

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
        calls = []
        timers = Schedules(s, lambda *_: calls.append(1))
        common = {"productId": "p", "deviceId": "d", "instruction": "inspect", "timezone": "UTC"}
        for kind, expr in [
            ("cron", "60 * * * *"),
            ("cron", "* * *"),
            ("interval", "bad"),
            ("once", "yesterday"),
        ]:
            with self.assertRaises(ServiceError):
                timers.create({**common, "scheduleKind": kind, "scheduleExpr": expr}, now=0)
        self.assertEqual(timers.list(), [])
        for _ in range(25):
            timers.create({**common, "scheduleKind": "interval", "scheduleExpr": "60s"}, now=0)
        self.assertEqual(timers.tick(60), 20)
        self.assertEqual(len(calls), 20)
        self.assertEqual(timers.tick(60), 5)
