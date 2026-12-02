import threading
import time
import unittest

from device_agent.agent_runtime import AgentRuntime
from device_agent.device_service import DeviceService
from device_agent.streams import Streams


class StreamTests(unittest.TestCase):
    def test_interrupt_pending_model_prevents_effect_and_resume_replays_once(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        service.create_product(
            {
                "id": "p",
                "deviceSpec": {
                    "name": "Lamp",
                    "description": "",
                    "commands": {"power": {"description": "Switch", "parameters": {}}},
                    "properties": {},
                    "events": {},
                },
            }
        )
        service.register("p", {"id": "d"})
        entered = threading.Event()
        release = threading.Event()

        def model(messages, tools):
            entered.set()
            release.wait(5)
            return {
                "tool_calls": [{"id": "call", "function": {"name": "power", "arguments": "{}"}}]
            }

        agent = AgentRuntime(service, model, lambda _: self.fail("Interrupted command executed"))
        streams = Streams(service, agent)
        rid = streams.start(
            {"productId": "p", "deviceId": "d", "message": "switch", "sessionId": "s"}
        )
        self.assertTrue(entered.wait(2))
        first, _ = streams.read(rid, 0)
        self.assertEqual(first[0][1]["type"], "status")
        self.assertTrue(streams.interrupt("s"))
        release.set()
        for _ in range(100):
            remaining, status = streams.read(rid, first[-1][0])
            if status != "running":
                break
            time.sleep(0.01)
        self.assertEqual(status, "failed")
        self.assertEqual(remaining[-1][1]["code"], "SESSION_INTERRUPTED")
        self.assertEqual(streams.read(rid, remaining[-1][0])[0], [])
        self.assertEqual(
            service.db.execute("SELECT count(*) FROM device_commands").fetchone()[0], 0
        )

    def test_restart_closes_unfinished_stream(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        Streams(service, None)
        with service.db:
            service.db.execute("INSERT INTO chat_runs VALUES('run','session','running')")
        recovered = Streams(service, None)
        events, status = recovered.read("run", 0)
        self.assertEqual(status, "failed")
        self.assertEqual(events[-1][1]["code"], "PROCESS_RESTARTED")

    def test_shutdown_cancels_worker_before_database_close_and_refuses_new_runs(self):
        from device_agent.device_service import ServiceError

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
        started = threading.Event()

        class Agent:
            def turn(self, *args, **kwargs):
                started.set()
                kwargs["cancel"].wait(2)
                raise ServiceError("SESSION_INTERRUPTED", "Stopped", 409)
                yield

        streams = Streams(service, Agent())
        rid = streams.start({"productId": "p", "deviceId": "d", "message": "inspect"})
        self.assertTrue(started.wait(1))
        self.assertTrue(streams.shutdown(timeout=2))
        self.assertEqual(streams.read(rid, 0)[1], "failed")
        with self.assertRaises(ServiceError) as error:
            streams.start({"productId": "p", "deviceId": "d", "message": "inspect"})
        self.assertEqual(error.exception.code, "GATEWAY_STOPPING")

    def test_same_request_key_reuses_running_task_and_conflicting_prompt_is_rejected(self):
        from device_agent.device_service import ServiceError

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
        started = threading.Event()
        release = threading.Event()
        calls = []

        class Agent:
            def turn(self, *args, **kwargs):
                calls.append(args)
                started.set()
                release.wait(2)
                yield {"type": "complete", "content": "done"}

        streams = Streams(service, Agent())
        data = {"productId": "p", "deviceId": "d", "message": "inspect"}
        first = streams.start(data, "same-request")
        self.assertTrue(started.wait(1))
        self.assertEqual(streams.start(data, "same-request"), first)
        with self.assertRaises(ServiceError):
            streams.start({**data, "message": "another task"}, "same-request")
        release.set()
        self.assertTrue(streams.shutdown(2))
        self.assertEqual(len(calls), 1)
