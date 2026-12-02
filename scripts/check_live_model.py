"""Run an opt-in live model check against a disposable simulated lamp."""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_agent.agent_runtime import AgentRuntime
from device_agent.device_service import DeviceService


def main():
    service = DeviceService(":memory:")
    try:
        service.create_product(
            {
                "id": "care-lamp",
                "deviceSpec": {
                    "name": "验收灯",
                    "description": "虚拟照护灯",
                    "commands": {
                        "set_light": {
                            "description": "设置灯状态",
                            "parameters": {
                                "on": {"type": "bool", "description": "开启", "required": True}
                            },
                        }
                    },
                    "properties": {},
                    "events": {},
                },
            }
        )
        service.register("care-lamp", {"id": "test-room"})

        def execute(command):
            return {
                "requestId": command["requestId"],
                "code": 0,
                "state": command["input"],
                "virtual": True,
            }

        agent = AgentRuntime(service, execute=execute)
        events = list(
            agent.turn(
                "care-lamp",
                "test-room",
                "请调用 set_light 打开虚拟照护灯。拿到执行回执后说明结果。",
                allowed_tools={"set_light"},
            )
        )
        receipts = [e["result"] for e in events if e["type"] == "tool_result"]
        if not (
            events[-1]["type"] == "complete"
            and receipts
            and receipts[-1]["status"] == "succeeded"
            and service.inspect("care-lamp", "test-room")["state"].get("on") is True
        ):
            raise RuntimeError("Live tool loop did not complete")
        print(
            json.dumps(
                {
                    "verifiedAt": datetime.now(timezone.utc).isoformat(),
                    "modelRunId": events[-1]["runId"],
                    "usage": agent.usage.summary(),
                    "receipts": receipts,
                    "answer": events[-1]["content"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        service.db.close()


if __name__ == "__main__":
    main()
