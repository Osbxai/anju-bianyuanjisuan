import os
import unittest
from unittest.mock import patch

from device_agent.device_service import DeviceService, ServiceError
from device_agent.usage import UsageLedger


class UsageTests(unittest.TestCase):
    def test_configured_cost_dedup_unknown_usage_and_monthly_quota(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        config = {
            "aiCredits": {
                "enabled": True,
                "monthlyTokenLimit": 150,
                "inputRatePerMillion": 2,
                "outputRatePerMillion": 8,
            }
        }
        ledger = UsageLedger(service, lambda: config)
        with patch.dict(os.environ, {}, clear=True):
            ledger.check()
            result = {"id": "fixture", "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
            ledger.record("https://provider.invalid/v1", "fixture-model", result)
            ledger.record("https://provider.invalid/v1", "fixture-model", result)
            ledger.record("https://provider.invalid/v1", "fixture-model", {"id": "no-usage"})
            summary = ledger.summary()[0]
            self.assertEqual(summary["requests"], 1)
            self.assertEqual(summary["inputTokens"], 100)
            self.assertAlmostEqual(summary["estimatedCost"], 0.0006)
            with self.assertRaises(ServiceError) as error:
                ledger.check()
            self.assertEqual(error.exception.code, "MODEL_QUOTA_REACHED")
            config["aiCredits"]["enabled"] = False
            ledger.check()
            with patch.dict(os.environ, {"AGENT_MODEL_MONTHLY_TOKEN_LIMIT": "100"}):
                with self.assertRaises(ServiceError):
                    ledger.check()

    def test_environment_rates_override_configuration_and_unknown_cost_stays_unknown(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        ledger = UsageLedger(
            service, lambda: {"aiCredits": {"inputRatePerMillion": 99, "outputRatePerMillion": 99}}
        )
        with patch.dict(
            os.environ,
            {"AGENT_MODEL_INPUT_RATE_PER_MILLION": "1", "AGENT_MODEL_OUTPUT_RATE_PER_MILLION": "2"},
            clear=True,
        ):
            ledger.record(
                "https://provider.invalid",
                "model",
                {"id": "a", "usage": {"prompt_tokens": 1000000, "completion_tokens": 1000000}},
            )
            self.assertEqual(ledger.summary()[0]["estimatedCost"], 3)
        with patch.dict(os.environ, {}, clear=True):
            unknown = UsageLedger(service)
            unknown.record(
                "https://provider.invalid",
                "other-model",
                {"id": "b", "usage": {"prompt_tokens": 1, "completion_tokens": 1}},
            )
            self.assertIsNone(
                next(row for row in unknown.summary() if row["model"] == "other-model")[
                    "estimatedCost"
                ]
            )
