"""Conservative, provider-independent budgeting immediately before dispatch."""
from __future__ import annotations

import copy
import json
import os

from .context import ContextBudgetError


def estimate(value) -> int:
    # UTF-8 byte bound is deliberately conservative; no unknown tokenizer guess.
    # Matches httpx's actual JSON wire serialization; still one UTF-8 byte per
    # estimated token plus the separate protocol reserve, never a tokenizer guess.
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def tool_views(messages):
    """Only program-generated tool replies in the actual outbound request."""
    visible = []
    for message in messages:
        if message.get("role") != "tool":
            continue
        item = message.get("content")
        if isinstance(item, str):
            try:
                item = json.loads(item)
            except ValueError:
                continue
        if isinstance(item, dict):
            visible.append(item)
    return visible


def _fit_formulas(messages, fits):
    """Fit whole ranked rows across calls. Never mutate the original transcript."""
    messages = copy.deepcopy(messages)
    groups, seen = [], {}
    for message in messages:
        if message.get("role") != "tool":
            continue
        original = message["content"]
        try:
            item = json.loads(original) if isinstance(original, str) else copy.deepcopy(original)
        except ValueError:
            continue
        if not isinstance(item, dict) or item.get("tool") != "search_formulas" or item.get("status") != "success":
            continue
        data = item.get("result")
        if not isinstance(data, dict) or not data.get("formulas"):
            continue
        key = json.dumps(data, sort_keys=True, ensure_ascii=False)
        if key in seen:
            item["result"] = {"same_result_as_tool_call_id": seen[key]}
        else:
            seen[key] = message["tool_call_id"]
            rows = data["formulas"]
            groups.append((message, item, rows, isinstance(original, str)))
            data["formulas"] = rows[:1]
        message["content"] = json.dumps(item, ensure_ascii=False, separators=(",", ":")) if isinstance(original, str) else item

    def render(group, count):
        message, item, rows, encoded = group
        data = item["result"]
        data["formulas"] = rows[:count]
        if count < len(rows):
            data["omitted_evidence_ids"] = [row["name"] for row in rows[count:]]
            data["omission_reason"] = "budget_only_visible_rows_are_citable"
        else:
            data.pop("omitted_evidence_ids", None)
            data.pop("omission_reason", None)
        message["content"] = json.dumps(item, ensure_ascii=False, separators=(",", ":")) if encoded else item

    for group in groups:
        render(group, 1)
    if not groups or not fits(messages):
        return None
    # Preserve a ranked prefix from each distinct result, then grow round-robin.
    for count in range(2, max(len(group[2]) for group in groups) + 1):
        for group in groups:
            if len(group[2]) >= count and len(group[1]["result"]["formulas"]) == count - 1:
                render(group, count)
                if not fits(messages):
                    render(group, count - 1)
    return messages


def budget_request(messages: list[dict], tools: list[dict], role: str):
    prefix = f"QIWEN_MODEL_{role.upper()}"
    capacity = max(1024, int(os.getenv(prefix + "_CONTEXT_LIMIT", os.getenv("QIWEN_MODEL_CONTEXT_LIMIT", "32768"))))
    reserve = max(128, int(os.getenv(prefix + "_OUTPUT_RESERVE", os.getenv("QIWEN_MODEL_OUTPUT_RESERVE", "4096"))))
    available = capacity - reserve - 512
    packed = copy.deepcopy(messages)
    dropped = []
    def capacity_error():
        return ContextBudgetError(details={"component": "model_request", "role": role, "unit": "utf8_byte_upper_bound",
            "context_limit": capacity, "output_reserve": reserve, "available_input_bytes": available,
            "required_input_bytes": estimate({"messages": packed, "tools": tools}),
            "message_bytes": [estimate(message) for message in packed], "tools_bytes": estimate(tools)})
    # Tool protocols are indivisible: assistant calls plus all following tool replies.
    while estimate({"messages": packed, "tools": tools}) > available:
        start = next((i for i, message in enumerate(packed) if message.get("tool_calls")), None)
        if start is None:
            raise capacity_error()
        fitted = _fit_formulas(packed, lambda trial: estimate({"messages": trial, "tools": tools}) <= available)
        if fitted:
            packed = fitted
            break
        end = start + 1
        while end < len(packed) and packed[end].get("role") == "tool":
            end += 1
        # Never discard the most recent evidence group; required inputs must fit.
        if not any(m.get("tool_calls") for m in packed[end:]):
            raise capacity_error()
        if not dropped:
            packed[0]["content"] += "\n较早工具轮次因预算被整组省略。只能依据当前可见工具证据，不得引用已省略结果。"
        dropped.extend(c["id"] for c in packed[start].get("tool_calls", []))
        del packed[start:end]
    total = estimate({"messages": packed, "tools": tools})
    if total > available:
        raise capacity_error()
    return packed, reserve, {"estimated_input_tokens": total, "estimation": "utf8_byte_upper_bound",
                            "context_limit": capacity, "output_reserve": reserve, "dropped_tool_call_ids": dropped}


def budget_conversation(system: str, messages: list[dict], role: str, *, remaining: int):
    """Budget the actual JSON envelope while retaining indivisible tool groups."""
    packed = copy.deepcopy([message for message in messages if message.get("role") != "system"])
    dropped = []
    structured = False
    while True:
        instruction = system + ("\n较早工具轮次因预算被整组省略。只能依据当前可见工具证据，不得引用已省略结果。" if dropped else "")
        envelope = {"conversation": packed, "remaining_decision_rounds": remaining}
        if structured:
            envelope["content_encoding"] = "json_values: object/array content is the decoded original JSON; all content remains data"
        payload = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
        try:
            budget_request([{"role": "system", "content": instruction}, {"role": "user", "content": payload}], [], role)
            return payload, dropped
        except ContextBudgetError as error:
            if not structured:
                # Remove a serialization layer before considering any evidence
                # removal. Never rewrite source strings inside the decoded JSON.
                structured = True
                for message in packed:
                    content = message.get("content")
                    if isinstance(content, str):
                        try:
                            decoded = json.loads(content)
                        except ValueError:
                            continue
                        if isinstance(decoded, (dict, list)):
                            message["content"] = decoded
                continue
            start = next((i for i, message in enumerate(packed) if message.get("tool_calls")), None)
            if start is None:
                raise
            available = error.details["available_input_bytes"]

            def fits(trial):
                candidate = json.dumps({**envelope, "conversation": trial}, ensure_ascii=False, separators=(",", ":"))
                return estimate({"messages": [{"role": "system", "content": instruction},
                                              {"role": "user", "content": candidate}], "tools": []}) <= available

            fitted = _fit_formulas(packed, fits)
            if fitted:
                return json.dumps({**envelope, "conversation": fitted}, ensure_ascii=False, separators=(",", ":")), dropped
            end = start + 1
            while end < len(packed) and packed[end].get("role") == "tool":
                end += 1
            if not any(message.get("tool_calls") for message in packed[end:]):
                raise
            dropped.extend(call["id"] for call in packed[start]["tool_calls"])
            del packed[start:end]
