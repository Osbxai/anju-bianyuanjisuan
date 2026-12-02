import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from device_agent.version import __version__


class VersionTests(unittest.TestCase):
    def test_metadata_and_version_command_match_without_creating_runtime_state(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(
            json.loads((root / "package.json").read_text(encoding="utf-8"))["version"], __version__
        )
        self.assertEqual(
            tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"][
                "version"
            ],
            __version__,
        )
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.run(
                [sys.executable, str(root / "gateway.py"), "--version"],
                cwd=temp,
                env={
                    **os.environ,
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "DEVICE_AGENT_HOME": str(Path(temp) / "state"),
                },
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
            self.assertEqual(result.stdout.strip(), "edge-eldercare " + __version__)
            self.assertEqual(list(Path(temp).iterdir()), [])
