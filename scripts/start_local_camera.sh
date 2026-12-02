#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ ! -x .venv-vision/bin/python ] || [ ! -f models/yolo11n-pose.pt ]; then
  echo '请先安装 .venv-vision 依赖及 models/yolo11n-pose.pt；不会回退成模拟输入。' >&2
  exit 1
fi
exec .venv-vision/bin/python mqtt_vision.py --camera "${CAMERA_INDEX:-0}" --pose-model models/yolo11n-pose.pt --room local-camera --port "${MQTT_PORT:-21885}" --max-frames "${MAX_FRAMES:-100000}" --preview
