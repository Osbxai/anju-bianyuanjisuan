import ast
import io
import json
import unittest
import zipfile

from device_agent.device_sdk import generate_sdk


class SdkTests(unittest.TestCase):
    def test_sdk_is_standalone_and_product_text_cannot_become_code(self):
        spec = {
            "name": '__PRODUCT__ " unsafe text',
            "description": "",
            "commands": {},
            "properties": {},
            "events": {},
        }
        with zipfile.ZipFile(io.BytesIO(generate_sdk("test-product", spec))) as archive:
            self.assertEqual(
                set(archive.namelist()),
                {"device.py", "README.md", "requirements.txt", "device-spec.json"},
            )
            ast.parse(archive.read("device.py").decode())
            self.assertEqual(json.loads(archive.read("device-spec.json")), spec)
            self.assertNotIn("{{TOKEN}}", archive.read("device.py").decode())

    def test_four_runtime_skeletons_cache_expiry_and_model_invalidation(self):
        from unittest.mock import patch

        import device_agent.device_sdk as sdk

        spec = {
            "name": "Fixture",
            "description": "",
            "commands": {},
            "properties": {},
            "events": {},
        }
        files = {
            "python": "device.py",
            "nodejs": "device.mjs",
            "bun": "device.mjs",
            "c": "device.c",
        }
        for language, entry in files.items():
            with zipfile.ZipFile(
                io.BytesIO(generate_sdk("four-fixture", spec, language))
            ) as archive:
                self.assertIn(entry, archive.namelist())
                self.assertEqual(json.loads(archive.read("device-spec.json")), spec)
        with (
            patch("time.monotonic", return_value=1000),
            patch.object(sdk.zipfile, "ZipFile", wraps=zipfile.ZipFile) as generate,
        ):
            first = generate_sdk("cache-fixture", spec)
            self.assertEqual(first, generate_sdk("cache-fixture", spec))
            self.assertEqual(generate.call_count, 1)
            with patch("time.monotonic", return_value=87401):
                generate_sdk("cache-fixture", spec)
            self.assertEqual(generate.call_count, 2)
            changed = generate_sdk("cache-fixture", {**spec, "name": "Changed"})
            self.assertNotEqual(changed, first)
        from device_agent.device_service import ServiceError

        with self.assertRaises(ServiceError):
            generate_sdk("fixture", spec, "unknown")
