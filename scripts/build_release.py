"""Build a portable Python application archive and verify its contents."""

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipapp
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
FILES = (
    "README.md",
    "pyproject.toml",
    "uv.lock",
    "config/config.schema.json",
    "gateway.py",
    "device_api.py",
    "mqtt_dashboard.py",
    "mqtt_edge.py",
    "mqtt_workflow.py",
    "mqtt_vision.py",
    "mqtt_feedback.py",
    "edge_runtime.py",
    "edge_ai.py",
    "workflow_engine.py",
    "observation_guard.py",
    "observation_validation.py",
    "browser_vision.py",
    "requirements-mqtt.txt",
    "requirements-vision.txt",
    "models/yolo11n-pose.pt",
    ".agents/skills/care-review/SKILL.md",
    "knowledge/care_protocols.json",
)
LAUNCH = """import os, runpy, sys, tempfile, zipfile
from pathlib import Path
if sys.argv[1:] == ['--version']:
    print('edge-eldercare @VERSION@')
    raise SystemExit
with tempfile.TemporaryDirectory(prefix='edge-care-') as tmp:
    with zipfile.ZipFile(sys.argv[0]) as archive:
        archive.extractall(tmp)
    os.environ.setdefault('EDGE_CARE_STATE_DIR',str(Path.cwd()/'.device_agent'))
    os.environ.setdefault('EDGE_CARE_ENV_FILE',str(Path.cwd()/'.env'))
    sys.path.insert(0,tmp)
    runpy.run_path(str(Path(tmp)/'gateway.py'),run_name='__main__')
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--native", action="store_true", help="Build the native gateway with the vision environment"
    )
    parser.add_argument(
        "--core-only",
        action="store_true",
        help="Native gateway without optional local vision libraries; remote edge telemetry remains supported",
    )
    args = parser.parse_args()
    DIST.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        stage = Path(temp) / "app"
        paths = [ROOT / f for f in FILES if not (args.core_only and f.startswith("models/"))]
        paths.extend((ROOT / "device_agent").rglob("*.py"))
        paths.extend(
            path
            for path in (ROOT / ".agents").rglob("*")
            if path.is_file() and path.suffix in (".md", ".json", ".txt", ".py")
        )
        for name in (
            "mqtt.html",
            "sidebar.html",
            "mqtt.css",
            "mqtt.js",
            "manage.html",
            "manage.js",
            "voice.js",
            "audio_codec.js",
            "voice_help.js",
            "camera_preview.js",
            "json_editor.js",
            "sse.js",
            "logs.html",
            "logs.js",
            "icons.svg",
        ):
            paths.append(ROOT / "demo_frontend" / name)
        paths.extend((ROOT / "demo_frontend").glob("*LICENSE*"))
        for path in sorted(set(paths)):
            target = stage / path.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        (stage / "__main__.py").write_text(LAUNCH.replace("@VERSION@", VERSION), encoding="utf-8")
        archive = Path(temp) / "edge-eldercare.pyz"
        zipapp.create_archive(stage, archive, interpreter="/usr/bin/env python3", compressed=True)
        with zipfile.ZipFile(archive) as package:
            if package.testzip() is not None:
                raise ValueError("Release archive checksum error")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        shutil.copy2(archive, DIST / archive.name)
        source_digest = hashlib.sha256()
        for source in sorted(path for path in stage.rglob("*") if path.is_file()):
            source_digest.update(str(source.relative_to(stage)).encode())
            source_digest.update(source.read_bytes())
        source_sha = source_digest.hexdigest()
        previous_path = DIST / "manifest.json"
        previous = (
            json.loads(previous_path.read_text(encoding="utf-8")) if previous_path.exists() else {}
        )
        manifest = {
            "sourceSha256": source_sha,
            "artifact": archive.name,
            "sha256": digest,
            "version": VERSION,
            "runtime": "Python >=3.11 with project dependencies",
            "builtAt": datetime.now(timezone.utc).isoformat(),
            "files": {
                str(path.relative_to(stage)).replace(os.sep, "/"): hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
                for path in sorted(stage.rglob("*"))
                if path.is_file()
            },
        }
        native = previous.get("native", {})
        native_path = DIST / native.get("artifact", "missing")
        if previous.get("sourceSha256") == source_sha and native_path.is_file():
            with native_path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == native.get("sha256"):
                    manifest["native"] = native
        if args.native:
            binary = (
                "device-agent"
                if os.name == "nt"
                else "edge-eldercare-" + platform.system().lower() + "-" + platform.machine()
            )
            cmd = [
                sys.executable,
                "-m",
                "PyInstaller",
                "--onefile",
                "--name",
                binary,
                "--log-level",
                "WARN",
                "--workpath",
                str(Path(temp) / "work"),
                "--specpath",
                temp,
                "--distpath",
                str(Path(temp) / "bin"),
            ]
            if not args.core_only:
                cmd.extend(
                    ["--collect-data", "ultralytics", "--recursive-copy-metadata", "ultralytics"]
                )
            if args.core_only:
                for package in ("torch", "torchvision", "ultralytics", "whisper", "cv2", "numpy"):
                    cmd.extend(["--exclude-module", package])
            torchvision_spec = None if args.core_only else importlib.util.find_spec("torchvision")
            if not args.core_only and torchvision_spec is None:
                raise RuntimeError(
                    "Vision build requires the vision environment; use --core-only for the standalone gateway"
                )
            torchvision = (
                Path(torchvision_spec.origin).parent
                if torchvision_spec
                else Path(temp) / "no-vision"
            )
            for extension in [
                *torchvision.glob("*.so"),
                *torchvision.glob("*.pyd"),
                *torchvision.glob("*.dll"),
            ]:
                cmd.extend(["--add-binary", str(extension) + os.pathsep + "torchvision"])
            for name in ("demo_frontend", "models", "knowledge", ".agents", "config"):
                if not (stage / name).exists():
                    continue
                cmd.extend(["--add-data", str(stage / name) + os.pathsep + name])
            subprocess.run(cmd + [str(ROOT / "gateway.py")], check=True, cwd=ROOT)
            output = Path(temp) / "bin" / (binary + (".exe" if os.name == "nt" else ""))
            version_output = subprocess.check_output([str(output), "--version"], text=True).strip()
            if version_output != "edge-eldercare " + VERSION:
                raise RuntimeError("Native version does not match manifest")
            subprocess.run([str(output), "--check-assets"], check=True)
            with output.open("rb") as stream:
                binary_digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if not args.core_only:
                subprocess.run([str(output), "--check-vision"], check=True)
            manifest["native"] = {
                "artifact": output.name,
                "sha256": binary_digest,
                "size": output.stat().st_size,
                "platform": platform.system().lower(),
                "architecture": platform.machine(),
                "localVisionBundled": not args.core_only,
                "localSpeechBundled": not args.core_only
                and importlib.util.find_spec("whisper") is not None,
                "localSpeechModelBundled": False,
                "testedVersionOutput": version_output,
            }
            shutil.copy2(output, DIST / output.name)
        (DIST / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(digest, archive.name)


if __name__ == "__main__":
    main()
