"""Per-invocation limits shared by workflow nodes, agents and provider retries."""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field


DEFAULT_LIMITS = {
    "model_requests": 64,
    "tool_calls": 128,
    "tokens": 1_000_000,
    "format_repairs": 6,
    "candidate_revisions": 2,
}


class RunBudgetExceeded(RuntimeError):
    public_message = "本轮已达到运行预算，已停止，未提交最终答复，请缩小问题范围后重试。"

    def __init__(self, resource: str):
        self.resource = resource
        super().__init__("Run budget exhausted: " + resource)


def configured_limits() -> dict[str, int]:
    # Read only named settings; never enumerate configuration or credentials.
    return {key: max(1, int(os.getenv("QIWEN_RUN_MAX_" + key.upper(), str(value))))
            for key, value in DEFAULT_LIMITS.items()}


@dataclass
class RunBudget:
    limits: dict[str, int] = field(default_factory=configured_limits)
    duration_seconds: float = field(default_factory=lambda: min(3600, max(.01, float(
        os.getenv("QIWEN_RUN_TIMEOUT", "300")))))
    started: float = field(default_factory=time.monotonic)
    used: dict[str, int] = field(default_factory=lambda: dict.fromkeys(DEFAULT_LIMITS, 0))
    exhausted: str | None = None
    known_tokens: int = 0
    unknown_usage_requests: int = 0

    def fail(self, resource: str):
        self.exhausted = self.exhausted or resource
        raise RunBudgetExceeded(self.exhausted)

    def check(self):
        if self.exhausted:
            raise RunBudgetExceeded(self.exhausted)
        if time.monotonic() >= self.started + self.duration_seconds:
            self.fail("duration")

    def remaining(self) -> float:
        self.check()
        return max(.001, self.started + self.duration_seconds - time.monotonic())

    def consume(self, resource: str):
        self.check()
        if self.used[resource] >= self.limits[resource]:
            self.fail(resource)
        self.used[resource] += 1

    def start_model_request(self, estimated_input: int, output_reserve: int) -> int:
        self.check()
        reserved = estimated_input + output_reserve
        # Check both limits before charging an actual outgoing attempt.
        if self.used["model_requests"] >= self.limits["model_requests"]:
            self.fail("model_requests")
        if self.used["tokens"] + reserved > self.limits["tokens"]:
            self.fail("tokens")
        self.used["model_requests"] += 1
        self.used["tokens"] += reserved
        self.unknown_usage_requests += 1
        return reserved

    def settle_model_request(self, reserved: int, usage: dict):
        pair = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
        if all(type(value) is int and value >= 0 for value in pair):
            actual = sum(pair)
            self.used["tokens"] += actual - reserved
            self.known_tokens += actual
            self.unknown_usage_requests -= 1
            if self.used["tokens"] > self.limits["tokens"]:
                self.fail("tokens")
        # Missing usage (including failed attempts) keeps its conservative charge.
        self.check()

    def snapshot(self) -> dict:
        return {"limits": {**self.limits, "duration_seconds": self.duration_seconds},
                "elapsed_seconds": max(0, time.monotonic() - self.started),
                "used": dict(self.used), "exhausted": self.exhausted,
                "known_tokens": self.known_tokens,
                "unknown_usage_requests": self.unknown_usage_requests,
                "token_accounting": "reported_usage_or_reserved_utf8_upper_bound"}
