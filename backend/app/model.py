from __future__ import annotations

import asyncio
import json
import os
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal
from collections.abc import Callable

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .config import API_BASE, API_KEY, MODEL_MODE, MODEL_NAME, TOOL_PROTOCOL
from .prescription import CandidatePlan
from .run_budget import RunBudget, RunBudgetExceeded
from .failure_trace import contract, observe_response

ROLES = ("inquiry", "knowledge", "safety_preflight", "summary", "profile_extraction", "retrieval_evaluation",
         "query_rewrite", "bianzheng", "formula", "herb", "synthesis", "reviewer")


def schema_for_model(schema):
    """Remove only JSON Schema titles, preserving validation and field names."""
    value = schema.model_json_schema() if isinstance(schema, type) else schema
    def compact(item):
        if not isinstance(item, dict):
            return item
        result = {}
        for key, child in item.items():
            if key == "title":
                continue
            if key in {"properties", "$defs", "patternProperties", "dependentSchemas"} and isinstance(child, dict):
                result[key] = {name: compact(part) for name, part in child.items()}
            elif key in {"anyOf", "allOf", "oneOf", "prefixItems"} and isinstance(child, list):
                result[key] = [compact(part) for part in child]
            elif key in {"items", "additionalProperties", "not", "if", "then", "else", "contains", "propertyNames"}:
                result[key] = compact(child)
            else:
                result[key] = child
        return result
    return compact(value)


def output_contracts_for_model(tools):
    definitions, schemas = {}, {}
    for tool in tools:
        schema = schema_for_model(tool.output_schema())
        for name, value in schema.pop("$defs", {}).items():
            if name in definitions and definitions[name] != value:
                raise ValueError("Conflicting tool output schema definitions")
            definitions[name] = value
        schemas[tool.name] = schema
    return {"$defs": definitions, "tools": schemas}

# In-process test hook only. No HTTP/config switch and no prompt persistence.
input_observer: ContextVar[Callable | None] = ContextVar("evaluation_input_observer", default=None)


def observe_input(kind: str, value: dict):
    context = invocation.get()
    observer = context.observer if context is not None else input_observer.get()
    if observer is not None:
        observer({"kind": kind, "node": current_node.get(), **value})
    if context is not None and context.run_id:
        from .conversation_store import diagnostic
        diagnostic(context.run_id, current_node.get() or "model", "model_input", {"kind": kind, **value})


@dataclass
class InvocationContext:
    budget: RunBudget = field(default_factory=RunBudget)
    run_id: str | None = None
    execution_epoch: int = 0
    fence_run: bool = False
    recovering: bool = False
    calls: list[dict] = field(default_factory=list)
    contexts: list[dict] = field(default_factory=list)
    acceptances: list[dict] = field(default_factory=list)
    stage_artifacts: dict = field(default_factory=dict, repr=False)
    stage_observations: dict = field(default_factory=dict, repr=False)
    stage_limits: dict = field(default_factory=dict, repr=False)
    stage_visible: dict = field(default_factory=dict, repr=False)
    # Private, invocation-scoped only. Never add message bodies to telemetry.
    measured_requests: dict = field(default_factory=dict, repr=False)
    stage_sources: dict = field(default_factory=dict, repr=False)
    tool_operations: dict = field(default_factory=dict, repr=False)
    tool_contracts: dict = field(default_factory=dict, repr=False)
    agent_decisions: dict = field(default_factory=dict, repr=False)
    mcp_gateway: object | None = field(default=None, repr=False)
    architecture_version: str | None = None
    workflow_cursor: dict | None = field(default=None, repr=False)
    answer_candidate_id: str | None = None
    cancelled: bool = False
    emit: Callable | None = None
    observer: Callable | None = field(default_factory=lambda: input_observer.get(), repr=False)
    retrieval_deadline: float | None = None
    retrieval_terminal: str | None = None
    retrieval_cache: dict = field(default_factory=dict, repr=False)
    evidence_rounds: dict = field(default_factory=dict, repr=False)
    tool_protocol: str = "json" if TOOL_PROTOCOL == "json" else "native"

    def check(self):
        if self.cancelled:
            raise asyncio.CancelledError
        if self.fence_run and self.run_id:
            from .db import one
            row = one("SELECT execution_epoch,status FROM chat_runs WHERE id=?", (self.run_id,))
            if not row or row["execution_epoch"] != self.execution_epoch or row["status"] not in {"running", "cancelling"}:
                raise asyncio.CancelledError
        self.budget.check()

    def record_budget(self):
        if self.fence_run and self.run_id:
            from .db import connection
            with connection() as db:
                changed = db.execute("UPDATE chat_runs SET telemetry=json_set(telemetry,'$.budget',json(?),'$.agent_decisions',json(?)) WHERE id=? AND execution_epoch=? AND status IN ('running','cancelling')",
                    (json.dumps(self.budget.snapshot()), json.dumps(self.agent_decisions), self.run_id, self.execution_epoch)).rowcount
                if not changed:
                    raise asyncio.CancelledError


