#!/usr/bin/env bash
# Use disposable state and the dedicated course broker; never send IM messages.
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-.venv/bin/python}"
export PYTHONDONTWRITEBYTECODE=1
"$PYTHON" scripts/check_course_e2e.py
"$PYTHON" scripts/check_release.py "$@"
echo 'PASS: teacher chapter scenes 1-8; real broker/model, virtual device, verified release'
