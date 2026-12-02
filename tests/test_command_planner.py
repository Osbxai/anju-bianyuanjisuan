import json
import unittest

from device_agent.command_planner import CommandPlanner
from device_agent.device_service import DeviceService, ServiceError


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.service = DeviceService(":memory:")
        self.addCleanup(self.service.db.close)
        self.service.create_product(
            {
                "id": "p",
                "deviceSpec": {
                    "name": "Lamp",
                    "description": "",
                    "commands": {
                        key: {"description": key, "parameters": {}} for key in ["on", "off"]
                    },
                    "properties": {},
                    "events": {},
                },
            }
        )
        self.service.register("p", {"id": "d"})

    def model(self, probabilities):
        return lambda *args: {
            "tool_calls": [
                {
                    "function": {
                        "name": "choose_command",
                        "arguments": json.dumps(
                            {
                                "choice": "on",
                                "input": {},
                                "confidence": 1,
                                "probabilities": probabilities,
                            }
                        ),
                    }
                }
            ]
        }

    def test_loop_is_stopped_before_second_effect(self):
        effects = []

        def execute(command):
            effects.append(command)
            return {"requestId": command["requestId"], "code": 0}

        planner = CommandPlanner(
            self.service, self.model({"on": 1, "off": 0, "insufficient_evidence": 0}), execute
        )
        result = planner.run("p", "d", "turn on")
        self.assertEqual(result["status"], "loop_prevented")
        self.assertEqual(len(effects), 1)

    def test_missing_probability_is_rejected_before_any_command_is_written(self):
        planner = CommandPlanner(
            self.service,
            self.model({"on": 1}),
            lambda command: self.fail("Executed invalid decision"),
        )
        with self.assertRaises(ServiceError):
            planner.run("p", "d", "turn on")
        self.assertEqual(
            self.service.db.execute("SELECT count(*) FROM device_commands").fetchone()[0], 0
        )

    def test_permission_filtered_candidates_cannot_execute_forbidden_command(self):
        planner = CommandPlanner(
            self.service,
            self.model({"on": 1, "off": 0, "insufficient_evidence": 0}),
            lambda command: self.fail("Forbidden effect"),
            allowed_commands=set(),
        )
        with self.assertRaises(ServiceError) as error:
            planner.run("p", "d", "turn on")
        self.assertEqual(error.exception.code, "COMMAND_VALIDATION_FAILED")
        self.assertEqual(
            self.service.db.execute("SELECT count(*) FROM device_commands").fetchone()[0], 0
        )

    def test_unconfigured_model_returns_503_without_steps(self):
        from unittest.mock import patch

        from device_agent.agent_runtime import CompatibleModel

        with (
            patch.dict("os.environ", {}, clear=True),
            patch("device_agent.agent_runtime.load_local_env"),
        ):
            planner = CommandPlanner(
                self.service, CompatibleModel(), lambda _: self.fail("Unexpected effect")
            )
            with self.assertRaises(ServiceError) as error:
                planner.run("p", "d", "inspect")
        self.assertEqual(error.exception.status, 503)
        self.assertEqual(error.exception.steps, [])

    def test_abstention_and_candidate_count_boundaries(self):
        answer = {
            "tool_calls": [
                {
                    "function": {
                        "name": "choose_command",
                        "arguments": json.dumps(
                            {
                                "choice": "insufficient_evidence",
                                "input": {},
                                "confidence": 1,
                                "probabilities": {"on": 0, "off": 0, "insufficient_evidence": 1},
                            }
                        ),
                    }
                }
            ]
        }
        planner = CommandPlanner(
            self.service, lambda *_: answer, lambda _: self.fail("Unexpected effect")
        )
        self.assertEqual(
            planner.run("p", "d", "inspect"),
            {
                "status": "abstained",
                "steps": [],
                "decision": json.loads(answer["tool_calls"][0]["function"]["arguments"]),
            },
        )
        for count in (1, 20):
            self.service.update_product(
                "p",
                {
                    "deviceSpec": {
                        "name": "p",
                        "description": "",
                        "commands": {
                            str(index): {"description": "command", "parameters": {}}
                            for index in range(count)
                        },
                        "properties": {},
                        "events": {},
                    }
                },
            )
            with self.assertRaises(ServiceError) as error:
                planner.run("p", "d", "inspect")
            self.assertEqual(error.exception.code, "COMMAND_VALIDATION_FAILED")
            self.assertEqual(error.exception.status, 400)

    def test_missing_parameter_error_names_the_field(self):
        self.service.update_product(
            "p",
            {
                "deviceSpec": {
                    "name": "p",
                    "description": "",
                    "commands": {
                        "on": {
                            "description": "On",
                            "parameters": {
                                "level": {"type": "int", "description": "Level", "required": True}
                            },
                        },
                        "off": {"description": "Off", "parameters": {}},
                    },
                    "properties": {},
                    "events": {},
                }
            },
        )
        planner = CommandPlanner(
            self.service,
            self.model({"on": 1, "off": 0, "insufficient_evidence": 0}),
            lambda _: self.fail("Unexpected effect"),
        )
        with self.assertRaisesRegex(ServiceError, "level") as error:
            planner.run("p", "d", "on")
        self.assertEqual(error.exception.steps, [])