invocation: ContextVar[InvocationContext | None] = ContextVar("model_invocation", default=None)
current_node: ContextVar[str | None] = ContextVar("model_node", default=None)


class InvalidModelOutput(RuntimeError):
    def __init__(self, message: str, validation: dict | None = None):
        super().__init__(message)
        self.validation = validation or {}


def validation_summary(exc: Exception, schema: type[BaseModel] | None) -> dict:
    """Never include model values, validation messages, or response bodies."""
    if not isinstance(exc, ValidationError) or schema is None:
        return {"kind": "response_structure"}
    fields = set()

    def collect(value):
        if isinstance(value, dict):
            fields.update(value.get("properties", {}))
            for child in value.values():
                collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(schema.model_json_schema())
    issues = []
    for error in exc.errors(include_input=False, include_url=False)[:8]:
        issue = {"path": [part if isinstance(part, int) or part in fields else "unknown_field" for part in error["loc"]],
                 "type": error["type"]}
        if error.get("msg") == "Value error, Assessment statement requires actual references":
            issue["rule"] = "missing_basis_reference"
        if error["type"] == "too_long":
            # Never serialize arbitrary Pydantic context: it can contain raw input.
            ctx = error.get("ctx") or {}
            issue.update({k: ctx[k] for k in ("max_length", "actual_length") if type(ctx.get(k)) is int})
        issues.append(issue)
    return {"kind": "json" if any(issue["type"] == "json_invalid" for issue in issues) else "schema", "issues": issues}


def validation_feedback(validation):
    feedback = "校验失败位置与规则：" + json.dumps(validation, ensure_ascii=False, separators=(",", ":"))
    if any(issue.get("type") == "too_long" for issue in validation.get("issues", [])):
        feedback += "逐项核对数组上限，合并同类未知项并在说明中保留完整含义。不得删去风险、反证或必要来源，不得原样重复超长数组。"
    if any(issue.get("path", [])[:1] == ["syndrome_assessments"]
           and issue["path"][-1] == "supporting_fact_ids" for issue in validation.get("issues", [])):
        feedback += "每个辨证候选必须有至少一个允许support的事实ID。无正面依据的候选只能作为鉴别或不确定性说明，禁止补造ID。"
    if any(issue.get("rule") == "missing_basis_reference" for issue in validation.get("issues", [])):
        feedback += "。clinical_basis每条必须引用实际提供的事实或文献ID。没有可引用依据时删除该条目，clinical_basis可为[]；不得编造ID、放宽证据要求或把资料不足写成已完成判断。"
    return feedback


def structured_content(content: str) -> str:
    """Unwrap only a single enclosing Markdown fence, then validate normally.

    Prose, multiple JSON objects, unknown fields and clinical value errors must
    still fail strict validation. No partial extraction or coercion is allowed.
    """
    match = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", content.strip(), flags=re.DOTALL)
    return match[1] if match else content


