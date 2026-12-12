"""Execute explicit synthetic fixtures through the real agent loop and stage gate."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from typing import Literal
from unittest.mock import patch

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ModelStep(Strict):
    status: int = Field(default=200, ge=200, le=599)
    message: dict = Field(default_factory=dict)
    usage: dict | None = None
    failure: Literal["timeout"] | None = None


class ToolStep(Strict):
    name: Literal["get_patient_profile", "search_classics", "search_formulas", "lookup_herb", "get_dosage_evidence",
                  "check_herb_compatibility", "check_user_risks"]
    arguments: dict = Field(default_factory=dict)
    result: dict = Field(default_factory=dict)
    failure: Literal["timeout"] | None = None


class Expected(Strict):
    stop_code: Literal["completed", "budget_exhausted", "stage_rejected", "invalid_output", "service_failure"]
    resource: str | None = None
    acceptance: Literal["passed", "needs_input", "insufficient_evidence", "rejected"] | None = None
    model_requests: int = Field(ge=0)
    tool_calls: int = Field(ge=0)


class Fixture(Strict):
    version: Literal[1, 2]
    data_policy: Literal["isolated_synthetic_only"]
    id: str = Field(pattern=r"^[a-z0-9_-]{1,80}$")
    stage: Literal["bianzheng", "formula", "herb"]
    protocol: Literal["json", "native"] = "json"
    state: dict
    limits: dict[str, int] = Field(default_factory=dict)
    max_steps: int = Field(default=4, ge=1, le=12)
    provider_retries: int = Field(default=0, ge=0, le=2)
    model_steps: list[ModelStep] = Field(min_length=1, max_length=64)
    tool_steps: list[ToolStep] = Field(default_factory=list, max_length=128)
    expected: Expected


async def execute_fixture(fixture: Fixture) -> dict:
    import httpx
    from app import model
    from app.agents import tools as tool_registry
    from app.agents.runtime import ToolSpec, run_agent_graph
    from app.agents.multi import BianzhengArtifact, FormulaArtifact, HerbReviewArtifact
    from app.run_budget import RunBudget, RunBudgetExceeded, DEFAULT_LIMITS
    from app.stage_acceptance import StageRejected, accept_stage
    from app.run_replay import receipt_summary

    if set(fixture.limits) - DEFAULT_LIMITS.keys() or any(value < 1 for value in fixture.limits.values()):
        raise ValueError("Invalid fixture budget")
    context = model.InvocationContext(budget=RunBudget(limits={**DEFAULT_LIMITS, **fixture.limits}, duration_seconds=5),
                                      tool_protocol=fixture.protocol)
    model_index, tool_index, mismatches = 0, 0, []

    async def provider(request):
        nonlocal model_index
        if request.url.host != "replay.invalid" or model_index >= len(fixture.model_steps):
            mismatches.append("unexpected_model_request")
            return httpx.Response(400)
        step = fixture.model_steps[model_index]
        model_index += 1
        if step.failure:
            raise httpx.ReadTimeout("Synthetic replay timeout")
        return httpx.Response(step.status, json={"choices": [{"message": step.message}], "usage": step.usage})

    def handler(name):
        async def run(_state, arguments):
            nonlocal tool_index
            if tool_index >= len(fixture.tool_steps):
                mismatches.append("unexpected_tool_request")
                raise ValueError("Synthetic tool mismatch")
            step = fixture.tool_steps[tool_index]
            tool_index += 1
            if step.name != name or step.arguments != arguments.model_dump():
                mismatches.append("tool_arguments_mismatch")
                raise ValueError("Synthetic tool mismatch")
            if step.failure:
                raise TimeoutError("Synthetic tool timeout")
            return step.result
        return run

    registry = {spec.name: spec for spec in (tool_registry.PROFILE_TOOL, tool_registry.CLASSICS_TOOL,
        tool_registry.FORMULA_TOOL, tool_registry.HERB_TOOL, tool_registry.DOSAGE_TOOL,
        tool_registry.COMPATIBILITY_TOOL, tool_registry.USER_RISK_TOOL)}
    tools = [ToolSpec(name, "Synthetic replay tool", registry[name].args_schema, handler(name), .1)
             for name in dict.fromkeys(step.name for step in fixture.tool_steps)]
    client_type = httpx.AsyncClient
    schema = {"bianzheng": BianzhengArtifact, "formula": FormulaArtifact, "herb": HerbReviewArtifact}[fixture.stage]
    stop, resource, acceptance = "completed", None, None
    token = model.invocation.set(context)
    node_token = model.current_node.set(fixture.stage)
    try:
        # Every request uses an in-process transport. No tools call real services or business storage.
        with patch.object(model, "MODEL_MODE", "openai_compatible"), patch.object(model, "API_BASE", "https://replay.invalid/v1"), \
             patch.object(model, "API_KEY", "synthetic-replay-only"), patch.object(model, "TOOL_PROTOCOL", fixture.protocol), \
             patch.object(model, "role_config", lambda role: model.RoleConfig("synthetic", .1, fixture.provider_retries)), \
             patch.object(model.httpx, "AsyncClient", lambda **kwargs: client_type(transport=httpx.MockTransport(provider), **kwargs)):
            run = await run_agent_graph(name="Synthetic replay", role=fixture.stage, task="Synthetic fixture", state=fixture.state,
                                       tools=tools, output_schema=schema, mock_planner=lambda *_: {}, max_steps=fixture.max_steps)
            receipt = accept_stage(fixture.stage, fixture.state, run.output, context=context,
                observations=run.observations, visible_observations=context.stage_visible.get(fixture.stage))
            acceptance = receipt["status"]
    except RunBudgetExceeded as exc:
        stop, resource = "budget_exhausted", exc.resource
    except StageRejected:
        stop, acceptance = "stage_rejected", "rejected"
    except Exception as exc:
        stop = "invalid_output" if getattr(exc, "stop_code", None) == "invalid_output" or isinstance(exc, model.InvalidModelOutput) else "service_failure"
    finally:
        model.current_node.reset(node_token)
        model.invocation.reset(token)
    actual = {"stop_code": stop, "resource": resource, "acceptance": acceptance,
              "model_requests": context.budget.used["model_requests"], "tool_calls": context.budget.used["tool_calls"]}
    differences = [key for key, expected in fixture.expected.model_dump().items() if actual[key] != expected]
    return {"version": 1, "fixture_id": fixture.id, "gate": "passed" if not differences and not mismatches else "failed",
            "scope": "synthetic_agent_runtime_and_stage_acceptance", "actual": actual,
            "differences": differences, "protocol_issues": mismatches,
            "acceptances": [receipt_summary(value) for value in context.acceptances]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", action="append", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    from .runtime import environment, BEHAVIOR_VERSION
    results = []
    try:
        # CLI must start in a fresh process; never bind fixtures to the production DB.
        with environment("mock_contract"):
            from app.db import init_db
            init_db()
            for path in args.fixture:
                if path.stat().st_size > 4_000_000:
                    raise ValueError("Fixture too large")
                raw = path.read_bytes()
                fixture = Fixture.model_validate_json(raw)
                result = asyncio.run(execute_fixture(fixture))
                results.append({**result, "fixture_sha256": hashlib.sha256(raw).hexdigest()})
        report = {"version": 1, "behavior_version": BEHAVIOR_VERSION, "gate": "passed" if all(row["gate"] == "passed" for row in results) else "failed", "results": results}
    except Exception:
        # Validation errors can contain fixture input; print no exception body.
        report = {"version": 1, "gate": "failed", "error": "invalid_fixture_or_environment"}
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["gate"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
