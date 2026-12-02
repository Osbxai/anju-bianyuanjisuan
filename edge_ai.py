from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Mapping

FEATURE_NAMES = (
    "fall_confidence",
    "still_ratio",
    "smoke_confidence",
    "response_ratio",
    "night",
    "motion_level",
)


def _sigmoid(value: float) -> float:
    value = max(-30.0, min(30.0, value))
    return 1.0 / (1.0 + math.exp(-value))


def _features(observation: Mapping[str, object]) -> list[float]:
    return [
        float(observation.get("fall_confidence", 0.0)),
        min(float(observation.get("still_seconds", 0.0)) / 120.0, 2.0),
        float(observation.get("smoke_confidence", 0.0)),
        min(float(observation.get("response_seconds", 0.0)) / 30.0, 2.0),
        1.0 if bool(observation.get("night", False)) else 0.0,
        float(observation.get("motion_level", 0.0)),
    ]


def _training_data() -> tuple[list[list[float]], list[int]]:
    """Create a deterministic tiny dataset for an edge-only demonstration model."""

    rng = random.Random(20260928)
    samples: list[list[float]] = []
    labels: list[int] = []
    for _ in range(240):
        fall = rng.random()
        still = rng.uniform(0.0, 160.0)
        smoke = rng.random() * 0.9
        response = rng.uniform(0.0, 35.0)
        night = rng.random() > 0.65
        motion = rng.random()
        risk_signal = (
            2.9 * fall
            + 1.8 * min(still / 120.0, 1.5)
            + 3.1 * smoke
            + 1.5 * min(response / 30.0, 1.5)
            + 0.35 * float(night)
            - 1.6 * motion
        )
        label = int(risk_signal > 2.7 or (smoke > 0.78 and still > 30))
        samples.append(
            _features(
                {
                    "fall_confidence": fall,
                    "still_seconds": still,
                    "smoke_confidence": smoke,
                    "response_seconds": response,
                    "night": night,
                    "motion_level": motion,
                }
            )
        )
        labels.append(label)
    return samples, labels


@dataclass
class EdgeRiskModel:
    weights: list[float]
    bias: float
    epochs: int
    medium_threshold: float = 0.46
    high_threshold: float = 0.65

    @classmethod
    def train(
        cls,
        *,
        medium_threshold: float = 0.46,
        high_threshold: float = 0.65,
    ) -> "EdgeRiskModel":
        samples, labels = _training_data()
        weights = [0.0] * len(FEATURE_NAMES)
        bias = -1.0
        learning_rate = 0.12
        for _ in range(260):
            gradients = [0.0] * len(weights)
            bias_gradient = 0.0
            for row, label in zip(samples, labels):
                probability = _sigmoid(sum(w * x for w, x in zip(weights, row)) + bias)
                error = probability - label
                for index, value in enumerate(row):
                    gradients[index] += error * value
                bias_gradient += error
            count = float(len(samples))
            for index in range(len(weights)):
                weights[index] -= learning_rate * gradients[index] / count
            bias -= learning_rate * bias_gradient / count
        return cls(
            weights=weights,
            bias=bias,
            epochs=260,
            medium_threshold=medium_threshold,
            high_threshold=high_threshold,
        )

    def predict(self, observation: Mapping[str, object]) -> tuple[float, str]:
        values = _features(observation)
        probability = _sigmoid(sum(w * x for w, x in zip(self.weights, values)) + self.bias)
        # Thresholds are safety guardrails around the learned probability,
        # not the business logic that produces the probability.
        if probability >= self.high_threshold:
            level = "high"
        elif probability >= self.medium_threshold:
            level = "medium"
        else:
            level = "low"
        return probability, level


def model_features(observation: Mapping[str, object]) -> dict[str, float]:
    return dict(zip(FEATURE_NAMES, _features(observation)))
