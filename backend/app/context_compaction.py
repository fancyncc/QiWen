"""Request-local budgeting. Never mutate the conversation or trust model-supplied limits."""
from __future__ import annotations

import json
import os
from functools import lru_cache


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def enabled(level):
    return os.getenv(f"QIWEN_COMPACTION_L{level}", "1").lower() not in {"0", "off", "false"}


def _parts(request):
    return tuple(encode(row).encode() for row in request["messages"]) + (encode(request.get("tools", [])).encode(),)


def remember_usage(context, role, model, payload, tokens):
    # Tiny usage reports from compatibility gateways are not useful calibration.
    if not context or type(tokens) is not int or tokens < 1024 or not model:
        return
    samples = context.measured_requests.setdefault((role, model), [])
    samples.append((tokens, _parts(payload)))
    del samples[:-3]


def _shared_bytes(left, right):
    """Exact prefix and non-overlapping suffix. Never extrapolate a bytes/token ratio."""
    if left == right:
        return len(left)
    limit = min(len(left), len(right))
    lo, hi = 0, limit
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if left[:mid] == right[:mid]:
            lo = mid
        else:
            hi = mid - 1
    prefix = lo
    lo, hi = 0, limit - prefix
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if left[-mid:] == right[-mid:]:
            lo = mid
        else:
            hi = mid - 1
    return prefix + lo


@lru_cache(maxsize=8)
def _local_tokenizer(path):
    # Deployment-provided tokenizer.json only. Never download a vocabulary on a request.
    from tokenizers import Tokenizer
    tokenizer = Tokenizer.from_file(path)
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return tokenizer


class RequestMeter:
    def __init__(self, role):
        prefix = f"QIWEN_MODEL_{role.upper()}"

        def setting(suffix, default=""):
            return os.getenv(prefix + suffix) or os.getenv("QIWEN_MODEL" + suffix) or default

        self.capacity = max(1024, int(setting("_CONTEXT_LIMIT", "32768")))
        self.reserve = max(128, int(setting("_OUTPUT_RESERVE", "4096")))
        self.margin = max(512, int(setting("_PROTOCOL_RESERVE", "512")))
        self.available = self.capacity - self.reserve - self.margin
        self.tokenizer = None
        path = setting("_TOKENIZER_PATH")
        if path and setting("_TOKENIZER_MODEL"):
            from .model import role_config
            try:
                if setting("_TOKENIZER_MODEL") == role_config(role).model:
                    self.tokenizer = _local_tokenizer(path)
            except Exception:
                # An unavailable or invalid local vocabulary cannot relax the guard.
                self.tokenizer = None
        self.unit = "local_tokenizer_estimate" if self.tokenizer else "utf8_byte_upper_bound"
        self.samples = ()
        if not self.tokenizer and os.getenv("QIWEN_MEASURED_CONTEXT", "1").lower() not in {"0", "false", "off"}:
            from .model import invocation, role_config
            ctx = invocation.get()
            if ctx and ctx.measured_requests and any(key[0] == role for key in ctx.measured_requests):
                self.samples = ctx.measured_requests.get((role, role_config(role).model), ())

    def measure(self, request):
        text = encode(request)
        if self.tokenizer is not None:
            return len(self.tokenizer.encode(text, add_special_tokens=False).ids), self.unit
        size = best = len(text.encode("utf-8"))
        if self.samples and "messages" in request:
            parts = _parts(request)
            for tokens, previous in self.samples:
                if parts[-1] != previous[-1]:
                    continue
                shared = len(parts[-1]) + sum(_shared_bytes(a, b) for a, b in zip(parts[:-1], previous[:-1]))
                # Retain the FULL old usage (even deleted blocks), count every
                # changed byte, and reserve extra room for tokenization at joins.
                best = min(best, tokens + size - shared + 128 * len(parts))
        return best, "provider_usage_plus_delta" if best < size else self.unit

    def count(self, request):
        return self.measure(request)[0]

    def level(self, size):
        return sum(size * 100 >= self.available * pct for pct in (60, 75, 90))


