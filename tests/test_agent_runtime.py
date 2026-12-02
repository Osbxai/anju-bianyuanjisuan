import tempfile
import unittest
from pathlib import Path

from device_agent.agent_runtime import AgentRuntime
from device_agent.device_service import DeviceService


class AgentTests(unittest.TestCase):
    def test_iteration_budget_is_configurable_and_stops_a_tool_loop(self):
        from device_agent.device_service import ServiceError
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        service.create_product({"id": "p", "deviceSpec": {"name": "p", "description": "",
            "commands": {}, "properties": {}, "events": {}}})
        service.register("p", {"id": "d"})
        calls = []
        def model(messages, tools):
            calls.append(1)
            return {"tool_calls": [{"id": str(len(calls)), "function": {
                "name": "inspect_device", "arguments": "{}"}}]}
        agent = AgentRuntime(service, model, execute=lambda _: None, configuration=lambda: {
            "models": {"agent": {"maxIterations": 2}}})
        with self.assertRaises(ServiceError) as error:
            list(agent.turn("p", "d", "inspect"))
        self.assertEqual(error.exception.code, "ITERATION_LIMIT")
        self.assertEqual(len(calls), 2)

    def test_model_tool_result_loop_and_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = DeviceService(Path(tmp) / "db")
            s.create_product(
                {
                    "id": "p",
                    "deviceSpec": {
                        "name": "Light",
                        "description": "",
                        "commands": {
                            "power": {
                                "description": "Power",
                                "parameters": {
                                    "on": {"type": "bool", "description": "", "required": True}
                                },
                            }
                        },
                        "properties": {},
                        "events": {},
                    },
                }
            )
            s.register("p", {"id": "d"})
            requests = []

            def model(messages, tools):
                requests.append(messages[:])
                if messages[-1]["role"] == "tool":
                    return {"content": "Completed"}
                return {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call1",
                            "type": "function",
                            "function": {"name": "power", "arguments": '{"on":true}'},
                        }
                    ],
                }

            agent = AgentRuntime(
                s, model, lambda c: {"requestId": c["requestId"], "code": 0, "state": c["input"]}
            )
            events = list(agent.turn("p", "d", "Turn on"))
            self.assertEqual(events[-1]["type"], "complete")
            self.assertEqual(len(requests), 2)
            self.assertEqual(s.inspect("p", "d")["state"], {"on": True})
            self.assertEqual(s.db.execute("SELECT COUNT(*) FROM agent_messages").fetchone()[0], 4)
            s.db.close()

    def test_truncated_history_starts_with_complete_turn(self):
        s = DeviceService(":memory:")
        self.addCleanup(s.db.close)
        s.create_product(
            {
                "id": "p",
                "deviceSpec": {
                    "name": "Lamp",
                    "description": "",
                    "commands": {},
                    "properties": {},
                    "events": {},
                },
            }
        )
        s.register("p", {"id": "d"})
        import json

        seen = []

        def model(messages, tools):
            seen.extend(messages)
            return {"content": "done"}

        agent = AgentRuntime(s, model, lambda _: None)
        scope = json.dumps(["p", "d", "default"])
        history = [
            {"role": "user", "content": "old"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "x"}]},
            {"role": "tool", "tool_call_id": "x", "content": "{}"},
            {"role": "assistant", "content": "old end"},
        ]
        history += [
            {"role": "user", "content": "next"},
            {"role": "assistant", "content": "done"},
        ] * 19
        with s.db:
            s.db.executemany(
                "INSERT INTO agent_messages(scope,body) VALUES(?,?)",
                [(scope, json.dumps(m)) for m in history],
            )
        list(agent.turn("p", "d", "new"))
        self.assertEqual(seen[1]["role"], "user")
        self.assertFalse(any(m.get("role") == "tool" for m in seen))

    def test_changed_tools_discard_old_conversation(self):
        s = DeviceService(":memory:")
        self.addCleanup(s.db.close)
        s.create_product(
            {
                "id": "p",
                "deviceSpec": {
                    "name": "Lamp",
                    "description": "",
                    "commands": {},
                    "properties": {},
                    "events": {},
                },
            }
        )
        s.register("p", {"id": "d"})
        seen = []

        def model(messages, tools):
            seen.append([m.get("content") for m in messages])
            return {"content": "done"}

        agent = AgentRuntime(s, model, lambda _: None)
        list(agent.turn("p", "d", "old private context"))
        list(agent.turn("p", "d", "new turn", allowed_tools={"inspect_device"}))
        self.assertNotIn("old private context", seen[-1])
        self.assertIn("Current UTC time:", seen[-1][0])
        self.assertIn("Allowed command IDs:", seen[-1][0])

    def test_truncated_model_output_is_rejected_before_tool_execution(self):
        import io
        import json
        from unittest.mock import patch

        from device_agent.agent_runtime import CompatibleModel
        from device_agent.device_service import ServiceError

        body = {
            "choices": [
                {
                    "finish_reason": "length",
                    "message": {"tool_calls": [{"function": {"name": "power", "arguments": "{}"}}]},
                }
            ]
        }
        with (
            patch.dict(
                "os.environ",
                {"AGENT_MODEL_BASE_URL": "https://example.invalid", "AGENT_MODEL_NAME": "test"},
            ),
            patch("device_agent.agent_runtime.load_local_env"),
            patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(body).encode())),
        ):
            with self.assertRaises(ServiceError) as error:
                CompatibleModel()([], [])
        self.assertEqual(error.exception.code, "MODEL_OUTPUT_TRUNCATED")

    def test_retry_scope_prevents_repeating_an_already_successful_device_effect(self):
        s = DeviceService(":memory:")
        self.addCleanup(s.db.close)
        s.create_product(
            {
                "id": "p",
                "deviceSpec": {
                    "name": "Lamp",
                    "description": "",
                    "commands": {"power": {"description": "Power", "parameters": {}}},
                    "properties": {},
                    "events": {},
                },
            }
        )
        s.register("p", {"id": "d"})
        effects = []
        requests = []

        def model(messages, tools):
            requests.append(1)
            if messages[-1]["role"] == "tool":
                return {"content": "done"}
            return {
                "tool_calls": [
                    {
                        "id": "call-" + str(len(requests)),
                        "function": {"name": "power", "arguments": "{}"},
                    }
                ]
            }

        def execute(command):
            effects.append(command)
            return {"requestId": command["requestId"], "code": 0}

        agent = AgentRuntime(s, model, execute)
        list(agent.turn("p", "d", "power", idempotency_scope="same-timer-run"))
        list(agent.turn("p", "d", "power", idempotency_scope="same-timer-run"))
        self.assertEqual(len(effects), 1)

    def test_corrupt_saved_history_is_discarded_without_breaking_new_turn(self):
        import json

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
        observed = []

        def model(messages, tools):
            observed.extend(messages)
            return {"content": "recovered"}

        agent = AgentRuntime(s, model, lambda _: None)
        s.db.execute(
            "INSERT INTO agent_messages(scope,body) VALUES(?,?)",
            (json.dumps(["p", "d", "default"]), "{broken"),
        )
        self.assertEqual(list(agent.turn("p", "d", "new"))[-1]["content"], "recovered")
        self.assertEqual([message["role"] for message in observed], ["system", "user"])
