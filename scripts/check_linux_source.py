"""Check disposable Linux source without building a release or mounting secrets."""

import json
import os
import secrets
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    name = "eldercare-linux-check-" + secrets.token_hex(4)
    dependencies = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "dependencies"
    ]
    with tempfile.TemporaryDirectory(prefix="eldercare-linux-source-") as temp:
        destination = Path(temp)
        for relative in (
            "device_agent",
            "tests",
            "demo_frontend",
            "examples",
            "knowledge",
            "config",
            ".agents",
            "scripts",
        ):
            shutil.copytree(
                ROOT / relative,
                destination / relative,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
        for source in ROOT.glob("*.py"):
            shutil.copy2(source, destination / source.name)
        for metadata_name in ("pyproject.toml", "package.json", "uv.lock"):
            shutil.copy2(ROOT / metadata_name, destination / metadata_name)
        # argv JSON bypasses shell interpolation. No account/config/env/model files are copied.
        code = (
            "import subprocess,sys; "
            + "subprocess.run([sys.executable,'-m','pip','install','--quiet','--disable-pip-version-check','--index-url','https://pypi.org/simple','--timeout','60','--retries','1',"
            + ",".join(repr(value) for value in dependencies)
            + "],check=True); "
            + "subprocess.run([sys.executable,'-m','unittest','discover','-s','tests','-q'],check=True); "
            + "subprocess.run([sys.executable,'scripts/check_source_http.py'],check=True)"
        )
        wheels = os.environ.get("LINUX_TEST_WHEELS")
        mounts = (
            ["--mount", "type=bind,src=" + str(Path(wheels).resolve()) + ",dst=/wheels,readonly"]
            if wheels
            else []
        )
        if wheels:
            code = code.replace(
                "'--index-url','https://pypi.org/simple','--timeout','60','--retries','1'",
                "'--no-index','--find-links','/wheels'",
            )
        try:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--name",
                    name,
                    "--user",
                    "0",
                    "--mount",
                    f"type=bind,src={temp},dst=/source,readonly",
                    *mounts,
                    "--workdir",
                    "/source",
                    "--env",
                    "PYTHONDONTWRITEBYTECODE=1",
                    "--env",
                    "EDGE_CARE_ENV_FILE=/tmp/absent.env",
                    "--entrypoint",
                    "python",
                    "edge-eldercare-mqtt:course",
                    "-c",
                    code,
                ],
                check=True,
                timeout=300,
            )
        finally:
            subprocess.run(
                ["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
    print(
        json.dumps(
            {
                "linuxSource": "passed",
                "python": "3.11 container",
                "operatorStateMounted": False,
                "releaseBuilt": False,
            }
        )
    )


if __name__ == "__main__":
    main()
