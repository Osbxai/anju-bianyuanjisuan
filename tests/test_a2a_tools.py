import json
import unittest
from unittest.mock import Mock

from device_agent.agent_runtime import AgentRuntime
from device_agent.device_service import DeviceService


class CollaborationToolTest(unittest.TestCase):
    def test_model_can_delegate_and_observe_reply(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        service.create_product(
            {
                "id": "p",
                "deviceSpec": {
                    "name": "Care",
                    "description": "",
                    "commands": {},
                    "properties": {},
                    "events": {},
                },
            }
        )
        service.register("p", {"id": "d"})

        def model(messages, tools):
            if messages[-1]["role"] == "tool":
                self.assertEqual(json.loads(messages[-1]["content"])["content"], "peer result")
                return {"content": "verified"}
            self.assertIn("use_a2a", {t["function"]["name"] for t in tools})
            return {
                "tool_calls": [
                    {
                        "id": "delegate",
                        "function": {
                            "name": "use_a2a",
                            "arguments": json.dumps({"agentId": "peer", "message": "inspect"}),
                        },
                    }
                ]
            }

        agent = AgentRuntime(service, model, lambda _: None)
        peer = Mock()
        peer.call.return_value = {"status": "completed", "content": "peer result"}
        agent.capabilities.collaboration = peer
        self.assertEqual(list(agent.turn("p", "d", "ask peer"))[-1]["content"], "verified")
        peer.call.assert_called_once_with("peer", "inspect")
