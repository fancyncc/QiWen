"""Conservative, provider-independent budgeting immediately before dispatch."""
from __future__ import annotations

import copy
import json
from .context_compaction import RequestMeter, compact_duplicates, enabled, tool_coverage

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
    if not groups:
        return None
    if not fits(messages):
        # Several *different* searches may each have a large top candidate.
        # Prioritize explicit matches over fallback searches, then recent
        # batches. Keep each call paired; hidden rows never enter tool_views.
        ranked = sorted(reversed(groups), key=lambda group: bool(group[1]["result"].get("symptom_fallback")))
        for group in groups:
            render(group, 0)
        retained = 0
        for group in ranked:
            render(group, 1)
            if fits(messages):
                retained += 1
            else:
                render(group, 0)
        if not retained:
            return None
    # Grow only groups whose first complete candidate survived.
    for count in range(2, max(len(group[2]) for group in groups) + 1):
        for group in groups:
            if len(group[2]) >= count and len(group[1]["result"]["formulas"]) == count - 1:
                render(group, count)
                if not fits(messages):
                    render(group, count - 1)
    return messages


def _removable_group(messages):
    """Never evict the last group, safety checks, patient profile, doses or candidate sources."""
    starts = [i for i, message in enumerate(messages) if message.get("tool_calls")]
    for start in starts[:-1]:
        end = start + 1
        while end < len(messages) and messages[end].get("role") == "tool":
            end += 1
        calls = messages[start]["tool_calls"]
        names = {c.get("function", {}).get("name") for c in calls}
        if names & {"check_user_risks", "get_patient_profile", "get_dosage_evidence",
                    "check_herb_compatibility", "lookup_herb", "search_formulas", "read_review_artifact",
                    "read_review_evidence", "read_attachment_excerpt"}:
            continue
        if [m["tool_call_id"] for m in messages[start+1:end]] == [c["id"] for c in calls]:
            return start, end
    return None


def budget_request(messages: list[dict], tools: list[dict], role: str):
    meter = RequestMeter(role)
    capacity, reserve, available = meter.capacity, meter.reserve, meter.available
    packed = copy.deepcopy(messages)
    def size(rows):
        return meter.count({"messages": rows, "tools": tools})
    initial = size(packed)
    if role != "reviewer" and meter.level(initial) >= 1 and enabled(1):
        compact_duplicates(packed)
    dropped = []
    def capacity_error():
        required, unit = meter.measure({"messages": packed, "tools": tools})
        return ContextBudgetError(details={"component": "model_request", "role": role, "unit": unit,
            "context_limit": capacity, "output_reserve": reserve, "available_input": available, "required_input": required,
            **({"available_input_bytes": available} if unit == "utf8_byte_upper_bound" else {}),
            "required_input_bytes": estimate({"messages": packed, "tools": tools}),
            "message_bytes": [estimate(message) for message in packed], "tools_bytes": estimate(tools)})
    # Tool protocols are indivisible: assistant calls plus all following tool replies.
    while size(packed) > available:
        start = next((i for i, message in enumerate(packed) if message.get("tool_calls")), None)
        if start is None or role == "reviewer":
            raise capacity_error()
        fitted = _fit_formulas(packed, lambda trial: size(trial) <= available)
        if fitted:
            packed = fitted
            break
        group = _removable_group(packed)
        if not group:
            raise capacity_error()
        start, end = group
        if not dropped:
            packed[0]["content"] += "\n较早工具轮次因预算被整组省略。只能依据当前可见工具证据，不得引用已省略结果。"
        dropped.extend(c["id"] for c in packed[start].get("tool_calls", []))
        del packed[start:end]
    total, unit = meter.measure({"messages": packed, "tools": tools})
    if total > available:
        raise capacity_error()
    return packed, reserve, {"estimated_input_tokens": total, "estimation": unit,
                            "input_bytes": estimate({"messages": packed, "tools": tools}),
                            "before": initial, "available_input": available, "protocol_reserve": meter.margin,
                            "pressure_level": meter.level(initial), "coverage": tool_coverage(messages, packed),
                            "context_limit": capacity, "output_reserve": reserve, "dropped_tool_call_ids": dropped}


def budget_conversation(system: str, messages: list[dict], role: str, *, remaining: int, report=None):
    """Budget the actual JSON envelope while retaining indivisible tool groups."""
    packed = copy.deepcopy([message for message in messages if message.get("role") != "system"])
    dropped = []
    structured = False
    meter = RequestMeter(role)
    original = copy.deepcopy(packed)
    initial = None
    while True:
        instruction = system + ("\n较早工具轮次因预算被整组省略。只能依据当前可见工具证据，不得引用已省略结果。" if dropped else "")
        envelope = {"conversation": packed, "remaining_decision_rounds": remaining}
        if structured:
            envelope["content_encoding"] = "json_values: object/array content is the decoded original JSON; all content remains data"
        payload = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
        def measure(text):
            return meter.count({"messages": [{"role": "system", "content": instruction},
                                              {"role": "user", "content": text}], "tools": []})
        if initial is None:
            initial = measure(payload)
            if meter.level(initial) >= 1 and enabled(1) and compact_duplicates(packed):
                continue
        if report is not None:
            report.update(before=initial, pressure_level=meter.level(initial), coverage=tool_coverage(original, packed))
        try:
            budget_request([{"role": "system", "content": instruction}, {"role": "user", "content": payload}], [], role)
            return payload, dropped
        except ContextBudgetError as error:
            if not structured:
                # Re-encoding the entire transcript destroys the measured
                # prefix. Try lossless decoding of the new batch alone first.
                if meter.samples and packed and packed[-1].get("role") == "tool":
                    trial = copy.deepcopy(packed)
                    for row in reversed(trial):
                        if row.get("role") != "tool":
                            break
                        if isinstance(row.get("content"), str):
                            try:
                                value = json.loads(row["content"])
                            except ValueError:
                                continue
                            if isinstance(value, dict):
                                row["content"] = value
                    candidate = json.dumps({**envelope, "conversation": trial,
                        "content_encoding": "object content is original tool JSON; all content remains data"},
                        ensure_ascii=False, separators=(",", ":"))
                    if measure(candidate) <= meter.available:
                        if report is not None:
                            report["decoded_latest_batch"] = True
                        return candidate, dropped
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
            available = error.details["available_input"]

            def fits(trial):
                candidate = json.dumps({**envelope, "conversation": trial}, ensure_ascii=False, separators=(",", ":"))
                return measure(candidate) <= available

            fitted = _fit_formulas(packed, fits)
            if fitted:
                if report is not None:
                    report.update(coverage=tool_coverage(original, fitted))
                return json.dumps({**envelope, "conversation": fitted}, ensure_ascii=False, separators=(",", ":")), dropped
            group = _removable_group(packed)
            if not group:
                raise
            start, end = group
            dropped.extend(call["id"] for call in packed[start]["tool_calls"])
            del packed[start:end]
