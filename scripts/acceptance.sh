#!/usr/bin/env bash
# Preserve operator state; integration tests use disposable databases and accounts.
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-.venv/bin/python}"
CLOUD=0; LIVE=0; MQTT=0; VOICE=0; VISION=0; PROTOCOL=0; COURSE=0
for option in "$@"; do
  case "$option" in
    --course) COURSE=1 ;;
    --cloud) CLOUD=1 ;;
    --voice) VOICE=1 ;;
    --vision) VISION=1 ;;
    --device-protocol) PROTOCOL=1 ;;
    --live) LIVE=1 ;;
    --mqtt) MQTT=1 ;;
    *) echo "Usage: $0 [--cloud] [--live] [--mqtt] [--voice] [--vision] [--device-protocol] [--course]" >&2; exit 2 ;;
  esac
done
"$PYTHON" -m unittest discover -s tests -q
"$PYTHON" -m ruff check --select F,E9 .
# Source checks do not rebuild release artifacts. Run tests/e2e.sh after building.
bun run typecheck
bun test
bun run check --diagnostic-level=error
"$PYTHON" scripts/check_source_http.py
node --test tests/frontend*.test.js
for script in demo_frontend/*.js; do node --check "$script"; done
if [ "$MQTT" = 1 ]; then
  uv run --no-project --with amqtt --with paho-mqtt python scripts/check_mqtt.py --feedback
  uv run --no-project --with amqtt --with paho-mqtt python scripts/check_stream_faults.py
fi
if [ "$LIVE" = 1 ]; then
  "$PYTHON" scripts/check_live_model.py
  "$PYTHON" scripts/check_edge_agent.py
fi
if [ "$CLOUD" = 1 ]; then
  "$PYTHON" - <<'PY'
import json,os,secrets,subprocess,time,sys
name='eldercare-pg-acceptance-'+secrets.token_hex(4)
password=secrets.token_urlsafe(24)
env=dict(os.environ,POSTGRES_PASSWORD=password)
subprocess.run(['docker','run','--rm','-d','--name',name,'-e','POSTGRES_PASSWORD',
    '-e','POSTGRES_DB=eldercare','-p','127.0.0.1::5432','postgres:17'],
    env=env,check=True,stdout=subprocess.DEVNULL)
try:
    for _ in range(100):
        if subprocess.run(['docker','exec',name,'pg_isready','-U','postgres'],capture_output=True).returncode==0:break
        time.sleep(.2)
    else:raise RuntimeError('PostgreSQL readiness timeout')
    port=json.loads(subprocess.check_output(['docker','inspect',name]))[0]['NetworkSettings']['Ports']['5432/tcp'][0]['HostPort']
    env['DATABASE_URL']=f'postgresql://postgres:{password}@127.0.0.1:{port}/eldercare'
    for script in ['scripts/check_cloud_store.py','scripts/check_cloud_http.py']:
        subprocess.run([sys.executable,script],env=env,check=True,timeout=240)
finally:
    subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,check=False)
PY
fi

if [ "$VOICE" = 1 ]; then
  "${VOICE_PYTHON:-.venv-vision/bin/python}" scripts/check_local_voice.py
fi
if [ "$VISION" = 1 ]; then
  "${VISION_PYTHON:-.venv-vision/bin/python}" scripts/check_live_visual.py
fi
if [ "$PROTOCOL" = 1 ]; then
  "$PYTHON" scripts/check_device_protocol.py --port "${MQTT_TEST_PORT:-21885}"
  "$PYTHON" scripts/check_device_sdk.py --port "${MQTT_TEST_PORT:-21885}" --language all
fi

if [ "$COURSE" = 1 ]; then
  "$PYTHON" scripts/check_course_e2e.py
fi
