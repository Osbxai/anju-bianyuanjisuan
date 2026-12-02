import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from device_agent.agent_runtime import AgentRuntime
from device_agent.device_service import DeviceService, ServiceError


class SessionJournalTests(unittest.TestCase):
    def test_header_history_corruption_rotation_and_scope_cleanup(self):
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
            seen = []

            def model(messages, tools):
                seen.append([item.get("content") for item in messages])
                return {"content": "done"}

            agent = AgentRuntime(service, model, lambda _: None)
            list(agent.turn("p", "d", "first private message"))
            files = list((Path(temp) / "sessions").rglob("*.jsonl"))
            self.assertEqual(len(files), 1)
            header = json.loads(files[0].read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(header["type"], "session")
            self.assertTrue(header["id"])
            import os

            if os.name == "nt":
                import subprocess

                from device_agent.private_files import windows_user_sid

                escaped = str(files[0]).replace("'", "''")
                script = (
                    "(Get-Acl -LiteralPath '"
                    + escaped
                    + "').Access | ForEach-Object { $_.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value }"
                )
                identities = subprocess.check_output(
                    ["powershell.exe", "-NoProfile", "-Command", script], text=True, timeout=10
                ).split()
                self.assertIn(windows_user_sid(), identities)
                self.assertTrue(
                    set(identities) <= {windows_user_sid(), "S-1-5-32-544", "S-1-3-4"},
                    "Session ACL grants access beyond the owner and Windows administrative principals",
                )
            else:
                self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
            list(agent.turn("p", "d", "second"))
            self.assertIn("first private message", seen[-1])
            files[0].write_text("{broken\n", encoding="utf-8")
            list(agent.turn("p", "d", "after corruption"))
            self.assertNotIn("first private message", seen[-1])
            self.assertNotIn("second", seen[-1])
            list(agent.turn("p", "d", "restricted", allowed_tools={"inspect_device"}))
            self.assertNotIn("after corruption", seen[-1])
            list(agent.turn("p", "d", "back to baseline"))
            self.assertNotIn("after corruption", seen[-1])
            self.assertNotIn("restricted", seen[-1])
            with self.assertRaises(ServiceError):
                list(agent.turn("p", "d", "invalid", session_id="../escape"))
            service.delete_product("p")
            self.assertEqual(list((Path(temp) / "sessions").rglob("*.jsonl")), [])

    def test_session_root_symlink_cannot_redirect_journals(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as database_cleanup:
            root = Path(temp)
            (root / "outside").mkdir()
            try:
                (root / "sessions").symlink_to(root / "outside")
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links need Windows Developer Mode or elevated rights")
            service = DeviceService(root / "db")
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
            agent = AgentRuntime(service, lambda *_: {"content": "done"}, lambda _: None)
            with self.assertRaises(ServiceError):
                list(agent.turn("p", "d", "inspect"))
            self.assertEqual(list((root / "outside").iterdir()), [])

    def test_skill_changes_or_policy_revocation_rotate_session_context(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as database_cleanup:
            root = Path(temp)
            skill = root / "skills/demo"
            skill.mkdir(parents=True)
            path = skill / "SKILL.md"
            path.write_text(
                "---\nname: demo\ndescription: Demo\n---\nOriginal guidance", encoding="utf-8"
            )
            service = DeviceService(root / "db")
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
            seen = []

            def model(messages, tools):
                seen.append([item.get("content") for item in messages])
                return {"content": "done"}

            agent = AgentRuntime(service, model, lambda _: None)
            agent.capabilities.root = root / "skills"
            list(agent.turn("p", "d", "before skill edit"))
            path.write_text(
                "---\nname: demo\ndescription: Demo\n---\nChanged guidance", encoding="utf-8"
            )
            list(agent.turn("p", "d", "after skill edit"))
            self.assertNotIn("before skill edit", seen[-1])
            service.set_product_policy("p", {"skillNames": []})
            list(agent.turn("p", "d", "revoked"))
            self.assertNotIn("after skill edit", seen[-1])
