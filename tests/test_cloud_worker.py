import unittest
from unittest.mock import Mock, patch

from device_agent.cloud_worker import CloudWorker


class CloudWorkerTests(unittest.TestCase):
    def test_runtime_snapshot_keeps_model_and_permissions_after_queue_edit(self):
        import tempfile, json
        from pathlib import Path
        from unittest.mock import MagicMock
        from device_agent.device_service import DeviceService
        from device_agent.cloud_api import CloudApi
        from device_agent.agent_runtime import AgentRuntime
        from device_agent.config import RuntimeConfigStore
        with tempfile.TemporaryDirectory() as temp:
            service = DeviceService(Path(temp) / "db.sqlite")
            try:
                service.create_product({"id":"p","deviceSpec":{"name":"p","description":"","commands":{},"properties":{},"events":{}}})
                service.register("p", {"id":"d"})
                settings = RuntimeConfigStore(Path(temp))
                settings.update({"models":{"agent":{"model":"before","apiKey":"private-test-secret"}},"permissions":{"tools":["inspect_device"]}}, settings.revision)
                store = MagicMock()
                store.enqueue.side_effect = lambda key,payload,revision: {"id":"r","payload":payload,"config_revision":revision}
                api = CloudApi(store, service)
                queued = api.submit({"productId":"p","deviceId":"d","message":"inspect"},"key")
                self.assertNotIn("private-test-secret", json.dumps(queued))
                settings.update({"models":{"agent":{"model":"after"}},"permissions":{"tools":[]}}, settings.revision)
                observed = {}
                def model(messages, tools):
                    observed.update(model=agent.runtime_configuration()["models"]["agent"]["model"],tools=[t["function"]["name"] for t in tools])
                    return {"content":"done"}
                agent = AgentRuntime(service, model=model, execute=lambda _:None, configuration=settings.snapshot)
                store.claim.return_value = queued
                CloudWorker(store, agent).once()
                self.assertTrue(store.settle.call_args.args[3])
                self.assertEqual(observed, {"model":"before","tools":["inspect_device"]})
                self.assertEqual(agent.runtime_configuration()["models"]["agent"]["model"],"after")
            finally:
                service.db.close()

    def test_contract_edit_does_not_change_queued_worker_snapshot(self):
        import json
        from device_agent.device_service import DeviceService
        devices = DeviceService(":memory:")
        self.addCleanup(devices.db.close)
        spec = {"name": "before", "description": "", "commands": {}, "properties": {}, "events": {}}
        devices.create_product({"id": "p", "deviceSpec": spec})
        frozen = devices.product("p")
        with devices.db:
            devices.db.execute("UPDATE products SET spec=? WHERE id='p'", (json.dumps({**frozen, "name": "after"}),))
        store = Mock()
        store.claim.return_value = {"id": "r", "config_revision": "frozen", "payload": {"productId": "p", "deviceId": "d", "message": "inspect", "deviceSpec": frozen}}
        class Agent:
            service = devices
            def turn(agent, *args, **kwargs):
                yield {"type": "complete", "content": devices.product("p")["name"]}
        CloudWorker(store, Agent()).once()
        self.assertEqual(store.settle.call_args.args[2]["events"][-1]["content"], "before")
        self.assertTrue(store.settle.call_args.args[3])
        self.assertEqual(devices.product("p")["name"], "after")

    def test_review_worker_retrieves_real_local_knowledge_without_device_effects(self):
        import json

        from device_agent.agent_runtime import AgentRuntime
        from device_agent.device_service import DeviceService
        from scripts.start_cloud_worker import review_agent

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

        def model(messages, tools):
            names = {t["function"]["name"] for t in tools}
            self.assertIn("search_knowledge", names)
            self.assertNotIn("use_command", names)
            if messages[-1]["role"] == "tool":
                matches = json.loads(messages[-1]["content"])["matches"]
                return {"content": "引用：" + matches[0]["id"]}
            return {
                "tool_calls": [
                    {
                        "id": "kb",
                        "function": {
                            "name": "search_knowledge",
                            "arguments": '{"query":"跌倒","topK":1}',
                        },
                    }
                ]
            }

        agent = review_agent(
            AgentRuntime(service, model, execute=lambda _: self.fail("Device effect"))
        )
        events = list(agent.turn("p", "d", "检索跌倒规程"))
        self.assertIn("KB-", events[-1]["content"])
        self.assertEqual(
            service.db.execute("SELECT count(*) FROM device_commands").fetchone()[0], 0
        )

    def test_maintenance_runs_periodically_without_sleeping_in_test(self):
        import threading

        store = Mock()
        stop = threading.Event()
        worker = CloudWorker(store, Mock())

        def once():
            if store.heartbeat.call_count == 4:
                stop.set()
            return True

        worker.once = once
        with patch("device_agent.cloud_worker.time.monotonic", side_effect=[0, 0, 30, 61, 61, 62]):
            worker.serve(stop)
        self.assertEqual(store.cleanup.call_count, 2)
        self.assertEqual(store.reconcile.call_count, 4)

    def test_standalone_review_can_retrieve_knowledge_but_cannot_expand_permissions(self):
        from scripts.start_cloud_worker import review_agent

        agent = Mock()
        original = agent.turn
        review_agent(agent)
        agent.turn("p", "d", "review")
        self.assertIn("search_knowledge", original.call_args.kwargs["allowed_tools"])
        self.assertNotIn("use_command", original.call_args.kwargs["allowed_tools"])
        agent.turn("p", "d", "review", allowed_tools={"inspect_device", "use_command"})
        self.assertEqual(original.call_args.kwargs["allowed_tools"], {"inspect_device"})

    def test_worker_executes_pinned_scope_and_settles_owned_run(self):
        store = Mock()
        store.claim.return_value = {
            "id": "run",
            "config_revision": "v1",
            "payload": {"productId": "home", "deviceId": "monitor", "message": "inspect"},
        }
        agent = Mock()
        agent.turn.return_value = iter([{"type": "complete", "content": "reviewed"}])
        self.assertTrue(CloudWorker(store, agent, "worker").once())
        args, kwargs = agent.turn.call_args
        self.assertEqual(args, ("home", "monitor", "inspect"))
        self.assertEqual(kwargs["session_id"], "cloud-run")
        store.settle.assert_called_once_with(
            "run",
            "worker",
            {"events": [{"type": "complete", "content": "reviewed"}], "configRevision": "v1"},
            True,
        )

    def test_no_work_has_no_model_call(self):
        store = Mock()
        store.claim.return_value = None
        agent = Mock()
        self.assertFalse(CloudWorker(store, agent).once())
        agent.turn.assert_not_called()
