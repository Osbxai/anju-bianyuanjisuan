"""Inspectable knowledge-driven policy engine (not an LLM planner)."""

ALLOWED = {
    "record_incident",
    "start_alarm",
    "evacuation_prompt",
    "notify_caregiver",
    "turn_on_light",
    "speak",
    "followup_note",
    "local_fallback",
}


def make_plan(observation, inference, knowledge, response):
    entries = [e for e in knowledge["entries"] if e["topic"] == inference["topic"]]
    if len(entries) != 1:
        raise ValueError("expected exactly one applicable protocol")
    entry = entries[0]
    workflow = entry["workflow"]
    if workflow == "observation_fault":
        branch = "observation_unavailable"
    elif workflow == "record_only":
        branch = "normal_archive"
    elif workflow == "immediate_alert":
        branch = "smoke_alert"
    elif workflow == "verify_response":
        if response == "pending":
            branch = "await_response"
        elif response == "safe":
            branch = "persistent_risk" if inference["level"] != "low" else "acknowledged_followup"
        elif response == "unavailable":
            branch = "response_unavailable"
        elif response == "none":
            branch = "escalate"
        else:
            raise ValueError("invalid response")
    else:
        raise ValueError("unsupported workflow")
    tools = knowledge["action_policies"][branch]
    if not tools or not set(tools).issubset(ALLOWED):
        raise ValueError("invalid action policy")
    return {
        "branch": branch,
        "knowledge_id": entry["id"],
        "version": knowledge["version"],
        "explanation": {
            "risk": inference["level"],
            "topic": inference["topic"],
            "response": response,
            "workflow": workflow,
            "observation_revision": observation.get("revision", 0),
        },
        "actions": [{"tool": t, "event_id": observation["event_id"]} for t in tools],
    }


def recovery_plan(receipt, knowledge):
    if receipt["status"] != "failed":
        raise ValueError("recovery requires a failed receipt")
    tools = knowledge["failure_policies"].get(receipt["tool"])
    if not tools or not set(tools).issubset(ALLOWED) or receipt["tool"] in tools:
        raise ValueError("missing or cyclic recovery policy")
    return {
        "branch": "device_failure_recovery",
        "failed_tool": receipt["tool"],
        "version": knowledge["version"],
        "actions": [{"tool": t, "event_id": receipt["event_id"]} for t in tools],
    }
