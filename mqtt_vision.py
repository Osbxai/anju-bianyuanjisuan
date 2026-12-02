"""Publish actual local CPU pose observations to MQTT; never falls back to replay."""

import argparse
import os
import time
from pathlib import Path
from uuid import uuid4

import paho.mqtt.client as mqtt

from edge_runtime import EdgeRuntime
from mqtt_edge import flush


def run_source(source, store, client, room, interval, session=None):
    session = session or uuid4().hex
    count = 0
    try:
        while True:
            observation = source.next()
            if observation.get("end_of_stream"):
                break
            count += 1
            observation.update(
                event_id=f"{session}-{count}",
                room=room,
                observed_at=time.time(),
                source_session=session,
            )
            with store.db:
                store.emit("care/observations", observation)
            flush(store, client)
            if interval:
                time.sleep(interval)
    finally:
        source.iterator.close()
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--camera", type=int)
    inputs.add_argument("--video", type=Path)
    parser.add_argument("--pose-model", type=Path, required=True)
    parser.add_argument(
        "--preview", action="store_true", help="显示本机摄像头窗口，按 Q 结束；画面不上传"
    )
    parser.add_argument("--room", default="bedroom")
    parser.add_argument("--max-frames", type=int, default=10000)
    parser.add_argument(
        "--interval",
        type=float,
        default=0.2,
        help="观测之间的额外等待秒数；视频不是按原始时间轴回放",
    )
    parser.add_argument("--host", default=os.getenv("MQTT_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=1883)
    parser.add_argument("--db", type=Path, default=Path(".device_agent/mqtt-vision.sqlite"))
    args = parser.parse_args()
    if not 0 <= args.interval <= 60 or args.max_frames < 1:
        parser.error("invalid interval/max-frames")
    if not args.pose_model.is_file() or (args.video and not args.video.is_file()):
        parser.error("模型和视频必须是已有文件")
    from device_agent.vision.vision_input import VisionSource

    source = VisionSource(
        args.camera if args.camera is not None else str(args.video.resolve()),
        args.pose_model,
        args.max_frames,
    )
    source.preview = args.preview
    args.db.parent.mkdir(parents=True, exist_ok=True)
    store = EdgeRuntime(args.db)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"vision-{uuid4().hex[:12]}")
    if os.getenv("MQTT_USERNAME"):
        client.username_pw_set(os.environ["MQTT_USERNAME"], os.getenv("MQTT_PASSWORD"))
    client.connect_async(args.host, args.port)
    client.loop_start()
    try:
        count = run_source(source, store, client, args.room, args.interval)
        deadline = time.monotonic() + 5
        while store.pending() and time.monotonic() < deadline:
            flush(store, client)
            time.sleep(0.1)
        print(f"实际采集观测 {count} 条；待发 {len(store.pending())} 条；本机 CPU 姿态推理")
    finally:
        client.disconnect()
        client.loop_stop()
        source.iterator.close()
        if args.preview:
            import cv2

            cv2.destroyAllWindows()
        store.close()


if __name__ == "__main__":
    main()
