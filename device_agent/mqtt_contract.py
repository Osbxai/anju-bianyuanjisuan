"""Guide-compatible MQTT topic contracts, independent of transport and storage."""

import re

TOPICS = {
    "productIn": "device-agent/{productId}/in",
    "productOut": "device-agent/{productId}/out",
    "deviceIn": "device-agent/{productId}/device/{deviceId}/in",
    "deviceOut": "device-agent/{productId}/device/{deviceId}/out",
    "deviceCommands": "device-agent/{productId}/device/{deviceId}/commands",
    "deviceResponses": "device-agent/{productId}/device/{deviceId}/responses",
    "deviceTelemetry": "v1/{productId}/{deviceId}/telemetry",
    "deviceEvent": "v1/{productId}/{deviceId}/event",
    "deviceNtpRequest": "device-agent/{productId}/device/{deviceId}/ntp/request",
    "deviceNtpResponse": "device-agent/{productId}/device/{deviceId}/ntp/response",
}
PLACEHOLDER = re.compile(r"{([A-Za-z0-9_]+)}")


def segment(value, key):
    if key == "productId" and value == "":
        return "_"
    if not isinstance(value, str) or not value.strip() or any(char in value for char in "/+#\0"):
        raise ValueError("Invalid MQTT topic segment: " + key)
    return value.strip()


def render_topic(template, values):
    return PLACEHOLDER.sub(
        lambda match: segment(values.get(match[1]), match[1]), template.strip("/")
    )


def match_topic(template, topic):
    expected, actual = template.strip("/").split("/"), topic.split("/")
    if len(expected) != len(actual):
        return None
    result = {}
    for pattern, value in zip(expected, actual):
        match = PLACEHOLDER.fullmatch(pattern)
        if match:
            try:
                segment(value, match[1])
            except ValueError:
                return None
            if match[1] in result and result[match[1]] != value:
                return None
            result[match[1]] = value
        elif pattern != value:
            return None
    return result


def wildcard_topic(template):
    return PLACEHOLDER.sub("+", template.strip("/"))
