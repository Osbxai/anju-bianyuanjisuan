"""Send explicit resident feedback for one incident; no simulated response."""

import argparse
import json
import os
import time

import paho.mqtt.client as mqtt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event_id", help="edge 输出 await_response 中的 event_id")
    parser.add_argument("response", choices=["safe", "help"])
    parser.add_argument("--host", default=os.getenv("MQTT_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=1883)
    args = parser.parse_args()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if os.getenv("MQTT_USERNAME"):
        client.username_pw_set(os.environ["MQTT_USERNAME"], os.getenv("MQTT_PASSWORD"))
    client.connect(args.host, args.port)
    client.loop_start()
    try:
        deadline = time.monotonic() + 5
        while not client.is_connected() and time.monotonic() < deadline:
            time.sleep(0.05)
        if not client.is_connected():
            raise RuntimeError("Broker connection timed out")
        result = client.publish(
            "care/feedback",
            json.dumps(
                {
                    "event_id": args.event_id,
                    "response": args.response,
                    "source": "explicit CLI input",
                }
            ),
            qos=1,
        )
        result.wait_for_publish(timeout=5)
        if not result.is_published():
            raise RuntimeError("Feedback not acknowledged by Broker")
        print("反馈已送达 Broker；请在 edge 输出确认业务是否接受，过期事件会拒绝。")
    finally:
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    main()
