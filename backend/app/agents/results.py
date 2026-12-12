"""Small, allowlisted observations for actionable tool recovery."""
import asyncio
from pydantic import ValidationError


class ToolDenied(ValueError):
    pass


class ToolRepeated(ValueError):
    pass


def success_fields(result):
    status = "success"
    if isinstance(result, dict):
        trace = result.get("retrieval_trace", {})
        outcome = trace.get("outcome", result.get("status"))
        if outcome == "evidence_budget_exhausted":
            return {"outcome": "evidence_budget_exhausted", "error_code": "evidence_budget_exhausted", "retryable": False}
        if outcome in {"timeout", "model_unavailable", "dependency_error", "index_empty", "corpus_empty", "source_changed"}:
            return {"outcome": "dependency_unavailable", "error_code": outcome,
                    "retryable": trace.get("retryable", True) is True and outcome in {"timeout", "dependency_error", "model_unavailable"}}
        if (result.get("status") in {"no_match", "no_source_match"} or result.get("found") is False
                or any(key in result and result[key] == [] for key in ("documents", "formulas", "evidence"))):
            status = "no_match"
    return {"outcome": status, "error_code": None, "retryable": False}


def failure_fields(exc):
    from ..attachment_evidence import AttachmentAccessDenied
    if isinstance(exc, (ToolDenied, AttachmentAccessDenied)):
        code, feedback = "access_denied", "此工具或资料不在本轮授权范围，请使用允许的证据。"
    elif isinstance(exc, ToolRepeated):
        code, feedback = "repeat_limit", "相同调用已重复，请使用已有结果或结束，不得换措辞绕过限制。"
    elif isinstance(exc, ValidationError):
        code, feedback = "invalid_arguments", "参数未通过 Schema 校验，请按工具定义修正参数。"
    elif isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        code, feedback = "timeout", "工具超时，请说明证据缺口，不要重复同一失败请求。"
    else:
        code, feedback = "dependency_unavailable", "工具依赖不可用，请保留已有证据并说明限制。"
    return {"outcome": "failed", "error_code": code, "retryable": code in {"timeout", "dependency_unavailable"}, "feedback": feedback}