def compact_duplicates(messages):
    """Use only exact duplicates from the same batch. No dangling cross-batch references."""
    seen = {}
    saved = []
    for message in messages:
        if message.get("role") != "tool":
            seen.clear()
            continue
        raw = message.get("content")
        try:
            item = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            continue
        if not isinstance(item, dict) or item.get("status") != "success" or not message.get("tool_call_id"):
            continue
        if item.get("tool") not in {"search_formulas", "search_classics", "lookup_herb"} or not item.get("result"):
            continue
        key = (item["tool"], encode(item["result"]))
        if key not in seen:
            seen[key] = message["tool_call_id"]
            continue
        new = {**item, "result": {"same_result_as_tool_call_id": seen[key]}}
        if len(encode(new)) < len(encode(item)):
            message["content"] = encode(new) if isinstance(raw, str) else new
            saved.append(message["tool_call_id"])
    return saved


def tool_coverage(original, packed):
    before = [m["tool_call_id"] for m in original if m.get("role") == "tool"]
    visible, refs, omitted = [], [], []
    for msg in packed:
        if msg.get("role") != "tool":
            continue
        raw = msg.get("content")
        try:
            obj = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            obj = None
        data = obj.get("result") if isinstance(obj, dict) else None
        if isinstance(data, dict) and data.get("same_result_as_tool_call_id"):
            refs.append(msg["tool_call_id"])
        else:
            visible.append(msg["tool_call_id"])
        if isinstance(data, dict) and data.get("omitted_evidence_ids"):
            omitted.append(msg["tool_call_id"])
    return {"source_tools": len(before), "visible_tools": visible, "reference_only": refs,
            "partial_tools": omitted, "hidden_tools": [i for i in before if i not in visible + refs]}


def compact_history(recent, summaries, meter, measure):
    """Input is chronological. Only replace the old prefix covered by validated summaries."""
    size = measure(recent)
    kept = list(recent)
    covered = {sid for item in summaries for sid in item["source_message_ids"]}
    if meter.level(size) >= 2 and enabled(2):
        # Always retain the last two user turns, including intervening replies.
        turns = [i for i, row in enumerate(recent) if row["role"] == "user"]
        boundary = turns[-2] if len(turns) >= 2 else 0
        cut = 0
        for start, end in zip(turns, turns[1:]):
            if start != cut or end > boundary or not all(row["id"] in covered for row in recent[start:end]):
                break
            cut = end
        if cut and measure(recent[cut:]) < size:
            kept = recent[cut:]
    return kept, {"source_messages": len(recent), "exact_suffix_messages": len(kept),
                  "summary_versions": [s["summary_item_version_id"] for s in summaries],
                  "summarized_messages": len(recent) - len(kept), "complete_and_exact": len(kept) == len(recent)}


def _table(content):
    """Lossless tabular encoding for repeated records with identical keys."""
    rows = json.loads(content)
    if not isinstance(rows, list) or len(rows) < 2 or not isinstance(rows[0], dict):
        return content
    fields = list(rows[0])
    if not all(isinstance(row, dict) and list(row) == fields for row in rows):
        return content
    result = encode({"columns": fields, "rows": [list(row.values()) for row in rows]})
    return result if len(result.encode()) < len(content.encode()) else content


def profile_view(data, bundle):
    """Compare complete values including source and version before substituting a reference."""
    if not bundle or not isinstance(data, dict) or data.get("status") != "available":
        return data
    blocks = {i.id: i.content for i in bundle.items if i.required}
    if not {"profile", "patient-scope", "safety-facts"} <= blocks.keys():
        return data
    if json.loads(blocks["patient-scope"])["subject"] != data.get("subject"):
        return data
    result = dict(data)
    if data.get("profile") and data["profile"] == json.loads(blocks["profile"]):
        result.pop("profile")
        result["profile_ref"] = "patient_context.profile"
    existing = json.loads(blocks["safety-facts"])
    refs = []
    new = []
    for fact in data.get("confirmed_facts", []):
        if fact.get("id") and fact in existing:
            refs.append(fact["id"])
        else:
            new.append(fact)
    if refs:
        result["confirmed_facts"] = new
        result["confirmed_fact_ids_in_safety_facts"] = refs
    return result if len(encode(result).encode()) < len(encode(data).encode()) else data


