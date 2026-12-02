"""Administrator-installed local tools. Never load from upload or skill directories."""

import importlib.util
import json
import re
from pathlib import Path

from device_agent.device_service import ServiceError


def validate_input(value, schema, path="$"):
    kind = schema.get("type")
    checks = {
        "object": lambda: isinstance(value, dict),
        "array": lambda: isinstance(value, list),
        "string": lambda: isinstance(value, str),
        "integer": lambda: type(value) is int,
        "number": lambda: type(value) in (int, float),
        "boolean": lambda: type(value) is bool,
        "null": lambda: value is None,
    }
    if kind not in checks or not checks[kind]():
        raise ServiceError("INVALID_TOOL_ARGUMENTS", path + ": expected " + str(kind))
    if "enum" in schema and not any(
        type(value) is type(item) and value == item for item in schema["enum"]
    ):
        raise ServiceError("INVALID_TOOL_ARGUMENTS", path + ": invalid enum")
    if kind == "object":
        properties = schema.get("properties", {})
        if not set(schema.get("required", [])) <= set(value):
            raise ServiceError("INVALID_TOOL_ARGUMENTS", path + ": missing required field")
        if schema.get("additionalProperties", False) is False and set(value) - set(properties):
            raise ServiceError("INVALID_TOOL_ARGUMENTS", path + ": unknown field")
        for key, item in value.items():
            if key in properties:
                validate_input(item, properties[key], path + "." + key)
    if kind == "array":
        if len(value) > schema.get("maxItems", 100):
            raise ServiceError("INVALID_TOOL_ARGUMENTS", path + ": too many items")
        for index, item in enumerate(value):
            validate_input(item, schema.get("items", {}), path + "." + str(index))
    if kind == "string" and len(value) > schema.get("maxLength", 8000):
        raise ServiceError("INVALID_TOOL_ARGUMENTS", path + ": too long")
    if kind in ("number", "integer"):
        import math

        if (
            not math.isfinite(value)
            or value < schema.get("minimum", -float("inf"))
            or value > schema.get("maximum", float("inf"))
        ):
            raise ServiceError("INVALID_TOOL_ARGUMENTS", path + ": outside range")


def load_extensions(directory, reserved):
    directory = Path(directory)
    result = {}
    names = set(reserved)
    for path in sorted(directory.glob("*.py")):
        try:
            if path.is_symlink() or not path.resolve().is_relative_to(directory.resolve()):
                raise ValueError("Extension outside trusted directory")
            module_spec = importlib.util.spec_from_file_location(
                "eldercare_extension_" + path.stem, path
            )
            module = importlib.util.module_from_spec(module_spec)
            module_spec.loader.exec_module(module)
            definition = module.TOOL
            name = definition["name"]
            schema = definition["parameters"]
            if not isinstance(name, str) or not re.fullmatch("[a-z][a-z0-9_]{0,63}", name):
                raise ValueError("Invalid tool name")
            if name in names:
                raise ValueError("Tool name conflict: " + name)
            if (
                not isinstance(definition.get("description"), str)
                or not definition["description"].strip()
                or not callable(module.execute)
            ):
                raise ValueError("Description and execute required")
            if (
                not isinstance(schema, dict)
                or schema.get("type") != "object"
                or not isinstance(schema.get("properties"), dict)
                or schema.get("additionalProperties") is not False
            ):
                raise ValueError("Strict object schema required")
            json.dumps(schema, allow_nan=False)
            names.add(name)
            result[name] = {
                "definition": {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": definition["description"],
                        "parameters": schema,
                    },
                },
                "execute": module.execute,
            }
        except Exception as exc:
            raise ServiceError("INVALID_TOOL_EXTENSION", str(path) + ": " + str(exc)) from exc
    return result
