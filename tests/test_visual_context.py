import json
import tempfile
import time
import unittest
from pathlib import Path

from device_agent.agent_runtime import AgentRuntime
from device_agent.device_service import DeviceService, ServiceError
from device_agent.frames import FrameStore
from device_agent.streams import Streams
from device_agent.visual_context import VisualContext


class VisualContextTests(unittest.TestCase):
    def test_owned_frames_only_transient_multimodal_call_and_no_tools(self):
        frames = FrameStore()
        frame = frames.add("owner", "image/png", b"\x89PNG\r\n\x1a\nfixture")
        calls = []

        def model(messages, tools):
            calls.append(messages)
            self.assertEqual(tools, [])
            self.assertTrue(
                messages[1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
            )
            return {"content": "Synthetic fixture; no diagnosis"}

        vision = VisualContext(frames, model)
        context = vision.context("owner", [{"frameId": frame["id"]}])
        result = vision.inspect(context, {"question": "Describe this fixture", "count": 1})
        self.assertNotIn("data:image", json.dumps(result))
        self.assertFalse(result["rawFramesPersisted"])
        self.assertEqual(len(calls), 1)
        with self.assertRaises(ServiceError):
            vision.inspect(vision.context("other", [{"frameId": frame["id"]}]), {})
        for refs in [[], [{"frameId": frame["id"]}] * 4, [{"frameId": frame["id"]}] * 2]:
            with self.assertRaises(ServiceError):
                vision.context("owner", refs)
        with self.assertRaises(ServiceError):
            vision.inspect(context, {"count": 4})
        vision.clear(context)
        self.assertEqual(frames.latest("owner", 3), [])

    def test_model_cannot_propose_effects(self):
        frames = FrameStore()
        frame = frames.add("owner", "image/png", b"\x89PNG\r\n\x1a\nfixture")
        vision = VisualContext(
            frames, lambda *_: {"tool_calls": [{"function": {"name": "use_command"}}]}
        )
        with self.assertRaises(ServiceError):
            vision.inspect(vision.context("owner", [{"frameId": frame["id"]}]), {})

    def test_agent_tool_is_contextual_policy_filtered_and_frames_clear_on_success_or_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            service = DeviceService(Path(temp) / "db")
            try:
                service.create_product(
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
                service.register("p", {"id": "d"})
                frames = FrameStore()
                seen = []

                def model(messages, tools):
                    names = {item["function"]["name"] for item in tools}
                    seen.append(names)
                    if messages[-1]["role"] == "tool":
                        return {"content": "Fixture analyzed"}
                    if "inspect_visual_context" not in names:
                        return {"content": "No visual context"}
                    return {
                        "tool_calls": [
                            {
                                "id": "look",
                                "function": {"name": "inspect_visual_context", "arguments": "{}"},
                            }
                        ]
                    }

                agent = AgentRuntime(
                    service, model, lambda _: self.fail("Visual tool executed an effect")
                )
                agent.visual_context = VisualContext(frames, lambda *_: {"content": "Fixture only"})
                agent.capabilities.visual_context = agent.visual_context
                list(agent.turn("p", "d", "No image"))
                self.assertNotIn("inspect_visual_context", seen[0])
                streams = Streams(service, agent)
                for denied in [False, True]:
                    if denied:
                        service.set_product_policy("p", {"toolNames": []})
                    frame = frames.add("owner", "image/png", b"\x89PNG\r\n\x1a\nfixture")
                    context = agent.visual_context.context("owner", [{"frameId": frame["id"]}])
                    rid = streams.start(
                        {
                            "productId": "p",
                            "deviceId": "d",
                            "message": "Analyze supplied fixture",
                            "sessionId": "visual",
                        },
                        visual_context=context,
                    )
                    for _ in range(100):
                        if streams.read(rid, 0)[1] != "running":
                            break
                        time.sleep(0.01)
                    self.assertEqual(streams.read(rid, 0)[1], "failed" if denied else "completed")
                    self.assertEqual(frames.latest("owner", 3), [])
                    if not denied:
                        self.assertIn("inspect_visual_context", seen[-1])
                        self.assertNotIn("remember", seen[-1])
                        self.assertNotIn("use_command", seen[-1])
                self.assertTrue(streams.shutdown(2))
                for row in service.db.execute("SELECT body FROM agent_messages"):
                    self.assertNotIn("data:image", row[0])
            finally:
                service.db.close()

    def test_visual_conclusion_requires_successful_inspection(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        service.create_product(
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
        service.register("p", {"id": "d"})
        frames = FrameStore()
        frame = frames.add("owner", "image/png", b"\x89PNG\r\n\x1a\nfixture")
        agent = AgentRuntime(
            service,
            lambda *_: {"content": "Uninspected claim"},
            lambda *_: self.fail("Visual task executed an unverified effect"),
        )
        agent.visual_context = VisualContext(frames, lambda *_: {"content": "fixture"})
        agent.capabilities.visual_context = agent.visual_context
        context = agent.visual_context.context("owner", [{"frameId": frame["id"]}])
        with self.assertRaises(ServiceError) as caught:
            list(agent.turn("p", "d", "Describe uploaded image", visual_context=context))
        self.assertEqual(caught.exception.code, "VISUAL_EVIDENCE_UNAVAILABLE")
        self.assertEqual(service.db.execute("SELECT count(*) FROM agent_messages").fetchone()[0], 0)
