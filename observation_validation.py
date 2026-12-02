"""Reject unavailable or malformed observations rather than inferring safety."""

import math


def validate_observation(observation):
    if observation.get("quality", "valid") != "valid":
        raise ValueError("观测不可用：禁止作为正常活动进行风险推理")
    for name in (
        "fall_confidence",
        "smoke_confidence",
        "motion_level",
        "still_seconds",
        "response_seconds",
    ):
        value = observation.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"缺失或无效特征：{name}")
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"特征必须为非负有限数：{name}")
        if name.endswith("confidence") or name == "motion_level":
            if value > 1:
                raise ValueError(f"特征必须在 0 到 1 之间：{name}")
    if not isinstance(observation.get("night"), bool):
        raise ValueError("night 必须为布尔值")
    return observation