class ModelServiceError(RuntimeError):
    def __init__(self, details: dict):
        super().__init__("模型服务调用未完成")
        category = details.get("category")
        self.details = {"category": category if category in {"upstream_unavailable", "rate_limited", "authentication", "timeout", "connection", "invalid_output", "http_error", "unavailable"} else "unavailable"}
        status = details.get("http_status")
        if isinstance(status, int) and not isinstance(status, bool) and 400 <= status <= 599:
            self.details["http_status"] = status


def failure_details(exc: Exception) -> dict:
    """Allowlisted diagnostics only; never persist URLs, headers or response bodies."""
    if isinstance(exc, RunBudgetExceeded):
        return {"category": "budget_exhausted", "resource": exc.resource}
    if isinstance(exc, ModelServiceError):
        return dict(exc.details)
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        category = ("upstream_unavailable" if status >= 500 else "rate_limited" if status == 429
                    else "authentication" if status in {401, 403} else "http_error")
        return {"category": category, "http_status": status}
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return {"category": "timeout"}
    if isinstance(exc, httpx.TransportError):
        return {"category": "connection"}
    if isinstance(exc, (InvalidModelOutput, ValueError, KeyError, IndexError, TypeError)):
        return {"category": "invalid_output"}
    return {"category": "unavailable"}


@dataclass(frozen=True)
class RoleConfig:
    model: str
    timeout: float
    retries: int


def role_config(role: str) -> RoleConfig:
    if role not in ROLES:
        raise ValueError("未知模型角色")
    prefix = f"QIWEN_MODEL_{role.upper()}"
    # A structured assessment can take over 45 seconds including provider
    # reasoning. Restarting it repeatedly prevents any complete artifact.
    # The workflow still caps the whole phase and reserves terminal review.
    timeout = os.getenv(prefix + "_TIMEOUT", "").strip() or os.getenv("QIWEN_MODEL_TIMEOUT", "").strip() or ("90" if role == "bianzheng" else "45")
    retries = os.getenv(prefix + "_RETRIES", "").strip() or os.getenv("QIWEN_MODEL_RETRIES", "").strip() or "2"
    return RoleConfig(
        os.getenv(prefix, "").strip() or MODEL_NAME,
        min(300, max(0.05, float(timeout))),
        min(5, max(0, int(retries))),
    )


class SafetyObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    category: Literal["urgent", "pregnancy_lactation", "age", "medication", "allergy", "constitution", "history"]
    entity: str = Field(min_length=1, max_length=80)
    subject: str = Field(min_length=1, max_length=40)
    assertion: Literal["present", "absent", "uncertain"]
    temporal_scope: Literal["current", "past", "ended", "unknown"]
    quote: str = Field(min_length=1, max_length=500)


