import tempfile
import unittest
from pathlib import Path

from device_agent.agent_runtime import AgentRuntime
from device_agent.device_contract import ContractError, validate_spec
from device_agent.device_service import DeviceService, ServiceError


def model():
    return {
        "name": "Lamp",
        "description": "Virtual job fixture",
        "commands": {
            "power": {
                "description": "Power",
                "parameters": {"on": {"type": "bool", "description": "Power", "required": True}},
            }
        },
        "properties": {},
        "events": {},
        "jobs": {
            "blink": {
                "description": "Two approved power changes",
                "steps": [
                    {"id": "power", "input": {"on": True}},
                    {"id": "power", "input": {"on": False}},
                ],
            }
        },
    }


class DeviceJobTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.service = DeviceService(Path(self.temp.name) / "db")
        self.addCleanup(self.service.db.close)
        self.service.create_product({"id": "p", "deviceSpec": model()})
        self.service.register("p", {"id": "d"})
        self.calls = []
        self.configuration = {}

        def execute(command):
            self.calls.append(command)
            return {
                "requestId": command["requestId"],
                "code": 0,
                "state": command["input"],
                "virtual": True,
            }

        self.agent = AgentRuntime(
            self.service, execute=execute, configuration=lambda: self.configuration
        )
        self.jobs = self.agent.capabilities.jobs

    def test_explicit_approval_executes_scoped_declared_steps_once_with_progress(self):
        approval = self.jobs.request("p", "d", {"jobId": "blink"}, "one")
        self.assertEqual(approval["status"], "pending")
        self.assertFalse(self.calls)
        self.assertEqual(
            self.jobs.request("p", "d", {"jobId": "blink"}, "one")["approvalId"],
            approval["approvalId"],
        )
        result = self.jobs.decide(approval["approvalId"], True)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["result"]["completedSteps"], 2)
        self.assertEqual([call["input"]["on"] for call in self.calls], [True, False])
        with self.assertRaises(ServiceError):
            self.jobs.decide(approval["approvalId"], True)
        with self.assertRaises(ServiceError):
            self.jobs.get(approval["approvalId"], "p", "other")
        self.assertEqual(len(self.calls), 2)

    def test_deny_changed_model_revoked_permission_and_cancel_never_execute(self):
        for key, mode in [
            ("deny", "deny"),
            ("changed", "changed"),
            ("revoked", "revoked"),
            ("stop", "stop"),
        ]:
            self.configuration = {}
            approval = self.jobs.request("p", "d", {"jobId": "blink"}, key)
            if mode == "changed":
                spec = model()
                spec["description"] = "changed"
                self.service.update_product("p", {"deviceSpec": spec})
            if mode == "revoked":
                self.configuration = {"permissions": {"tools": []}}
            if mode == "stop":
                self.jobs.stopping.set()
            if mode == "stop":
                with self.assertRaises(ServiceError):
                    self.jobs.decide(approval["approvalId"], True)
            else:
                result = self.jobs.decide(approval["approvalId"], mode != "deny")
                self.assertIn(result["status"], ("denied", "failed"))
        self.assertFalse(self.calls)

    def test_model_validation_and_job_restart_do_not_replay_commands(self):
        for step in [
            {"id": "not-declared", "input": {}},
            {"id": "power", "input": {"on": "yes"}},
            {"id": "power", "input": {}},
            {"id": "power", "input": {"on": True, "extra": 1}},
        ]:
            spec = model()
            spec["jobs"]["blink"]["steps"] = [step]
            with self.assertRaises(ContractError):
                validate_spec(spec)
        approval = self.jobs.request("p", "d", {"jobId": "blink"}, "restart")
        with self.service.db:
            self.service.db.execute(
                "UPDATE device_jobs SET status='running' WHERE id=?", (approval["approvalId"],)
            )
        from device_agent.device_jobs import DeviceJobs

        recovered = DeviceJobs(self.service, lambda: None)
        result = recovered.get(approval["approvalId"])
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["result"]["automaticReplay"])
        self.assertFalse(self.calls)

    def test_turn_policy_cannot_sneak_commands_through_job_and_scope_delete_cleans_jobs(self):
        with self.assertRaises(ServiceError):
            self.agent.capabilities.execute(
                "use_device_job",
                {"jobId": "blink"},
                "p",
                "d",
                "one",
                None,
                active_tools={"use_device_job"},
            )
        approval = self.jobs.request("p", "d", {"jobId": "blink"}, "delete")
        self.service.delete_device("p", "d")
        with self.assertRaises(ServiceError):
            self.jobs.get(approval["approvalId"])

    def test_failed_step_stops_later_effects_and_workflow_only_requests_approval(self):
        def failed(command):
            self.calls.append(command)
            return {
                "requestId": command["requestId"],
                "code": 7,
                "error": "virtual actuator refused",
            }

        self.agent.execute = failed
        approval = self.jobs.request("p", "d", {"jobId": "blink"}, "failure")
        result = self.jobs.decide(approval["approvalId"], True)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["result"]["completedSteps"], 1)
        self.assertEqual(len(self.calls), 1)
        from device_agent.automation import Automation

        workflow = Automation(self.service, failed, self.agent)
        workflow.save(
            {
                "id": "job-rule",
                "name": "job rule",
                "enabled": True,
                "productId": "p",
                "trigger": {"kind": "telemetry", "deviceId": "d"},
                "actions": [{"type": "use_device_job", "jobId": "blink"}],
            }
        )
        run = workflow.ingest(
            {"id": "event", "kind": "telemetry", "productId": "p", "deviceId": "d"}
        )[0]
        self.assertEqual(run["status"], "completed")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.jobs.pending()), 1)
