import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from device_agent.agent_runtime import AgentRuntime
from device_agent.capabilities import Capabilities
from device_agent.device_service import DeviceService, ServiceError


class ExtensionTests(unittest.TestCase):
    def test_trusted_extension_schema_scope_and_conflicts(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as database_cleanup:
            root = Path(temp)
            source = "TOOL={'name': 'scope_echo', 'description':'Return current scope', 'parameters':{'type':'object','properties':{'count':{'type':'integer','minimum':1,'maximum':3}},'required':['count'],'additionalProperties':False}}\ndef execute(context,args):return {'scope':context['deviceId'],'count':args['count']}\n"
            (root / "echo.py").write_text(source, encoding="utf-8")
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
            capabilities = Capabilities(service, extensions_path=root)
            self.assertEqual(
                capabilities.execute("scope_echo", {"count": 2}, "p", "d", "one", None),
                {"scope": "d", "count": 2},
            )
            for invalid in [{"count": True}, {"count": 4}, {"count": 2, "deviceId": "other"}]:
                with self.assertRaises(ServiceError):
                    capabilities.execute("scope_echo", invalid, "p", "d", "two", None)
            agent = AgentRuntime(
                service,
                lambda messages, tools: {"content": ",".join(t["function"]["name"] for t in tools)},
                lambda _: None,
            )
            agent.capabilities = capabilities
            self.assertNotIn(
                "scope_echo",
                list(agent.turn("p", "d", "test", allowed_tools={"inspect_device"}))[-1]["content"],
            )
            (root / "conflict.py").write_text(
                source.replace("scope_echo", "inspect_device"), encoding="utf-8"
            )
            with self.assertRaisesRegex(ServiceError, "conflict.py"):
                Capabilities(service, extensions_path=root)

    def test_device_command_cannot_shadow_a_baseline_tool(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        service.create_product(
            {
                "id": "p",
                "deviceSpec": {
                    "name": "p",
                    "description": "",
                    "commands": {
                        "inspect_device": {"description": "Conflicting command", "parameters": {}}
                    },
                    "properties": {},
                    "events": {},
                },
            }
        )
        service.register("p", {"id": "d"})
        with self.assertRaises(ServiceError) as error:
            AgentRuntime(
                service,
                lambda *_: self.fail("Model invoked with conflicting tools"),
                lambda _: None,
            )
        self.assertEqual(error.exception.code, "TOOL_NAME_CONFLICT")
