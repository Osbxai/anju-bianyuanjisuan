"""Local frame source; acquisition only, not a fall detector. No recording by default."""

import argparse
import json
import platform
import time
from pathlib import Path


def frames(source, limit=100):
    if limit < 1:
        raise ValueError("limit must be positive")
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("需要在采集环境安装 OpenCV (cv2)") from exc
    if isinstance(source, int) and platform.system() == "Linux":
        cap = cv2.VideoCapture(source, cv2.CAP_V4L2)
    elif isinstance(source, int) and platform.system() == "Windows" and hasattr(cv2, "CAP_DSHOW"):
        cap = cv2.VideoCapture(source, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(source)
    else:
        cap = cv2.VideoCapture(source)
    started = time.monotonic()
    try:
        if not cap.isOpened():
            raise RuntimeError("无法打开输入；检查设备编号、video 组权限或视频路径")
        for index in range(limit):
            ok, frame = cap.read()
            if not ok:
                if isinstance(source, int) or index == 0:
                    raise RuntimeError(f"输入读取失败，已读取 {index} 帧")
                return
            yield (
                frame,
                {
                    "frame_index": index,
                    "elapsed_seconds": time.monotonic() - started,
                    "width": int(frame.shape[1]),
                    "height": int(frame.shape[0]),
                    "input_type": "camera" if isinstance(source, int) else "video",
                    "ai_inference": False,
                    "raw_frame_saved": False,
                },
            )
    finally:
        cap.release()


def main():
    parser = argparse.ArgumentParser(description="真实视频采集检查（不执行 AI 判断、不保存画面）")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--camera", type=int)
    group.add_argument("--video", type=Path)
    parser.add_argument("--frames", type=int, default=100)
    args = parser.parse_args()
    source = args.camera if args.camera is not None else str(args.video.resolve())
    count = 0
    started = time.monotonic()
    for _, metadata in frames(source, args.frames):
        count += 1
        if count == 1 or count % 20 == 0:
            print(json.dumps(metadata, ensure_ascii=False), flush=True)
    elapsed = time.monotonic() - started
    print(
        json.dumps(
            {
                "decoded_frames": count,
                "elapsed_seconds": elapsed,
                "processing_fps": count / elapsed if elapsed else 0,
                "note": "视频文件为解码处理速度，不代表实际拍摄帧率；未进行 AI 推理",
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
