"""Signed DingTalk group robot notifications. Secrets remain in local configuration."""

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.request
from urllib.parse import urlencode

from device_agent.config import load_local_env
from device_agent.device_service import ServiceError


def notify(text):
    load_local_env()
    token = os.environ.get("DINGTALK_ACCESS_TOKEN")
    secret = os.environ.get("DINGTALK_SIGN_SECRET")
    if not token or not secret:
        raise ServiceError(
            "DINGTALK_NOT_CONFIGURED", "Configure robot access token and signing secret", 503
        )
    if not isinstance(text, str) or not 0 < len(text) <= 2000:
        raise ServiceError("INVALID_MESSAGE", "Message must be 1..2000 characters")
    timestamp = str(int(time.time() * 1000))
    signature = base64.b64encode(
        hmac.new(secret.encode(), (timestamp + "\n" + secret).encode(), hashlib.sha256).digest()
    ).decode()
    url = "https://oapi.dingtalk.com/robot/send?" + urlencode(
        {"access_token": token, "timestamp": timestamp, "sign": signature}
    )
    request = urllib.request.Request(
        url,
        data=json.dumps(
            {"msgtype": "text", "text": {"content": text}}, ensure_ascii=False
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            result = json.load(response)
    except Exception:
        raise ServiceError("DINGTALK_UNAVAILABLE", "DingTalk delivery failed", 502)
    if result.get("errcode") != 0:
        raise ServiceError("DINGTALK_REJECTED", "DingTalk rejected notification", 502)
    return {"channel": "dingtalk", "status": "accepted"}