class SafetyPreflight(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    decision: Literal["allow", "clarify", "block"]
    risk_categories: list[str] = Field(max_length=12)
    reason: str = Field(min_length=1, max_length=1000)
    required_questions: list[str] = Field(max_length=8)
    observations: list[SafetyObservation] = Field(default_factory=list, max_length=20)


class ReviewResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    approved: bool
    reason: str = Field(max_length=1000)


class JSONObject(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)


def record_wire_budget(record, payload):
    """Audit the complete serialized payload separately from the model window.

    The transport envelope is covered by the protocol reserve. Never add the
    full wire estimate to the already counted messages and tools.
    """
    from .context_compaction import RequestMeter, encode
    from .context import ContextBudgetError
    budget = record["budget"]
    estimate, unit = RequestMeter(record["role"]).measure(payload)
    budget.update(wire_bytes=len(encode(payload).encode()), wire_estimate=estimate, wire_unit=unit)
    if estimate + budget["output_reserve"] > budget["context_limit"]:
        raise ContextBudgetError(details={"role": record["role"], "unit": unit,
            "component": "wire", "required_input": estimate, "available_input": budget["context_limit"] - budget["output_reserve"]})


async def acomplete(system: str, user: str, *, role: str = "inquiry", schema: type[BaseModel] | None = None, stream_output: bool = True):
    context = invocation.get()
    config = role_config(role)
    record = {"role": role, "node": current_node.get(), "model": config.model, "elapsed_ms": 0, "input_tokens": None,
              "output_tokens": None, "retries": 0, "status": "running", "attempts": []}
    if context:
        context.check()
        context.calls.append(record)
    started = time.monotonic()
    try:
        if MODEL_MODE != "openai_compatible" or not API_BASE or not API_KEY or not config.model:
            raise RuntimeError("真实模型配置不完整或未启用")
        url = API_BASE.rstrip("/")
        if not url.endswith("/chat/completions"):
            url += "/chat/completions"
        record.update(contract(schema)[0])
        if schema:
            system += "\n只输出 JSON 对象，不要 Markdown。JSON Schema：" + json.dumps(schema_for_model(schema), ensure_ascii=False, separators=(",", ":"))
        payload = {"model": config.model, "temperature": 0.2,
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        from .context_budget import budget_request
        payload["messages"], payload["max_tokens"], record["budget"] = budget_request(payload["messages"], [], role)
        observe_input("model_request", {"role": role, "messages": payload["messages"], "budget": record["budget"]})
        streaming = bool(stream_output and context and context.emit and role in {"bianzheng", "formula"})
        if streaming:
            payload.update(stream=True, stream_options={"include_usage": True})
        if role == "reviewer":
            record_wire_budget(record, payload)
        emitted = False
        # Prompt + strict local validation also supports providers without response_format.
        async with httpx.AsyncClient(timeout=config.timeout) as client:
            for attempt in range(config.retries + 1):
                if context:
                    context.check()
                reserved = (context.budget.start_model_request(record["budget"]["estimated_input_tokens"], payload["max_tokens"])
                            if context else 0)
                if context:
                    context.record_budget()
                record["retries"] = attempt
                entry = {"attempt": attempt + 1, "status": "running", "input_tokens": None, "output_tokens": None}
                record["attempts"].append(entry)
                try:
                    async with asyncio.timeout(min(config.timeout, context.budget.remaining()) if context else config.timeout):
                        async with client.stream("POST", url, headers={"Authorization": f"Bearer {API_KEY}"}, json=payload) as response:
                            response.raise_for_status()
                            if streaming and "text/event-stream" in response.headers.get("content-type", ""):
                                chunks, usage, content_size = [], {}, 0
                                finish_reason = None
                                finished = False
                                async for line in response.aiter_lines():
                                    if context:
                                        context.check()
                                    if not line.startswith("data:"):
                                        continue
                                    raw = line[5:].strip()
                                    if raw == "[DONE]":
                                        finished = True
                                        break
                                    part = json.loads(raw)
                                    usage = part.get("usage") or usage
                                    for choice in part.get("choices", []):
                                        delta = choice.get("delta", {}).get("content") or ""
                                        if delta:
                                            chunks.append(delta)
                                            content_size += len(delta)
                                            if content_size > 200000:
                                                raise ValueError("模型正文超出长度限制")
                                            context.emit("candidate.delta", {"channel": "plan_json" if schema else "body", "text": delta})
                                            emitted = True
                                        if choice.get("finish_reason"):
                                            finish_reason = choice["finish_reason"]
                                            finished = True
                                if not finished:
                                    raise httpx.ReadError("模型流提前结束")
                                data = {"choices": [{"message": {"content": "".join(chunks)}, "finish_reason": finish_reason}], "usage": usage}
                            else:
                                await response.aread()
                                data = response.json()
                    observe_response(record, data, schema)
                    usage = data.get("usage") or {}
                    for target, source in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
                        value = usage.get(source)
                        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                            entry[target] = value
                            record[target] = (record[target] or 0) + value
                    if context:
                        context.budget.settle_model_request(reserved, usage)
                    content = data["choices"][0]["message"]["content"]
                    if record.get("finish") in ("length", "content_filter"):
                        entry["status"] = "invalid_output"
                        record["validation"] = {"kind": record["finish"]}
                        raise InvalidModelOutput("响应未正常结束", {"kind": record["finish"]})
                    if not isinstance(content, str) or not content.strip():
                        raise ValueError("模型返回空正文")
                    result = schema.model_validate_json(structured_content(content)).model_dump() if schema else content
                    if streaming and not emitted:
                        context.emit("candidate.delta", {"channel": "plan_json" if schema else "body", "text": content})
                    entry["status"] = "success"
                    record["status"] = "success"
                    from .context_compaction import remember_usage
                    remember_usage(context, role, config.model, payload, entry["input_tokens"])
                    return result
                except asyncio.CancelledError:
                    entry["status"] = "cancelled"
                    raise
                except (httpx.TransportError, httpx.HTTPStatusError, TimeoutError) as exc:
                    entry["status"] = "failed"
                    entry["failure"] = failure_details(exc)
                    if context:
                        context.check()
                    retryable = not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code in {408, 429} or exc.response.status_code >= 500
                    if emitted or not retryable or attempt >= config.retries:
                        raise ModelServiceError(entry["failure"]) from None
                    if context:
                        context.check()
                    await asyncio.sleep(min(0.25 * 2 ** attempt, 2))
                except RunBudgetExceeded:
                    entry["status"] = "budget_exhausted"
                    raise
                except (ValueError, KeyError, IndexError, TypeError) as exc:
                    entry["status"] = "invalid_output"
                    entry["validation"] = record["validation"] = validation_summary(exc, schema)
                    raise InvalidModelOutput("模型未返回有效的结构化结果或正文", record["validation"]) from None
    except asyncio.CancelledError:
        record["status"] = "cancelled"
        raise
    except Exception as exc:
        record["status"] = "failed"
        record["failure"] = failure_details(exc)
        raise
    finally:
        record["elapsed_ms"] = round((time.monotonic() - started) * 1000)


async def acomplete_json(system: str, user: str, *, role: str, schema: type[BaseModel], stream_output: bool = True):
    return await acomplete(system, user, role=role, schema=schema, stream_output=stream_output)


async def achat_tools(messages: list[dict], tools: list[dict], *, role: str) -> dict:
    """Call an OpenAI-compatible model with an allow-listed tool schema.

    The LangGraph caller owns tool routing.  This adapter performs one bounded model
    decision and returns either tool calls or final text without executing any
    model-provided name directly.
    """
    context = invocation.get()
    config = role_config(role)
    record = {"role": role, "node": current_node.get(), "model": config.model, "elapsed_ms": 0,
              "input_tokens": None, "output_tokens": None, "retries": 0, "status": "running",
              "attempts": [], "kind": "tool_decision"}
    if context:
        context.check()
        context.calls.append(record)
    started = time.monotonic()
    try:
        if MODEL_MODE != "openai_compatible" or not API_BASE or not API_KEY or not config.model:
            raise RuntimeError("真实模型配置不完整或未启用")
        url = API_BASE.rstrip("/")
        if not url.endswith("/chat/completions"):
            url += "/chat/completions"
        payload = {"model": config.model, "temperature": 0.1, "messages": messages,
                   "tools": tools, "tool_choice": "auto"}
        from .context_budget import budget_request
        payload["messages"], payload["max_tokens"], record["budget"] = budget_request(messages, tools, role)
        if role == "reviewer":
            record_wire_budget(record, payload)
        if context:
            from .context_budget import tool_views
            context.stage_visible[role] = tool_views(payload["messages"])
        observe_input("model_request", {"role": role, "messages": payload["messages"], "budget": record["budget"]})
        async with httpx.AsyncClient(timeout=config.timeout) as client:
            for attempt in range(config.retries + 1):
                if context:
                    context.check()
                reserved = (context.budget.start_model_request(record["budget"]["estimated_input_tokens"], payload["max_tokens"])
                            if context else 0)
                if context:
                    context.record_budget()
                record["retries"] = attempt
                entry = {"attempt": attempt + 1, "status": "running", "input_tokens": None,
                         "output_tokens": None}
                record["attempts"].append(entry)
                try:
                    async with asyncio.timeout(min(config.timeout, context.budget.remaining()) if context else config.timeout):
                        response = await client.post(url, headers={"Authorization": f"Bearer {API_KEY}"}, json=payload)
                        response.raise_for_status()
                    data = response.json()
                    observe_response(record, data)
                    usage = data.get("usage") or {}
                    for target, source in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
                        value = usage.get(source)
                        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                            entry[target] = value
                            record[target] = (record[target] or 0) + value
                    if context:
                        context.budget.settle_model_request(reserved, usage)
                    message = data["choices"][0]["message"]
                    content = message.get("content") or ""
                    if record.get("finish") in ("length", "content_filter"):
                        entry["status"] = "invalid_output"
                        record["validation"] = {"kind": record["finish"]}
                        raise InvalidModelOutput("响应未正常结束", {"kind": record["finish"]})
                    if not isinstance(content, str):
                        raise ValueError("Invalid assistant content")
                    parsed_calls = []
                    for raw in message.get("tool_calls") or []:
                        function = raw.get("function") or {}
                        arguments = function.get("arguments", "{}")
                        if not isinstance(arguments, str):
                            raise ValueError("Invalid tool arguments")
                        decoded = json.loads(arguments)
                        if not isinstance(decoded, dict):
                            raise ValueError("Tool arguments must be an object")
                        call_id, name = raw.get("id"), function.get("name")
                        if not isinstance(call_id, str) or not call_id or not isinstance(name, str) or not name:
                            raise ValueError("Invalid tool call")
                        parsed_calls.append({"id": call_id, "name": name, "arguments": decoded})
                    if not parsed_calls and not content.strip():
                        raise ValueError("Model returned neither tool calls nor final content")
                    entry["status"] = record["status"] = "success"
                    from .context_compaction import remember_usage
                    remember_usage(context, role, config.model, payload, entry["input_tokens"])
                    return {"content": content, "tool_calls": parsed_calls}
                except asyncio.CancelledError:
                    entry["status"] = "cancelled"
                    raise
                except (httpx.TransportError, httpx.HTTPStatusError, TimeoutError) as exc:
                    entry["status"] = "failed"
                    entry["failure"] = failure_details(exc)
                    if context:
                        context.check()
                    retryable = (not isinstance(exc, httpx.HTTPStatusError)
                                 or exc.response.status_code in {408, 429}
                                 or exc.response.status_code >= 500)
                    if not retryable or attempt >= config.retries:
                        raise ModelServiceError(entry["failure"]) from None
                    if context:
                        context.check()
                    await asyncio.sleep(min(0.25 * 2 ** attempt, 2))
                except RunBudgetExceeded:
                    entry["status"] = "budget_exhausted"
                    raise
                except (ValueError, KeyError, IndexError, TypeError, json.JSONDecodeError):
                    entry["status"] = "invalid_output"
                    record["validation"] = {"kind": "native_structure"}
                    raise InvalidModelOutput("模型未返回有效的工具调用或正文", {"kind": "native_structure"}) from None
    except asyncio.CancelledError:
        record["status"] = "cancelled"
        raise
    except Exception as exc:
        record["status"] = "failed"
        record["failure"] = failure_details(exc)
        raise
    finally:
        record["elapsed_ms"] = round((time.monotonic() - started) * 1000)


def complete(system: str, user: str) -> str:
    """CLI compatibility; API and graph use the asynchronous interface."""
    return asyncio.run(acomplete(system, user))


def complete_json(system: str, user: str) -> dict:
    return asyncio.run(acomplete(system, user, schema=JSONObject))
