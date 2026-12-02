import json
import tempfile
import unittest
from pathlib import Path

from device_agent.config import config_schema, load_runtime_config, public_config, validate_config


class RuntimeConfigTests(unittest.TestCase):
    def test_seed_defaults_and_invalid_field_path(self):
        with tempfile.TemporaryDirectory() as temp:
            config, issues = load_runtime_config(temp)
            self.assertEqual(len(config), 10)
            self.assertEqual(issues, [])
            Path(temp, "config.json").write_text(
                '{"models":{"agent":{"typo":1}}}', encoding="utf-8"
            )
            fallback, issues = load_runtime_config(temp)
            self.assertIn("$.models.agent.typo", issues[0])
            self.assertEqual(fallback["logging"]["level"], "info")
            with self.assertRaises(ValueError):
                load_runtime_config(temp, strict=True)

    def test_schema_and_secret_redaction(self):
        self.assertEqual(
            json.loads(Path("config/config.schema.json").read_text(encoding="utf-8")),
            config_schema(),
        )
        with tempfile.TemporaryDirectory() as temp:
            config, _ = load_runtime_config(temp)
            config["models"]["agent"] = {"apiKey": "private"}
            self.assertNotIn("private", json.dumps(public_config(config)))
            self.assertTrue(public_config(config)["models"]["agent"]["hasApiKey"])

    def test_home_override_and_explicit_environment_take_precedence(self):
        import os
        from unittest.mock import patch

        from device_agent.config import apply_runtime_config

        with (
            tempfile.TemporaryDirectory() as temp,
            patch.dict(
                os.environ,
                {
                    "DEVICE_AGENT_HOME": temp,
                    "MQTT_HOST": "explicit-host",
                    "MQTT_PORT": "1234",
                    "AGENT_MODEL_NAME": "explicit-model",
                },
            ),
        ):
            config, issues = load_runtime_config()
            self.assertTrue(Path(temp, "config.json").exists())
            config["models"]["agent"] = {"model": "file-model"}
            apply_runtime_config(config)
            self.assertEqual(os.environ["MQTT_HOST"], "explicit-host")
            self.assertEqual(os.environ["MQTT_PORT"], "1234")
            self.assertEqual(os.environ["AGENT_MODEL_NAME"], "explicit-model")

    def test_atomic_encrypted_save_conflict_restart_keep_and_clear(self):
        from device_agent.config import RuntimeConfigStore
        from device_agent.device_service import ServiceError

        with tempfile.TemporaryDirectory() as temp:
            store = RuntimeConfigStore(temp)
            original = store.read()["revision"]
            reply = store.update(
                {"models": {"agent": {"apiKey": "never-store-plaintext", "model": "demo"}}},
                original,
            )
            self.assertNotIn(
                "never-store-plaintext", Path(temp, "config.json").read_text(encoding="utf-8")
            )
            self.assertNotIn("never-store-plaintext", json.dumps(reply))
            with self.assertRaises(ServiceError) as error:
                store.update({"logging": {"level": "debug"}}, original)
            self.assertEqual(error.exception.status, 409)
            reopened = RuntimeConfigStore(temp)
            self.assertEqual(reopened.read()["revision"], reply["revision"])
            self.assertEqual(
                reopened.snapshot()["models"]["agent"]["apiKey"], "never-store-plaintext"
            )
            reopened.update({"models": {"agent": {"apiKey": ""}}}, reopened.read()["revision"])
            self.assertTrue(reopened.read()["config"]["models"]["agent"]["hasApiKey"])
            reopened.update({"models": {"agent": {"apiKey": None}}}, reopened.read()["revision"])
            self.assertFalse(reopened.read()["config"]["models"]["agent"]["hasApiKey"])

    def test_permission_change_applies_to_next_turn_and_cannot_be_expanded_by_caller(self):
        from device_agent.agent_runtime import AgentRuntime
        from device_agent.config import RuntimeConfigStore
        from device_agent.device_service import DeviceService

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
        store = RuntimeConfigStore()
        seen = []

        def model(messages, tools):
            seen.append({tool["function"]["name"] for tool in tools})
            return {"content": "done"}

        agent = AgentRuntime(service, model, lambda _: None, configuration=store.snapshot)
        list(agent.turn("p", "d", "first"))
        self.assertIn("log_event", seen[-1])
        store.update({"permissions": {"tools": ["inspect_device"]}}, store.read()["revision"])
        list(agent.turn("p", "d", "second", allowed_tools={"inspect_device", "log_event"}))
        self.assertEqual(seen[-1], {"inspect_device"})

    def test_worker_reader_observes_atomic_configuration_changes(self):
        from device_agent.config import RuntimeConfigStore

        with tempfile.TemporaryDirectory() as temp:
            api = RuntimeConfigStore(temp)
            worker = RuntimeConfigStore(temp)
            before = worker.read()["revision"]
            api.update({"permissions": {"tools": ["inspect_device"]}}, api.read()["revision"])
            self.assertEqual(worker.snapshot()["permissions"]["tools"], ["inspect_device"])
            self.assertNotEqual(worker.read()["revision"], before)

    def test_nested_integration_credentials_are_encrypted_and_redacted(self):
        from device_agent.config import RuntimeConfigStore

        with tempfile.TemporaryDirectory() as temp:
            store = RuntimeConfigStore(temp)
            store.update(
                {"im": {"custom": {"accessToken": "private-integration-token"}}},
                store.read()["revision"],
            )
            self.assertNotIn(
                "private-integration-token", Path(temp, "config.json").read_text(encoding="utf-8")
            )
            reopened = RuntimeConfigStore(temp)
            self.assertEqual(
                reopened.snapshot()["im"]["custom"]["accessToken"], "private-integration-token"
            )
            self.assertNotIn("private-integration-token", json.dumps(reopened.read()))

    def test_product_policy_only_narrows_global_and_caller_permissions(self):
        from device_agent.agent_runtime import AgentRuntime
        from device_agent.device_service import DeviceService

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
        service.set_product_policy("p", {"toolNames": ["inspect_device"], "skillNames": []})
        seen = []

        def model(messages, tools):
            seen.append({tool["function"]["name"] for tool in tools})
            return {"content": "done"}

        agent = AgentRuntime(service, model, lambda command: None)
        list(agent.turn("p", "d", "inspect", allowed_tools={"inspect_device", "log_event"}))
        self.assertEqual(seen[-1], {"inspect_device"})
        service.set_product_policy("p", {"toolNames": []})
        list(agent.turn("p", "d", "inspect"))
        self.assertEqual(seen[-1], set())

    def test_teacher_model_options_and_urls_are_validated(self):
        from device_agent.config import default_config

        config = default_config()
        config["models"]["agent"] = {
            "provider": "openai-compatible",
            "baseUrl": "https://example.invalid/v1",
            "model": "test",
            "temperature": 0.3,
            "maxTokens": 1000,
        }
        config["mqtt"].update(wsUrl="wss://example.invalid/mqtt", clientId="course-test")
        validate_config(config)
        for field, value in [
            ("temperature", True),
            ("temperature", 2.1),
            ("temperature", float("nan")),
            ("maxTokens", 0),
            ("provider", "unknown"),
            ("baseUrl", "https://user:password@example.invalid"),
        ]:
            current = {**config, "models": {"agent": {**config["models"]["agent"], field: value}}}
            with self.assertRaises(ValueError):
                validate_config(current)

    def test_corrupt_or_undecryptable_configuration_is_fail_closed_and_recoverable(self):
        from device_agent.config import RuntimeConfigStore

        with tempfile.TemporaryDirectory() as temp:
            store = RuntimeConfigStore(temp)
            store.update(
                {"models": {"agent": {"apiKey": "private-test-value"}}}, store.read()["revision"]
            )
            original = Path(temp, "config.json").read_bytes()
            Path(temp, ".config-key").unlink()
            reopened = RuntimeConfigStore(temp)
            self.assertTrue(reopened.issues)
            self.assertEqual(reopened.snapshot()["permissions"]["tools"], [])
            self.assertFalse(Path(temp, ".config-key").exists())
            reopened.update(
                {"models": {"agent": {"apiKey": "replacement-test-value"}}},
                reopened.read()["revision"],
            )
            self.assertEqual(next(Path(temp).glob("config.recovery-*.json")).read_bytes(), original)
            self.assertTrue(Path(temp, ".config-key").exists())
            Path(temp, "config.json").write_text("{invalid", encoding="utf-8")
            fallback, issues = load_runtime_config(temp)
            self.assertTrue(issues)
            self.assertEqual(fallback["permissions"]["tools"], [])
