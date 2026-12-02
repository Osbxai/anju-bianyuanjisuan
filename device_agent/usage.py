"""Persistent accounting for provider-reported usage, with optional local estimates."""

import os
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from device_agent.device_service import ServiceError


class UsageLedger:
    def __init__(self, service, configuration=None):
        self.service = service
        self.configuration = configuration or (lambda: {})
        with service.lock, service.db:
            service.db.execute("""CREATE TABLE IF NOT EXISTS ai_usage(
                request_id TEXT PRIMARY KEY, provider TEXT NOT NULL, model TEXT NOT NULL,
                input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
                estimated_cost TEXT, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")

    def check(self):
        credits = self.configuration().get("aiCredits", {})
        configured = credits.get("monthlyTokenLimit") if credits.get("enabled") else None
        raw = os.environ.get(
            "AGENT_MODEL_MONTHLY_TOKEN_LIMIT", str(configured) if configured else ""
        )
        if not raw:
            return
        if not raw.isdecimal() or int(raw) < 1:
            raise ServiceError("INVALID_CONFIG", "Invalid AGENT_MODEL_MONTHLY_TOKEN_LIMIT", 503)
        with self.service.lock:
            used = self.service.db.execute("""SELECT COALESCE(SUM(input_tokens+output_tokens),0)
                FROM ai_usage WHERE recorded_at>=datetime('now','start of month')""").fetchone()[0]
        if used >= int(raw):
            raise ServiceError("MODEL_QUOTA_REACHED", "Local monthly token allowance reached", 429)

    def record(self, base, model, result):
        usage = result.get("usage") or {}
        values = [usage.get(k) for k in ("prompt_tokens", "completion_tokens")]
        if not all(type(v) is int and v >= 0 for v in values) or not result.get("id"):
            return
        cost = None
        try:
            credits = self.configuration().get("aiCredits", {})
            rates = [
                Decimal(
                    str(os.environ[environment] if environment in os.environ else credits[field])
                )
                for environment, field in (
                    ("AGENT_MODEL_INPUT_RATE_PER_MILLION", "inputRatePerMillion"),
                    ("AGENT_MODEL_OUTPUT_RATE_PER_MILLION", "outputRatePerMillion"),
                )
            ]
            if all(r.is_finite() and r >= 0 for r in rates):
                cost = str(sum(v * r for v, r in zip(values, rates)) / Decimal(1000000))
        except (KeyError, InvalidOperation, TypeError, ValueError):
            pass
        with self.service.lock, self.service.db:
            self.service.db.execute(
                """INSERT OR IGNORE INTO ai_usage
                (request_id,provider,model,input_tokens,output_tokens,estimated_cost) VALUES(?,?,?,?,?,?)""",
                (
                    result["id"],
                    urlsplit(base).hostname,
                    result.get("model") or model,
                    *values,
                    cost,
                ),
            )

    def summary(self):
        with self.service.lock:
            rows = self.service.db.execute("""SELECT provider,model,count(*) AS requests,
                sum(input_tokens) AS inputTokens,sum(output_tokens) AS outputTokens,
                CASE WHEN count(estimated_cost)=count(*) THEN sum(CAST(estimated_cost AS REAL)) END AS estimatedCost
                FROM ai_usage GROUP BY provider,model ORDER BY provider,model""").fetchall()
        return [dict(row) for row in rows]
