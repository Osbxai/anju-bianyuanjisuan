"""Explicit provider capabilities; commercial integrations are course-excluded stubs."""

import copy

from device_agent.device_service import ServiceError

_MANIFESTS = {
    "default": {
        "id": "default",
        "name": "Course MQTT / local virtual devices",
        "modelBuilder": "device-agent-default",
        "modelDiffStrategy": "device-spec",
        "deviceRemovalMode": "keep",
        "supportsExistingDeviceFirstReport": True,
        "capabilities": {
            "devices": True,
            "commands": True,
            "telemetry": True,
            "deviceSdk": True,
            "jobs": True,
            "jobMode": "approved-model-command-sequence",
            "physicalExecutionVerified": False,
        },
    },
    "fleets": {
        "id": "fleets",
        "name": "EMQX Fleets (not configured)",
        "modelBuilder": "target-device-spec",
        "modelDiffStrategy": "json",
        "deviceRemovalMode": "keep",
        "supportsExistingDeviceFirstReport": False,
        "capabilities": {
            "devices": False,
            "commands": False,
            "telemetry": False,
            "deviceSdk": False,
            "jobs": False,
            "physicalExecutionVerified": False,
        },
    },
    "thingsneural": {
        "id": "thingsneural",
        "name": "ThingsNeural (not configured)",
        "modelBuilder": "thingsneural-tsl",
        "modelDiffStrategy": "json",
        "deviceRemovalMode": "keep",
        "supportsExistingDeviceFirstReport": False,
        "capabilities": {
            "devices": False,
            "commands": False,
            "telemetry": False,
            "deviceSdk": False,
            "jobs": False,
            "physicalExecutionVerified": False,
        },
    },
}


def manifest(provider=None):
    provider = provider or "default"
    if provider not in _MANIFESTS:
        raise ServiceError("UNKNOWN_PROVIDER", "Unsupported IoT provider")
    return copy.deepcopy(_MANIFESTS[provider])


def manifests():
    return [manifest(name) for name in _MANIFESTS]


def require(provider, capability):
    result = manifest(provider)
    if result["capabilities"].get(capability) is not True:
        raise ServiceError(
            "UNSUPPORTED_CAPABILITY", provider + " does not support " + capability, 501
        )
    return result
