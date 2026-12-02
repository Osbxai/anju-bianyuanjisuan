"""Guide chapter 2: DeviceSpec normalization and dynamic tool schemas."""

import copy
import math

TYPES = {
    "string": "string",
    "int": "integer",
    "float": "number",
    "bool": "boolean",
    "enum": "string",
    "json": None,
    "array": "array",
}


class ContractError(ValueError):
    code = "INVALID_DEVICE_SPEC"

    def __init__(self, path, message):
        self.path = path
        super().__init__(f"{path}: {message}")


def matches(kind, value):
    if kind in ("string", "enum"):
        return isinstance(value, str)
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "int":
        return type(value) is int
    if kind == "float":
        return type(value) in (int, float) and math.isfinite(value)
    if kind == "array":
        return isinstance(value, list)
    if kind == "json":
        return value is None or isinstance(value, (str, int, float, bool, list, dict))
    return False


def field(value, path, parameter=False):
    if not isinstance(value, dict) or value.get("type") not in TYPES:
        raise ContractError(path + ".type", "unsupported type")
    if not isinstance(value.get("description"), str):
        raise ContractError(path + ".description", "string required")
    if parameter and type(value.get("required")) is not bool:
        raise ContractError(path + ".required", "boolean required")
    kind = value["type"]
    choices = value.get("enum")
    if "enum" in value:
        if (
            kind not in ("string", "int", "float", "enum")
            or not isinstance(choices, list)
            or not choices
        ):
            raise ContractError(path + ".enum", "nonempty compatible enumeration required")
        if any(not matches(kind, x) for x in choices):
            raise ContractError(path + ".enum", "incompatible enumeration member")
    if "defaultValue" in value:
        default = value["defaultValue"]
        if not matches(kind, default) or (choices is not None and default not in choices):
            raise ContractError(path + ".defaultValue", "incompatible default")


def validate_spec(value):
    if not isinstance(value, dict):
        raise ContractError("$", "object required")
    spec = copy.deepcopy(value)
    if "telemetry" in spec:
        if "properties" in spec and spec["properties"] != spec["telemetry"]:
            raise ContractError("properties", "conflicting telemetry alias")
        spec["properties"] = spec.pop("telemetry")
    for key in ("name", "description"):
        if not isinstance(spec.get(key), str) or (key == "name" and not spec[key].strip()):
            raise ContractError(key, "string required")
    for group in ("commands", "properties", "events"):
        if not isinstance(spec.get(group), dict):
            raise ContractError(group, "object required")
    for name, f in spec["properties"].items():
        field(f, "properties." + name)
    for name, command in spec["commands"].items():
        path = "commands." + name
        if (
            not isinstance(command, dict)
            or not isinstance(command.get("description"), str)
            or not isinstance(command.get("parameters"), dict)
        ):
            raise ContractError(path, "description and parameters required")
        for key, f in command["parameters"].items():
            field(f, path + ".parameters." + key, True)
    for name, event in spec["events"].items():
        path = "events." + name
        if (
            not isinstance(event, dict)
            or event.get("eventType") not in ("info", "alert", "error")
            or not isinstance(event.get("description"), str)
            or not isinstance(event.get("outputData"), dict)
        ):
            raise ContractError(path, "invalid event definition")
        for key, f in event["outputData"].items():
            field(f, path + ".outputData." + key, True)
    jobs = spec.get("jobs", {})
    if not isinstance(jobs, dict) or len(jobs) > 20:
        raise ContractError("jobs", "expected at most 20 declared jobs")
    for name, job in jobs.items():
        if (
            not isinstance(name, str)
            or not name
            or not isinstance(job, dict)
            or set(job) != {"description", "steps"}
            or not isinstance(job["description"], str)
            or not isinstance(job["steps"], list)
            or not 1 <= len(job["steps"]) <= 8
        ):
            raise ContractError("jobs." + str(name), "description and 1..8 command steps required")
        for index, step in enumerate(job["steps"]):
            if (
                not isinstance(step, dict)
                or set(step) != {"id", "input"}
                or not isinstance(step.get("id"), str)
                or step["id"] not in spec["commands"]
            ):
                raise ContractError(
                    "jobs." + name + ".steps." + str(index), "declared command required"
                )
            fields = spec["commands"][step["id"]]["parameters"]
            inputs = step["input"]
            if not isinstance(inputs, dict) or set(inputs) - set(fields):
                raise ContractError("jobs." + name, "unknown command parameters")
            for key, field_spec in fields.items():
                if key not in inputs:
                    if field_spec["required"]:
                        raise ContractError("jobs." + name, "missing parameter " + key)
                elif not matches(field_spec["type"], inputs[key]) or (
                    "enum" in field_spec and inputs[key] not in field_spec["enum"]
                ):
                    raise ContractError("jobs." + name, "invalid parameter " + key)
    return spec


def tool_schemas(spec):
    spec = validate_spec(spec)
    tools = []
    for name, command in spec["commands"].items():
        properties = {}
        required = []
        for key, f in command["parameters"].items():
            schema = {"description": f["description"]}
            if TYPES[f["type"]]:
                schema["type"] = TYPES[f["type"]]
            if f["type"] == "array":
                schema["items"] = {}
            if "enum" in f:
                schema["enum"] = f["enum"]
            properties[key] = schema
            if f["required"]:
                required.append(key)
        tools.append(
            {
                "name": name,
                "description": command["description"],
                "schema": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
                "execution": "effect",
                "approval": "none",
            }
        )
    return tools
