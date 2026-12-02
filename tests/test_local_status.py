import threading
import unittest

from device_agent.agent_runtime import AgentRuntime
from device_agent.device_service import DeviceService, ServiceError


class LocalStatusTests(unittest.TestCase):
    def setUp(self):
        self.service = DeviceService(":memory:")
        self.addCleanup(self.service.db.close)
        self.service.create_product(
            {
                "id": "p",
                "deviceSpec": {
                    "name": "fixture",
                    "description": "",
                    "commands": {},
                    "properties": {},
                    "events": {},
                },
            }
        )
        self.service.register("p", {"id": "d"})
        self.config = {}
        self.agent = AgentRuntime(
            self.service,
            model=lambda *_: self.fail("Local status must not call a remote model"),
            execute=lambda *_: self.fail("Local status must not execute an effect"),
            configuration=lambda: self.config,
        )

    def test_local_read_reports_real_scoped_evidence_without_model_or_effect(self):
        events = list(
            self.agent.local_status_turn(
                "p", "d", "请检查设备状态。", allowed_tools={"inspect_device"}
            )
        )
        self.assertEqual(
            [event["type"] for event in events], ["status", "tool_start", "tool_result", "complete"]
        )
        self.assertEqual(events[-1]["source"], "local_read_only")
        self.assertEqual(events[-1]["evidence"]["id"], "d")
        self.assertIn("离线", events[-1]["content"])
        self.assertIn("暂无新鲜观测", events[-1]["content"])
        self.assertEqual(self.agent.usage.summary(), [])

    def test_negation_effects_missing_scope_cancellation_and_policy_are_rejected(self):
        for prompt in ["不要检查设备状态", "检查设备状态并开灯"]:
            with self.assertRaises(ServiceError):
                list(self.agent.local_status_turn("p", "d", prompt))
        with self.assertRaises(ServiceError):
            list(self.agent.local_status_turn("p", "other", "检查设备状态"))
        stop = threading.Event()
        stop.set()
        with self.assertRaises(ServiceError):
            list(self.agent.local_status_turn("p", "d", "检查设备状态", cancel=stop))
        with self.assertRaises(ServiceError):
            list(self.agent.local_status_turn("p", "d", "检查设备状态", allowed_tools=set()))
        self.config = {"permissions": {"tools": []}}
        with self.assertRaises(ServiceError):
            list(self.agent.local_status_turn("p", "d", "检查设备状态"))
        self.config = {}
        self.service.set_product_policy("p", {"toolNames": []})
        with self.assertRaises(ServiceError):
            list(self.agent.local_status_turn("p", "d", "检查设备状态"))
