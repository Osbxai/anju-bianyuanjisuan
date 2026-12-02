import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from device_agent.agent_runtime import AgentRuntime
from device_agent.config import RuntimeConfigStore
from device_agent.device_service import DeviceService, ServiceError


class WorkspaceTests(unittest.TestCase):
    def test_write_approval_denial_idempotency_and_scope(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as database_cleanup:
            service = DeviceService(Path(temp) / "db")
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
            for did in ("a", "b"):
                service.register("p", {"id": did})
            store = RuntimeConfigStore(temp)
            agent = AgentRuntime(
                service, lambda *_: {"content": "done"}, lambda _: None, store.snapshot
            )
            tools = agent.capabilities
            workspace = tools.workspace
            args = {"path": "report.txt", "content": "approved evidence"}
            with self.assertRaises(ServiceError):
                tools.execute("write_file", args, "p", "a", "one", None)
            store.update({"permissions": {"writeFile": True}}, store.read()["revision"])
            pending = tools.execute("write_file", args, "p", "a", "one", None)
            self.assertEqual(pending["status"], "pending")
            self.assertFalse((Path(temp) / "workspace/report.txt").exists())
            identity = pending["approvalId"]
            workspace.decide(identity, False)
            denied = tools.execute("write_file", args, "p", "a", "one", None)
            self.assertEqual(denied["result"]["code"], "APPROVAL_DENIED")
            self.assertFalse((Path(temp) / "workspace/report.txt").exists())
            with self.assertRaises(ServiceError):
                tools.execute("get_tool_approval", {"id": identity}, "p", "b", "two", None)
            approved = tools.execute("write_file", args, "p", "a", "three", None)
            self.assertEqual(workspace.decide(approved["approvalId"], True)["status"], "completed")
            self.assertEqual(workspace.read("report.txt")["content"], "approved evidence")
            for path in ("../config.json", ".env", "/tmp/private"):
                with self.assertRaises(ServiceError):
                    workspace.read(path)
            outside = Path(temp) / "private.txt"
            outside.write_text("private", encoding="utf-8")
            try:
                (Path(temp) / "workspace/link").symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links need Windows Developer Mode or elevated rights")
            with self.assertRaises(ServiceError):
                workspace.read("link")
            service.delete_device("p", "a")
            self.assertEqual(workspace.pending(), [])

    def test_command_needs_allowlist_and_explicit_approval_without_inherited_secrets(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as database_cleanup:
            service = DeviceService(Path(temp) / "db")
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
            store = RuntimeConfigStore(temp)
            agent = AgentRuntime(
                service, lambda *_: {"content": "done"}, lambda _: None, store.snapshot
            )
            store.update(
                {"permissions": {"executeCommand": True, "commandAllowlist": [sys.executable]}},
                store.read()["revision"],
            )
            args = {
                "argv": [
                    sys.executable,
                    "-c",
                    'import os;print("AGENT_MODEL_API_KEY" in os.environ)',
                ]
            }
            pending = agent.capabilities.execute("execute_command", args, "p", "d", "one", None)
            result = agent.capabilities.workspace.decide(pending["approvalId"], True)
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["result"]["output"].strip(), "False")
            with self.assertRaises(ServiceError):
                agent.capabilities.execute(
                    "execute_command", {"argv": ["unapproved"]}, "p", "d", "two", None
                )

    def test_pending_approval_cannot_follow_a_changed_root_and_command_output_is_bounded(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as database_cleanup:
            service = DeviceService(Path(temp) / "db")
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
            store = RuntimeConfigStore(temp)
            agent = AgentRuntime(
                service, lambda *_: {"content": "done"}, lambda _: None, store.snapshot
            )
            store.update(
                {
                    "permissions": {
                        "writeFile": True,
                        "executeCommand": True,
                        "commandAllowlist": [sys.executable],
                    }
                },
                store.read()["revision"],
            )
            pending = agent.capabilities.execute(
                "write_file", {"path": "report.txt", "content": "no"}, "p", "d", "one", None
            )
            store.update(
                {"permissions": {"workspaceRoot": str(Path(temp) / "different")}},
                store.read()["revision"],
            )
            result = agent.capabilities.workspace.decide(pending["approvalId"], True)
            self.assertEqual(result["result"]["code"], "APPROVAL_SCOPE_CHANGED")
            self.assertFalse((Path(temp) / "different/report.txt").exists())
            pending = agent.capabilities.execute(
                "execute_command",
                {"argv": [sys.executable, "-c", 'print("x"*1000000)']},
                "p",
                "d",
                "two",
                None,
            )
            result = agent.capabilities.workspace.decide(pending["approvalId"], True)
            self.assertTrue(result["result"]["truncated"])
            self.assertLessEqual(len(result["result"]["output"].encode()), 65536)