def _structured_blocks(items):
    # Only decode fields produced by our own serializers. In particular, a
    # user's JSON-looking message, excerpt or quotation always remains text.
    structured = {"patient-scope", "symptom-sources", "safety-facts", "profile", "fact-catalog",
                  "inquiry-answers", "answer-readings", "observations", "inquiry-progress", "analysis-boundary"}
    result = []
    for index, item in enumerate(items):
        value = item.content
        if (index and item.required and item.id in structured) or (index == 0 and "上一轮问题" in item.kind):
            value = json.loads(value)
        result.append([item.id, item.kind, value])
    return {"columns": ["source_id", "kind", "content"], "rows": result}


def prepare_clinical(messages, bundle, role, *, system=None, remaining=None, tools=None):
    """Produce a request view from trusted blocks, never parse labels in patient text."""
    if bundle is None:
        return messages, {}
    from dataclasses import replace
    from .context import ContextBundle
    task = json.loads(messages[1]["content"])
    if task.get("patient_context") != bundle.render()[0]:
        raise ValueError("Clinical context binding changed")
    meter = RequestMeter(role)
    # Choose the clinical representation independently of previous wire usage.
    # Otherwise a successful compact request can cause the next one to expand
    # back into the original escaped text, destroying the common prefix.
    meter.samples = ()

    def measure(rows):
        if system is not None:
            body = encode({"conversation": rows[1:], "remaining_decision_rounds": remaining})
            rows = [{"role": "system", "content": system}, {"role": "user", "content": body}]
        return meter.count({"messages": rows, "tools": tools or []})

    initial = size = measure(messages)
    items = list(bundle.items)
    level = 0
    original = messages
    # Keep all authoritative blocks, and keep exact inquiry pairs even without a summary worker.
    for stage in (2, 3):
        if meter.level(size) < stage or not enabled(stage):
            continue
        trial = []
        for item in items:
            if stage == 2 and item.id == "episode-statements" and not item.required:
                # Remove only an exact suffix already present in protected question/answer blocks.
                text = item.content
                bindings = next((json.loads(i.content) for i in items if i.id == "inquiry-answers"), [])
                for binding in reversed(bindings):
                    answer = binding.get("answer", "")
                    if binding.get("answer_ref"):
                        answer = items[0].content
                        if "上一轮问题" in items[0].kind:
                            answer = json.loads(answer)["answer"]
                    if not answer or not text.endswith("；" + answer):
                        break
                    text = text[:-(len(answer) + 1)]
                item = replace(item, content=text)
            if stage == 3:
                if item.summary_sources:
                    # Derived background can never substitute for current facts or authorize release.
                    continue
                if item.required and item.id in {"inquiry-answers", "answer-readings", "observations", "fact-catalog", "safety-facts"}:
                    item = replace(item, content=_table(item.content))
            trial.append(item)
        text, _ = ContextBundle(trial).render()
        candidate = [original[0], {**original[1], "content": encode({**task, "patient_context": text})}, *original[2:]]
        new_size = measure(candidate)
        if stage == 3:
            nested = encode({**task, "patient_context": _structured_blocks(trial)})
            alternative = [original[0], {**original[1], "content": nested}, *original[2:]]
            nested_size = measure(alternative)
            if nested_size < new_size:
                candidate, new_size = alternative, nested_size
        if new_size < size:
            messages, items, size, level = candidate, trial, new_size, stage
    return messages, {"clinical_before": initial, "clinical_after": size, "clinical_level": level,
                      "clinical_blocks": len(items), "required_blocks": sum(i.required for i in items),
                      "omitted_summaries": len(bundle.items) - len(items)}
