import unittest

from device_agent.admission import Admission, validate
from device_agent.device_service import DeviceService, ServiceError


class AdmissionTests(unittest.TestCase):
    def test_cycles_disable_only_members_and_dependants(self):
        manifest = validate(
            {
                "version": 1,
                "features": [
                    {"name": "a", "enabled": True, "requires": ["b"]},
                    {"name": "b", "enabled": True, "requires": ["a"]},
                    {"name": "c", "enabled": True, "requires": ["a"]},
                    {"name": "independent", "enabled": True},
                ],
            }
        )
        self.assertEqual({f["name"] for f in manifest["features"] if f["enabled"]}, {"independent"})

    def test_revision_and_disabled_gate(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        policy = Admission(service)
        snapshot = policy.get()
        manifest = {"version": 1, "features": [{"name": "cloud-runs", "enabled": False}]}
        policy.update(manifest, snapshot["revision"])
        with self.assertRaises(ServiceError):
            policy.require("cloud-runs")
        with self.assertRaises(ServiceError):
            policy.update(manifest, snapshot["revision"])
