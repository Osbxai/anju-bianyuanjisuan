import unittest

from device_agent.device_contract import ContractError, tool_schemas, validate_spec


class SpecTests(unittest.TestCase):
    def spec(self):
        return {
            "name": "light",
            "description": "test",
            "commands": {},
            "properties": {},
            "events": {},
        }

    def test_old_alias(self):
        s = self.spec()
        s["telemetry"] = s.pop("properties")
        self.assertIn("properties", validate_spec(s))

    def test_bool_enum_rejected(self):
        s = self.spec()
        s["properties"]["power"] = {"type": "bool", "description": "", "enum": ["on"]}
        with self.assertRaises(ContractError):
            validate_spec(s)

    def test_defaults_checked(self):
        s = self.spec()
        s["properties"]["level"] = {
            "type": "int",
            "description": "",
            "enum": [1, 2],
            "defaultValue": 3,
        }
        with self.assertRaises(ContractError):
            validate_spec(s)

    def test_dynamic_tools(self):
        s = self.spec()
        s["commands"]["set_light"] = {
            "description": "Set light",
            "parameters": {"on": {"type": "bool", "description": "Power", "required": True}},
        }
        tools = tool_schemas(s)
        self.assertEqual(tools[0]["schema"]["required"], ["on"])
        self.assertFalse(tools[0]["schema"]["additionalProperties"])

    def test_all_seven_types_and_three_event_kinds_round_trip(self):
        values = {
            "string": "care",
            "int": 2,
            "float": 2.5,
            "bool": True,
            "enum": "on",
            "json": {"source": "fixture"},
            "array": [1, "two"],
        }
        spec = self.spec()
        for kind, value in values.items():
            definition = {"type": kind, "description": kind, "defaultValue": value}
            if kind == "enum":
                definition["enum"] = ["on", "off"]
            spec["properties"][kind] = definition
        for kind in ["info", "alert", "error"]:
            spec["events"][kind] = {
                "description": kind,
                "eventType": kind,
                "outputData": {
                    "message": {"type": "string", "description": "Message", "required": True}
                },
            }
        self.assertEqual(validate_spec(spec), spec)
