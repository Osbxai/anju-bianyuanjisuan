"""Independent MQTT edge/controller and virtual actuator nodes.
MQTT JSON application protocol; this is NOT MCP over MQTT.
"""

import argparse
import json
import os
import queue
import shutil
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import paho.mqtt.client as mqtt

from edge_ai import EdgeRiskModel
from edge_runtime import EdgeRuntime
from mqtt_workflow import MqttWorkflow
from observation_guard import ObservationGuard

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=["edge", "actuator", "replay"])
    parser.add_argument("--host", default=os.getenv("MQTT_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=1883)
    parser.add_argument("--node", default="virtual-home")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--sound", action="store_true", help="实际播放系统提示音；其他设备仍为虚拟")
    parser.add_argument("--response-timeout", type=float, default=20)
    parser.add_argument(
        "--capabilities",
        default="turn_on_light,speak,start_alarm,record_incident,local_fallback,followup_note,notify_caregiver",
    )
    args = parser.parse_args()
    if not args.node.replace("-", "").replace("_", "").isalnum():
        parser.error("node must contain only letters, numbers, hyphens or underscores")
    if not 1 <= args.response_timeout <= 3600:
        parser.error("response-timeout must be between 1 and 3600 seconds")
    db_path = args.db or ROOT / ".device_agent" / f"mqtt-{args.role}-{args.node}.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = EdgeRuntime(db_path)
    inbox = queue.Queue()
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"care-{args.role}-{args.node}-{uuid4().hex[:8]}",
    )
    if os.getenv("MQTT_USERNAME"):
        client.username_pw_set(os.environ["MQTT_USERNAME"], os.getenv("MQTT_PASSWORD"))
    caps = set(args.capabilities.split(","))
    presence_topic = f"care/nodes/{args.node}"
    if args.role == "actuator":
        client.will_set(
            presence_topic, json.dumps({"node": args.node, "online": False}), qos=1, retain=True
        )

    def connected(c, userdata, flags, reason, properties):
        if reason.is_failure:
            return
        subscriptions = {
            "edge": [
                "care/observations",
                "care/nodes/+",
                "care/receipts",
                "care/feedback",
                "care/help",
            ],
            "actuator": [f"care/commands/{args.node}"],
            "replay": [],
        }
        for topic in subscriptions[args.role]:
            c.subscribe(topic, qos=1)
        if args.role == "actuator":
            c.publish(
                presence_topic,
                json.dumps(
                    {
                        "node": args.node,
                        "online": True,
                        "tools": sorted(caps),
                        "virtual": True,
                        "seen_at": time.time(),
                    }
                ),
                qos=1,
                retain=True,
            )

    client.on_connect = connected
    client.on_message = lambda c, u, m: inbox.put((m.topic, m.payload))
    client.connect_async(args.host, args.port, keepalive=15)
    client.reconnect_delay_set(1, 10)
    client.loop_start()
    nodes = {}
    model = EdgeRiskModel.train() if args.role == "edge" else None
    workflow = (
        MqttWorkflow(store, ROOT / "knowledge/care_protocols.json", args.response_timeout)
        if args.role == "edge"
        else None
    )
    guard = ObservationGuard(store) if args.role == "edge" else None
    last_heartbeat = 0
    try:
        if args.role == "replay":
            # Same room and continuous evidence, rather than one incident per frame.
            session = uuid4().hex
            for index, fall in enumerate([0.02, 0.96, 0.96, 0.96, 0.02, 0.02, 0.02, 0.02]):
                obs = {
                    "event_id": f"{session}-{index}",
                    "room": "bedroom",
                    "input_source": "deterministic feature replay",
                    "observed_at": time.time(),
                    "fall_confidence": fall,
                    "still_seconds": 48 if fall > 0.7 else 0,
                    "smoke_confidence": 0,
                    "response_seconds": 0,
                    "night": False,
                    "motion_level": 0 if fall > 0.7 else 1,
                }
                with store.db:
                    store.emit("care/observations", obs)
                flush(store, client)
                time.sleep(1)
            deadline = time.monotonic() + 10
            while store.pending() and time.monotonic() < deadline:
                flush(store, client)
                time.sleep(0.2)
            if store.pending():
                raise RuntimeError(
                    "Broker unavailable: unsent observations preserved in SQLite; rerun to retry"
                )
            return
        while True:
            now = time.time()
            if args.role == "actuator" and now - last_heartbeat > 5:
                with store.db:
                    store.emit(
                        presence_topic,
                        {
                            "node": args.node,
                            "online": True,
                            "tools": sorted(caps),
                            "virtual": True,
                            "seen_at": now,
                        },
                    )
                last_heartbeat = now
            try:
                topic, raw = inbox.get(timeout=0.2)
                now = time.time()
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError("message must be an object")
                if topic.startswith("care/nodes/"):
                    nodes[topic.split("/")[-1]] = data
                elif topic == "care/observations" and guard.accept(data):
                    from observation_validation import validate_observation

                    # Camera-session resets only affect local pose tracking.
                    # Existing incidents require ordinary evidence/feedback to resolve.

                    if data.get("input_source") == "local pose inference":
                        from device_agent.vision.vision_input import infer_vision

                        inference = infer_vision(data)
                    else:
                        try:
                            validate_observation(data)
                            probability, level = model.predict(data)
                            risk_topic = (
                                "smoke"
                                if data["smoke_confidence"] >= 0.7
                                else "fall"
                                if data["fall_confidence"] >= 0.7
                                else "inactivity"
                                if level != "low"
                                else "normal"
                            )
                            inference = {
                                "topic": risk_topic,
                                "level": level,
                                "probability": probability,
                            }
                        except ValueError as exc:
                            inference = {
                                "topic": "observation_fault",
                                "level": "unknown",
                                "reason": str(exc),
                            }
                    event = store.observe(data, inference)
                    if event:
                        print(json.dumps(event, ensure_ascii=False), flush=True)
                    workflow.update(data, inference, event, nodes, now)
                elif topic == "care/help":
                    workflow.request_help(data, nodes, now)
                elif topic == "care/feedback":
                    workflow.feedback(data, nodes, now)
                elif topic.startswith("care/commands/"):
                    command_id = data["command_id"]
                    with store.db:
                        previous = store.db.execute(
                            "SELECT payload FROM receipts WHERE id=?", (command_id,)
                        ).fetchone()
                        if previous:
                            receipt = json.loads(previous[0])
                        else:
                            status = (
                                "ok"
                                if data["tool"] in caps and data["expires_at"] >= now
                                else "rejected"
                            )
                            actual_sound = False
                            if (
                                status == "ok"
                                and args.sound
                                and data["tool"] in ("speak", "start_alarm", "evacuation_prompt")
                            ):
                                player = shutil.which("afplay")
                                if os.name == "nt":
                                    import winsound

                                    winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                                    actual_sound = True
                                if player:
                                    try:
                                        subprocess.run(
                                            [player, "/System/Library/Sounds/Glass.aiff"],
                                            check=True,
                                            timeout=5,
                                        )
                                        actual_sound = True
                                    except (subprocess.SubprocessError, OSError):
                                        status = "failed"
                                elif not actual_sound:
                                    status = "failed"
                            receipt = {
                                "command_id": command_id,
                                "event_id": data["event_id"],
                                "tool": data["tool"],
                                "status": status,
                                "virtual_device": not actual_sound,
                                "actual_sound": actual_sound,
                                "node": args.node,
                            }
                            store.db.execute(
                                "INSERT INTO receipts VALUES(?,?)",
                                (command_id, json.dumps(receipt)),
                            )
                            print(json.dumps(receipt, ensure_ascii=False), flush=True)
                        store.emit("care/receipts", receipt)
                elif topic == "care/receipts":
                    workflow.receipt(data, nodes, now)
                    with store.db:
                        store.db.execute(
                            "INSERT OR REPLACE INTO receipts VALUES(?,?)",
                            (data["command_id"], json.dumps(data)),
                        )
                    print(json.dumps(data, ensure_ascii=False), flush=True)
            except queue.Empty:
                pass
            except (ValueError, KeyError, TypeError) as exc:
                print(f"Rejected message: {exc}", flush=True)
            if workflow:
                for fault in guard.expired():
                    inference = {
                        "topic": "observation_fault",
                        "level": "unknown",
                        "reason": "input stream stopped; not evidence of resident safety",
                    }
                    event = store.observe(fault, inference)
                    workflow.update(fault, inference, event, nodes)
                    if event:
                        print(json.dumps(event, ensure_ascii=False), flush=True)
                workflow.tick(nodes)
            flush(store, client)
    except KeyboardInterrupt:
        pass
    finally:
        client.disconnect()
        client.loop_stop()
        store.close()


def flush(store, client):
    if not client.is_connected():
        return
    for message_id, topic, payload in store.pending():
        info = client.publish(topic, payload, qos=1)
        try:
            info.wait_for_publish(timeout=2)
            if info.is_published():
                store.acknowledge(message_id)
        except (RuntimeError, ValueError):
            break


if __name__ == "__main__":
    main()
