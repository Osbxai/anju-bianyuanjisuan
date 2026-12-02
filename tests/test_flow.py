import unittest

from device_agent.automation import Automation
from device_agent.device_service import DeviceService, ServiceError


class FlowTest(unittest.TestCase):
    def setUp(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        self.engine = Automation(service, None)
        self.rule = {
            "id": "route",
            "name": "照护分流",
            "enabled": True,
            "trigger": {"kind": "device_event"},
            "flow": {
                "steps": [
                    {
                        "id": "risk",
                        "type": "decision",
                        "decision": {
                            "question": "选择复核方式",
                            "choices": {"observe": "继续观察", "review": "复核"},
                        },
                    },
                    {
                        "id": "manual",
                        "type": "action",
                        "action": {"type": "log_event", "message": "人工复核"},
                    },
                ],
                "edges": [
                    {"from": "trigger", "to": "risk"},
                    {"from": "risk", "sourcePort": "insufficient_evidence", "to": "manual"},
                ],
            },
        }

    def test_model_failure_abstains_and_duplicate_deliveries_reuse_run(self):
        self.engine.save(self.rule)
        event = {"id": "one", "kind": "device_event"}
        (run,) = self.engine.ingest(event)
        self.assertEqual(run["steps"][0]["result"]["port"], "insufficient_evidence")
        self.assertEqual(run["steps"][1]["result"]["message"], "人工复核")
        self.assertEqual(self.engine.ingest(event), [run])

    def test_cycle_is_rejected_before_persistence(self):
        self.rule["flow"]["edges"].append({"from": "manual", "to": "risk"})
        with self.assertRaises(ServiceError):
            self.engine.save(self.rule)
        self.assertEqual(self.engine.rules(), [])

    def test_agent_policy_filters_calls_and_preserves_receipts(self):
        from device_agent.agent_runtime import AgentRuntime

        service = self.engine.s
        service.create_product(
            {
                "id": "home",
                "deviceSpec": {
                    "name": "Lamp",
                    "description": "",
                    "commands": {"power": {"description": "Switch", "parameters": {}}},
                    "properties": {},
                    "events": {},
                },
            }
        )
        service.register("home", {"id": "one"})
        visible = []

        def model(messages, tools):
            visible.extend(item["function"]["name"] for item in tools)
            if messages[-1]["role"] == "tool":
                return {"content": "reviewed"}
            return {
                "tool_calls": [
                    {"id": name, "function": {"name": name, "arguments": args}}
                    for name, args in [
                        ("power", "{}"),
                        ("use_command", '{"id":"power","input":{}}'),
                        ("use_skill", '{"name":"care-review"}'),
                        ("log_event", '{"message":"test"}'),
                    ]
                ]
            }

        self.engine.agent = AgentRuntime(service, model, lambda _: self.fail("unexpected command"))
        self.rule["flow"] = {
            "steps": [
                {
                    "id": "audit",
                    "type": "agent",
                    "agent": {
                        "instruction": "review",
                        "allowedTools": ["inspect_device"],
                        "allowedActions": ["log_event"],
                        "allowedSkills": [],
                    },
                }
            ],
            "edges": [{"from": "trigger", "to": "audit"}],
        }
        self.engine.save(self.rule)
        (run,) = self.engine.ingest(
            {"id": "sample", "kind": "device_event", "productId": "home", "deviceId": "one"}
        )
        receipts = run["steps"][0]["result"]["receipts"]
        self.assertEqual([r["code"] for r in receipts[:3]], ["TOOL_NOT_ALLOWED"] * 3)
        self.assertEqual(receipts[-1]["message"], "test")
        self.assertEqual(set(visible), {"inspect_device", "log_event"})
        self.assertEqual(
            service.db.execute("SELECT count(*) FROM device_commands").fetchone()[0], 0
        )

    def test_event_template(self):
        from device_agent.flow import render_template

        result = render_template(
            "{{deviceId}} {{payload.count}} {{payload.absent}} {{private.token}}",
            {"deviceId": "room", "payload": {"count": 0}, "private": {"token": "secret"}},
        )
        self.assertEqual(result, "room 0  ")

    def test_switch_modes_and_join_arrival_semantics(self):
        from device_agent.automation import condition
        from device_agent.flow import steps, validate

        def graph(mode, join):
            return {
                "steps": [
                    {
                        "id": "switch",
                        "type": "switch",
                        "mode": mode,
                        "cases": [{"port": "a", "conditions": []}, {"port": "b", "conditions": []}],
                    },
                    {"id": "a", "type": "action", "action": {"type": "log_event", "message": "A"}},
                    {"id": "b", "type": "action", "action": {"type": "log_event", "message": "B"}},
                    {"id": "merge", "type": "join", "mode": join},
                    {"id": "end", "type": "end"},
                ],
                "edges": [
                    {"from": "trigger", "to": "switch"},
                    {"from": "switch", "sourcePort": "a", "to": "a"},
                    {"from": "switch", "sourcePort": "b", "to": "b"},
                    {"from": "a", "to": "merge"},
                    {"from": "b", "to": "merge"},
                    {"from": "merge", "to": "end"},
                ],
            }

        expected = {
            ("firstMatch", "all"): ["switch", "a"],
            ("firstMatch", "any"): ["switch", "a", "merge", "end"],
            ("allMatches", "all"): ["switch", "a", "b", "merge", "end"],
            ("allMatches", "any"): ["switch", "a", "b", "merge", "end"],
        }
        for modes, ids in expected.items():
            flow = graph(*modes)
            validate(flow)
            self.assertEqual(
                [evidence["nodeId"] for _, evidence in steps(flow, {}, condition, None)], ids
            )

    def test_all_graph_invariants_are_checked_before_save(self):
        import copy

        from device_agent.flow import validate

        base = {
            "steps": [{"id": "end", "type": "end"}],
            "edges": [{"from": "trigger", "to": "end"}],
        }
        variants = []
        reserved = copy.deepcopy(base)
        reserved["steps"][0]["id"] = "trigger"
        variants.append(reserved)
        duplicate = copy.deepcopy(base)
        duplicate["steps"].append({"id": "end", "type": "end"})
        variants.append(duplicate)
        no_entry = copy.deepcopy(base)
        no_entry["edges"] = []
        variants.append(no_entry)
        unknown = copy.deepcopy(base)
        unknown["edges"][0]["to"] = "missing"
        variants.append(unknown)
        port = copy.deepcopy(base)
        port["edges"][0]["sourcePort"] = "bad"
        variants.append(port)
        for invalid in variants:
            with self.assertRaises(ServiceError):
                validate(invalid)
