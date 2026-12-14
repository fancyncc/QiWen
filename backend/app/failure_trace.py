"""Value-free model diagnostics. Never serialize provider errors or arbitrary keys."""
import hashlib
import json
from functools import lru_cache


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode(errors="replace")).hexdigest()[:16]


@lru_cache(maxsize=128)
def contract(schema):
    if not schema:
        return {}, frozenset()
    body = schema.model_json_schema()
    fields = set()
    def walk(value):
        if isinstance(value, dict):
            fields.update(value.get("properties", {}))
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(body)
    return {"schema": schema.__name__, "schema_revision": fingerprint(body)}, frozenset(fields)


def masked(value, schema):
    fields = contract(schema)[1]
    remaining = 100
    def visit(item, depth):
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or depth > 6:
            return "[limited]"
        if isinstance(item, dict):
            return {k if k in fields else f"?{i}": visit(v, depth + 1)
                    for i, (k, v) in enumerate(item.items()) if i < 40 and remaining > 0}
        if isinstance(item, list):
            return [visit(v, depth + 1) for v in item[:10] if remaining > 0]
        return type(item).__name__ + (f"[{len(item)}]" if isinstance(item, str) else "")
    return visit(value, 0)


def observe_response(record, data, schema=None):
    if not isinstance(data, dict):
        return
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return
    choice = choices[0]
    reason = choice.get("finish_reason")
    record["finish"] = reason if reason in ("length", "stop", "tool_calls", "content_filter", "function_call") else "unknown"
    usage = data.get("usage")
    details = usage.get("completion_tokens_details") if isinstance(usage, dict) else None
    if isinstance(details, dict) and type(details.get("reasoning_tokens")) is int:
        record["reasoning_tokens"] = details["reasoning_tokens"]
    message = choice.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        if isinstance(content, str):
            record["response_chars"] = len(content)
            try:
                content = json.loads(content)
            except json.JSONDecodeError as exc:
                # Expose the exact syntax location and punctuation, never text.
                record["json_offset"] = exc.pos
                record["json_structure"] = "".join(
                    ch if ch in '{}[],:"' else "*" for ch in content[max(0, exc.pos - 16):exc.pos + 16])
            except (ValueError, RecursionError):
                pass
        record["masked_output"] = masked(content, schema)
        if isinstance(message.get("tool_calls"), list):
            record["native_calls"] = len(message["tool_calls"])


def origin(exc):
    """Innermost application frame for each cause, without locals or error strings."""
    chain = []
    while exc and len(chain) < 5:
        row = {"exception": type(exc).__name__}
        tb = exc.__traceback__
        while tb:
            module = tb.tb_frame.f_globals.get("__name__", "")
            if module.startswith("app."):
                row.update(module=module, function=tb.tb_frame.f_code.co_name, line=tb.tb_lineno)
            tb = tb.tb_next
        chain.append(row)
        exc = exc.__cause__
    return chain
