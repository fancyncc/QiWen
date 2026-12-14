"""Versioned, exact addresses for a single immutable reviewer input."""
import re

from ..model import InvalidModelOutput
from ..consultation.contracts import package_hash
from ..failure_trace import fingerprint

VERSION = 2


def _keys(prefix, ids):
    keys = {f"{prefix}{i}": key for i, key in enumerate(ids, 1)}
    if len(set(ids)) != len(ids) or keys.keys() & set(ids):
        raise InvalidModelOutput("Ambiguous review identity")
    return keys


def evidence_keys(package):
    return _keys("E", [e.evidence_id for e in package.evidence])


def addresses(package):
    return {"evidence": evidence_keys(package),
            "fact": _keys("F", [f.fact_id for f in package.facts]),
            "artifact": _keys("A", [a.artifact_id for a in package.artifacts]),
            "draft": _keys("D", [package.draft.draft_id])}

# Only original clinical fields visible in the projection or its authorized tools.
HIDDEN = {
    "scope": {"profile_sha256", "facts_sha256", "inquiry_sha256"},
    "draft": {"run_id", "answer_candidate_id", "scope_sha256", "content_sha256", "created_at",
              "supersedes_draft_id", "body_markdown"},
    "fact": {"logical_fact_id", "version_no"},
}


def targets(package):
    result = {}
    def add(kind, key, obj):
        if (kind, key) in result:
            raise InvalidModelOutput("Duplicate review target")
        result[kind, key] = obj.model_dump()
    add("scope", package.scope.scope_sha256, package.scope)
    add("draft", package.draft.draft_id, package.draft)
    for kind, values, key in (("fact", package.facts, "fact_id"), ("evidence", package.evidence, "evidence_id"),
                              ("artifact", package.artifacts, "artifact_id"), ("inquiry", package.pending_questions, "question_id")):
        for value in values:
            add(kind, getattr(value, key), value)
    if package.candidate:
        add("candidate", package.candidate.candidate_id, package.candidate)
    return result


def roots(kind, obj):
    # No suffix search or fallback. An artifact's payload is also the logical
    # root of the corresponding expert tool result. Both addresses are declared.
    if kind == "artifact":
        mapping = {k: k for k in ("artifact_status", "expert", "payload")}
        for field in obj["payload"]:
            if field in obj or field in mapping:
                continue
            mapping[field] = "payload/" + field
        return mapping
    if kind == "candidate":
        return {k: k for k in ("plan", "candidate_id", "plan_sha256")}
    return {k: k for k in obj if k not in HIDDEN.get(kind, set())}


def resolve(kind, obj, path):
    if path == "":
        return path
    if not path.startswith("/") or len(path) > 300:
        raise ValueError
    first, *rest = path[1:].split("/")
    # Protocol v2: the D1 sections table has two explicit addresses. Both
    # resolve against the full draft, never the projected table or a shard.
    if kind == "draft" and first == "payload" and rest[:1] == ["sections"]:
        first, *rest = rest
    prefix = roots(kind, obj).get(first)
    if not prefix:
        raise ValueError
    parts = [*prefix.split("/"), *rest]
    node = obj
    for part in parts:
        if isinstance(node, list) and re.fullmatch(r"0|[1-9][0-9]*", part):
            node = node[int(part)]
        elif isinstance(node, dict) and re.fullmatch(r"[a-z][a-z0-9_]*", part):
            node = node[part]
        else:
            raise ValueError
    return "/" + "/".join(parts)


def bind(package, attempt, report):
    if (attempt.run_id != package.run_id or attempt.package_id != package.package_id
            or attempt.package_sha256 != package.package_sha256 or package_hash(package) != package.package_sha256):
        raise InvalidModelOutput("Review snapshot changed")
    objects = targets(package)
    facts = {f.fact_id for f in package.facts}
    evidence = {e.evidence_id for e in package.evidence}
    index = addresses(package)
    keys = index["evidence"]
    normalized, mappings = [], []
    for i, p in enumerate(report.findings):
        target = index.get(p.target_kind, {}).get(p.target_id, p.target_id)
        cited_facts = [index["fact"].get(key, key) for key in p.fact_ids]
        citations = [keys.get(key, key) for key in p.evidence_ids]
        obj = objects.get((p.target_kind, target))
        for field, valid in (("target_id", obj is not None), ("fact_ids", set(cited_facts) <= facts),
                             ("evidence_ids", set(citations) <= evidence)):
            if not valid:
                raise InvalidModelOutput("Review finding references invisible material", {"kind": "review_binding",
                    "issues": [{"path": ["findings", i, field], "type": "not_in_snapshot"}]})
        if p.target_revision != obj.get("revision"):
            raise InvalidModelOutput("Review finding references a different revision", {"kind": "review_binding",
                "issues": [{"path": ["findings", i, "target_revision"], "type": "stale_revision"}]})
        try:
            pointer = resolve(p.target_kind, obj, p.field_path)
        except (ValueError, IndexError, KeyError, TypeError):
            raise InvalidModelOutput("Review finding has an invalid field path", {"kind": "review_pointer",
                "issues": [{"path": ["findings", i, "field_path"], "type": "unknown_address"}]}) from None
        normalized.append(type(p).model_validate({**p.model_dump(), "field_path": pointer,
            "target_id": target, "fact_ids": cited_facts, "evidence_ids": citations}))
        mappings.append({"index": i, "kind": p.target_kind, "ref": fingerprint(target),
                         "evidence": [fingerprint(key) for key in citations],
                         "revision": p.target_revision, "submitted": p.field_path, "canonical": pointer})
    return normalized, {"version": VERSION, "snapshot": package.package_sha256, "mappings": mappings,
                        "index": {alias: fingerprint(key) for table in index.values() for alias, key in table.items()}}
