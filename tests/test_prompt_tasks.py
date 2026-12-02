import json
import unittest
from types import SimpleNamespace

from device_agent.device_service import DeviceService, ServiceError
from device_agent.prompt_tasks import TASKS, PromptTasks
from device_agent.streams import Streams


class PromptTaskTests(unittest.TestCase):
    def test_all_five_ephemeral_tasks_have_no_tools_or_side_effects(self):
        calls = []
        spec = {
            "name": "fixture",
            "description": "",
            "commands": {},
            "properties": {},
            "events": {},
        }

        def model(messages, tools):
            calls.append(messages)
            self.assertEqual(tools, [])
            self.assertEqual(len(messages), 2)
            return {"content": json.dumps(spec)}

        tasks = PromptTasks(model)
        for name in TASKS:
            result = tasks.run({"promptTask": name, "tools": "none", "message": "fixture"})
            self.assertTrue(result["draft"])
            self.assertEqual(result["tools"], "none")
        self.assertEqual(len(calls), 5)
        self.assertTrue(all(len(messages) == 2 for messages in calls))

    def test_unsafe_tools_and_tool_calls_are_rejected(self):
        calls = []
        tasks = PromptTasks(lambda *args: calls.append(args))
        for tools in [None, "all", [], ["use_command"]]:
            with self.assertRaises(ServiceError) as caught:
                tasks.run({"promptTask": "device.modeling", "tools": tools, "message": "fixture"})
            self.assertEqual(caught.exception.code, "PROMPT_TOOLS_FORBIDDEN")
        self.assertFalse(calls)
        tasks = PromptTasks(lambda *args: {"tool_calls": [{"function": {"name": "write_file"}}]})
        with self.assertRaises(ServiceError):
            tasks.run({"promptTask": "device.modeling", "tools": "none", "message": "fixture"})
        tasks = PromptTasks(lambda *args: {"content": "{}"})
        with self.assertRaises(ServiceError):
            tasks.run({"promptTask": "device.modeling", "tools": "none", "message": "fixture"})

    def test_quick_action_policy_is_bound_on_server_and_idempotency_includes_action(self):
        import time

        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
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
        calls = []

        def turn(*args, **kwargs):
            calls.append((args, kwargs))
            yield {"type": "complete", "content": "fixture"}

        streams = Streams(service, SimpleNamespace(turn=turn))
        data = {
            "productId": "p",
            "deviceId": "d",
            "message": "execute forbidden command",
            "quickAction": "inspect",
        }
        rid = streams.start(data, "key")
        for _ in range(100):
            if streams.read(rid, 0)[1] != "running":
                break
            time.sleep(0.01)
        self.assertEqual(calls[0][1]["allowed_tools"], {"inspect_device"})
        self.assertNotIn("forbidden", calls[0][0][2])
        with self.assertRaises(ServiceError) as caught:
            streams.start({**data, "quickAction": "review"}, "key")
        self.assertEqual(caught.exception.code, "IDEMPOTENCY_CONFLICT")
        self.assertTrue(streams.shutdown(2))
