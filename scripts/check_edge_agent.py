"""Verify the software KubeEdge node, live model and correlated MQTT actuator receipt.

The test uses crictl inside the classroom's Docker edge node because this cluster
does not expose kubectl port-forward to edge Pods. Model credentials stay on the Mac.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_agent.agent_runtime import AgentRuntime
from device_agent.automation import Automation
from device_agent.device_service import DeviceService

DISPATCH = """
import json,sys,time,threading
import paho.mqtt.client as mqtt
command=json.load(sys.stdin)
receipt={}
ready=threading.Event()
complete=threading.Event()
client=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
def subscribe(c,u,f,r,p):
    c.subscribe('care/receipts',qos=1)
def received(c,u,msg):
    row=json.loads(msg.payload)
    if all(row.get(k)==command[k] for k in ('event_id','command_id','tool')) and row.get('node')=='edge-actuator':
        receipt.update(row)
        complete.set()
client.on_connect=subscribe
client.on_subscribe=lambda *args:ready.set()
client.on_message=received
client.connect('localhost',1883)
client.loop_start()
try:
    if not ready.wait(5):raise TimeoutError('subscribe')
    client.publish('care/commands/edge-actuator',json.dumps(command),qos=1).wait_for_publish(3)
    if not complete.wait(8):raise TimeoutError('receipt')
    print(json.dumps(receipt))
finally:
    client.disconnect()
    client.loop_stop()
"""


def run(*args, payload=None):
    return subprocess.run(
        args, input=payload, capture_output=True, text=True, check=True, timeout=45
    ).stdout


def main():
    pods = json.loads(
        run("kubectl", "get", "pods", "-n", "eldercare-course", "-l", "app=edge-care", "-o", "json")
    )
    pod = next(
        p
        for p in pods["items"]
        if p["status"]["phase"] == "Running"
        and all(c["ready"] for c in p["status"]["containerStatuses"])
    )
    cid = next(
        c["containerID"].split("//")[1]
        for c in pod["status"]["containerStatuses"]
        if c["name"] == "inference"
    )
    runtime = ["docker", "exec", "-i", os.getenv("EDGE_DOCKER_NODE", "KubeEdge_edge"), "crictl"]

    def events():
        return [
            json.loads(line)
            for line in run(*runtime, "logs", cid).splitlines()
            if line.startswith("{")
        ]

    prior = {row["event_id"] for row in events() if "event_id" in row}
    run(
        *runtime,
        "exec",
        cid,
        "python",
        "mqtt_edge.py",
        "replay",
        "--node",
        "course-acceptance",
        "--db",
        "/tmp/course-acceptance.sqlite",
    )
    opened = next(
        row
        for row in reversed(events())
        if row.get("transition") == "opened"
        and row["event_id"] not in prior
        and row["input_source"] == "deterministic feature replay"
    )
    db = DeviceService(":memory:")
    try:
        db.create_product(
            {
                "id": "lamp",
                "deviceSpec": {
                    "name": "照护灯",
                    "description": "KubeEdge 虚拟执行器",
                    "commands": {"turn_on_light": {"description": "开启照明", "parameters": {}}},
                    "properties": {},
                    "events": {},
                },
            }
        )
        db.register("lamp", {"id": "edge-actuator"})

        def execute(c):
            command = {
                "event_id": opened["event_id"],
                "command_id": c["requestId"],
                "tool": c["action"],
                "expires_at": time.time() + 10,
            }
            receipt = json.loads(
                run(
                    *runtime,
                    "exec",
                    "-i",
                    cid,
                    "python",
                    "-c",
                    DISPATCH,
                    payload=json.dumps(command),
                )
            )
            return {
                "requestId": receipt["command_id"],
                "code": 0 if receipt["status"] == "ok" else 1,
                "receipt": receipt,
            }

        agent = AgentRuntime(db, execute=execute)
        flow = Automation(db, execute, agent)
        flow.save(
            {
                "id": "edge-test",
                "name": "边缘照明验收",
                "enabled": True,
                "trigger": {"kind": "device_event", "eventName": "opened"},
                "flow": {
                    "steps": [
                        {
                            "id": "act",
                            "type": "agent",
                            "agent": {
                                "instruction": "照护演示：调用 use_command 执行 turn_on_light，依据回执汇报。",
                                "allowedActions": ["use_command"],
                            },
                        }
                    ],
                    "edges": [{"from": "trigger", "to": "act"}],
                },
            }
        )
        (result,) = flow.ingest(
            {
                "id": opened["observation_id"],
                "kind": "device_event",
                "eventName": "opened",
                "productId": "lamp",
                "deviceId": "edge-actuator",
                "payload": opened["inference"],
            }
        )
        step = result["steps"][0]["result"]
        if not any(
            r.get("status") == "succeeded"
            and r["result"]["receipt"]["event_id"] == opened["event_id"]
            for r in step.get("receipts", [])
        ):
            raise RuntimeError("No matching successful edge receipt")
        print(
            json.dumps(
                {
                    "node": pod["spec"]["nodeName"],
                    "pod": pod["metadata"]["name"],
                    "input": opened,
                    "workflow": result,
                    "usage": agent.usage.summary(),
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    finally:
        db.db.close()


if __name__ == "__main__":
    main()
