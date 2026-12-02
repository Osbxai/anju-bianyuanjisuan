import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from device_agent.capabilities import Capabilities
from device_agent.device_service import DeviceService, ServiceError


class CapabilityTests(unittest.TestCase):
    def test_command_enum_does_not_restrict_knowledge_or_memory_queries(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = DeviceService(Path(tmp) / "db")
            try:
                catalog = {
                    item["function"]["name"]: item["function"]["parameters"]
                    for item in Capabilities(service).catalog()
                }
                catalog["use_command"]["properties"]["id"]["enum"] = ["set_light"]
                for tool, field in [
                    ("search_knowledge", "query"),
                    ("search_memory", "query"),
                    ("use_skill", "name"),
                ]:
                    self.assertNotIn("enum", catalog[tool]["properties"][field])
            finally:
                service.db.close()

    def test_memory_scoped_and_unknown_args_rejected(self):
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
            for did in ["a", "b"]:
                s.register("p", {"id": did})
            c = Capabilities(s)
            c.execute("remember", {"key": "preference", "value": "quiet"}, "p", "a", "1", None)
            self.assertEqual(
                c.execute("search_memory", {"query": "quiet"}, "p", "b", "2", None)["memories"], []
            )
            self.assertEqual(
                len(
                    c.execute("search_memory", {"query": "quiet"}, "p", "a", "2", None)["memories"]
                ),
                1,
            )
            with self.assertRaises(ServiceError):
                c.execute("inspect_device", {"deviceId": "b"}, "p", "a", "3", None)
            s.db.close()

    def test_skills_require_real_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = DeviceService(Path(tmp) / "db")
            c = Capabilities(s)
            self.assertEqual(c.skills([]), [])
            self.assertTrue(
                any(x["name"] == "care-review" for x in c.skills(["inspect_device", "use_command"]))
            )
            s.db.close()

    def test_history_memory_and_desired_state_tools_are_scoped(self):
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
        for did in ["a", "b"]:
            s.register("p", {"id": did})
        c = Capabilities(s)
        c.execute("log_event", {"message": "checked"}, "p", "a", "1", None)
        self.assertEqual(len(c.execute("query_event_page", {}, "p", "a", "2", None)["events"]), 1)
        self.assertEqual(c.execute("query_event_page", {}, "p", "b", "2", None)["events"], [])
        c.execute("update_device_state", {"state": {"on": True}}, "p", "a", "3", None)
        self.assertTrue(s.inspect("p", "a")["state"]["desiredState"]["on"])
        self.assertNotIn("desiredState", s.inspect("p", "b")["state"])
        c.execute("remember", {"key": "pref", "value": "quiet"}, "p", "a", "4", None)
        self.assertFalse(
            c.execute("forget_memory", {"key": "pref"}, "p", "b", "5", None)["deleted"]
        )
        self.assertEqual(len(c.execute("list_memories", {}, "p", "a", "6", None)["memories"]), 1)
        self.assertTrue(c.execute("forget_memory", {"key": "pref"}, "p", "a", "7", None)["deleted"])

    def test_skill_resource_cannot_escape_directory_or_follow_escape_symlink(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as database_cleanup:
            root = Path(temp)
            skill = root / "skills" / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                "---\nname: demo\ndescription: Test resources\n---\nRead resources.",
                encoding="utf-8",
            )
            (skill / "resource.txt").write_text("reference", encoding="utf-8")
            outside = root / "private.txt"
            outside.write_text("private", encoding="utf-8")
            try:
                (skill / "linked.txt").symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links need Windows Developer Mode or elevated rights")
            service = DeviceService(":memory:")
            database_cleanup.callback(service.db.close)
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
            capabilities = Capabilities(service, root / "skills")
            self.assertEqual(
                capabilities.execute(
                    "read_file", {"base": "skill:demo", "path": "resource.txt"}, "p", "d", "1", None
                )["content"],
                "reference",
            )
            for path in ["../../private.txt", "linked.txt"]:
                with self.assertRaises(ServiceError):
                    capabilities.execute(
                        "read_file", {"base": "skill:demo", "path": path}, "p", "d", "2", None
                    )

    def test_automation_tools_preserve_device_scope_and_permission_snapshot(self):
        from device_agent.automation import Automation
        from device_agent.schedules import Schedules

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
        for did in ["a", "b"]:
            s.register("p", {"id": did})
        c = Capabilities(s)
        c.automation = Automation(s, None)
        c.schedules = Schedules(s, lambda *_: None)
        rule = {
            "id": "r",
            "name": "Rule",
            "enabled": True,
            "trigger": {"kind": "telemetry"},
            "actions": [{"type": "log_event", "message": "observed"}],
        }
        c.execute(
            "save_workflow", {"workflow": rule}, "p", "a", "1", None, active_tools={"log_event"}
        )
        self.assertEqual(c.automation.get("r")["trigger"]["deviceId"], "a")
        for name, args in [
            ("set_workflow_enabled", {"id": "r", "enabled": False}),
            ("delete_workflow", {"id": "r"}),
            ("save_workflow", {"workflow": rule}),
        ]:
            with self.assertRaises(ServiceError):
                c.execute(name, args, "p", "b", "2", None, active_tools={"log_event"})
        rule["id"] = "denied"
        with self.assertRaises(ServiceError):
            c.execute(
                "save_workflow",
                {"workflow": rule},
                "p",
                "a",
                "3",
                None,
                active_tools={"inspect_device"},
            )
        args = {"instruction": "inspect", "scheduleKind": "interval", "scheduleExpr": "3600s"}
        timer = c.execute(
            "schedule_task",
            args,
            "p",
            "a",
            "4",
            None,
            active_tools={"inspect_device", "schedule_task", "save_workflow"},
            active_skills={"care-review"},
        )
        self.assertEqual(
            timer["executionPolicy"],
            {"toolNames": ["inspect_device"], "skillNames": ["care-review"]},
        )
        with self.assertRaises(ServiceError):
            c.execute("cancel_scheduled_task", {"id": timer["id"]}, "p", "b", "5", None)
        with self.assertRaises(ServiceError):
            c.execute(
                "update_scheduled_task",
                {"id": timer["id"], "changes": {"executionPolicy": {"toolNames": ["use_command"]}}},
                "p",
                "a",
                "6",
                None,
            )

    def test_skill_resource_obeys_active_skill_whitelist(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as database_cleanup:
            root = Path(temp)
            skill = root / "demo"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: demo\ndescription: Demo\n---\nBody", encoding="utf-8"
            )
            (skill / "resource.txt").write_text("resource", encoding="utf-8")
            s = DeviceService(":memory:")
            database_cleanup.callback(s.db.close)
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
            c = Capabilities(s, root)
            for name, args in [
                ("read_file", {"base": "skill:demo", "path": "resource.txt"}),
                ("use_skill", {"name": "demo"}),
            ]:
                with self.assertRaises(ServiceError):
                    c.execute(name, args, "p", "d", "1", None, active_skills=set())

    def test_invalid_skill_fails_with_path_and_missing_dependency_is_diagnosed(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as database_cleanup:
            root = Path(temp)
            folder = root / "demo"
            folder.mkdir()
            path = folder / "SKILL.md"
            path.write_text("---\nname: wrong\ndescription: Demo\n---\nBody", encoding="utf-8")
            s = DeviceService(":memory:")
            database_cleanup.callback(s.db.close)
            with self.assertRaisesRegex(ServiceError, "SKILL.md"):
                Capabilities(s, root)
            path.write_text(
                '---\nname: demo\ndescription: Demo\nmetadata: {"requires.tools":["unavailable"]}\n---\nBody',
                encoding="utf-8",
            )
            c = Capabilities(s, root)
            self.assertEqual(c.skills([]), [])
            self.assertEqual(c.skill_issues[0]["missingTools"], ["unavailable"])
            path.write_text("---\nname: demo\ndescription: Demo\n---\nBody", encoding="utf-8")
            loaded = c.skills([])[0]
            self.assertEqual(loaded["baseHint"], "skill:demo")
            self.assertEqual(len(loaded["skillMdSha256"]), 64)
