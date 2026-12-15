"""Restricted three-perspective answer used when full review is unavailable.

A missing preflight, an unavailable reviewer or a failed specialist must never
collapse the turn into a bare notice. This module composes a deterministic,
dose-free summary of the perspectives that actually ran, and always closes with
explicit safety statements. It never selects a personal prescription and never
claims that individual suitability was checked.
"""
from __future__ import annotations

import re

REASONS = {
    "preflight_unavailable": "安全预审未能完成",
    "review_unavailable": "独立审查未能完成",
    "review_rejected": "独立审查未通过",
    "stage_failed": "专业阶段执行未完成",
}


def _clean(value, limit: int = 400) -> str:
    text = re.sub(r"[\r\n#]+", " ", str(value or "")).strip()
    text = re.sub(r"\s{2,}", " ", text)
    return text[:limit]


def _safe(values, *, limit: int = 6, width: int = 400) -> list[str]:
    """Drop dosing and duplicates; a limited answer never carries a recipe."""
    from ..safety import contains_dosing
    result: list[str] = []
    for value in values:
        text = _clean(value, width)
        if text and text not in result and not contains_dosing(text):
            result.append(text)
        if len(result) >= limit:
            break
    return result


def _payloads(data):
    from ..consultation.artifacts import active_artifacts
    return {artifact.expert: artifact for artifact in active_artifacts(data)}


def assessment_section(state: dict, payloads: dict, blocked=()) -> str:
    artifact = payloads.get("bianzheng")
    lines: list[str] = []
    if artifact is not None and artifact.artifact_id not in blocked:
        payload = artifact.payload
        lines += _safe([getattr(payload, "conclusion", "") or getattr(payload, "summary", "")], limit=1, width=1200)
        basis = _safe([item.statement for item in getattr(payload, "clinical_basis", [])], limit=3, width=300)
        if basis:
            lines.append("辨证依据：")
            lines += ["- " + item for item in basis]
        differentials = _safe([f"{item.name}：{item.explanation}" for item in getattr(payload, "differentials", [])],
                              limit=2, width=300)
        if differentials:
            lines.append("鉴别与判断条件：")
            lines += ["- " + item for item in differentials]
    if not lines:
        lines = _safe([state.get("diagnosis"), state.get("diagnosis_summary")], limit=1, width=1200)
    if not lines:
        symptoms = "、".join(state.get("symptoms") or [])
        lines = [f"本轮尚未取得辨证阶段结论；已记录的自述为：{symptoms}。" if symptoms
                 else "本轮尚未取得辨证阶段结论，也未记录到明确的症状描述。"]
    return "\n".join(lines)


def formula_section(state: dict, payloads: dict, blocked=()) -> str:
    artifact = payloads.get("formula")
    lines: list[str] = []
    if artifact is not None and artifact.artifact_id not in blocked:
        payload = artifact.payload
        candidate = getattr(payload, "candidate", None)
        if candidate is not None:
            name = _clean(getattr(candidate.plan, "name", ""), 80)
            lines.append(f"本轮形成的候选方剂为 **{name}**，仅作文献知识对照，未获个人用药批准。")
            lines.append("具体药材组成、用量与煎服方法本轮不展示，需由执业中医师结合面诊确定。")
        compared = _safe([f"条目对照：{row.name}。{row.fit_explanation}"
                          for row in getattr(payload, "compared_formulas", [])], limit=2, width=400)
        lines += compared
        lines += _safe([getattr(payload, "comparison", "") or getattr(payload, "selection_reason", "")],
                       limit=1, width=800)
    if not lines:
        # Never fall back to a plan that a stage failed to validate: the limited
        # summary only repeats names that were already accepted as artifacts.
        lines = ["本轮未取得可展示的方剂知识条目；选方依据仍需补齐，并由执业中医师核对。"]
    return "\n".join(lines)


def herb_section(state: dict, payloads: dict, blocked=()) -> str:
    from ..safety import contains_dosing
    artifact = payloads.get("herb")
    lines: list[str] = []
    if artifact is not None and artifact.artifact_id not in blocked:
        for check in getattr(artifact.payload, "herb_checks", [])[:6]:
            effect = _clean(getattr(check, "effect_explanation", ""), 200) or "条目功效未载"
            risks = _safe(list(getattr(check, "risk_notes", [])), limit=2, width=200)
            risk = "；".join(risks) or "条目禁忌未载，风险未知"
            line = f"- {_clean(check.name, 60)}：{effect}；{risk}"
            if not contains_dosing(line):
                lines.append(line)
    if not lines:
        from ..workflow import herb_reference_text, herb_references
        for row in herb_references(state)[:6]:
            text = herb_reference_text(row)
            if not contains_dosing(text):
                lines.append("- " + text)
    if not lines:
        lines = ["本轮未取得可展示的逐味本草条目；单味药知识、禁忌与配伍仍未核全，不能据此配用。"]
    return "\n".join(lines)


def pending_section(state: dict, payloads: dict) -> str:
    values: list[str] = []
    for artifact in payloads.values():
        values += list(getattr(artifact, "uncertainties", []) or [])
    values += list(state.get("analysis_questions") or [])
    values += list(state.get("manual_review_reasons") or [])
    lines = _safe(values, limit=6, width=300)
    return "\n".join("- " + item for item in lines) or "- 仍需执业中医师面诊核对四诊资料、既往病史与正在使用的药物。"


def safety_section(state: dict, reason_code: str, details) -> str:
    from ..workflow import public_safety_warnings
    reason = REASONS.get(reason_code, "本轮未完成完整审查")
    lines = [f"本轮为受限参考：{reason}，辨证、方剂与本草均未完成个人适用性核验。"]
    lines += _safe(list(details or []), limit=4, width=300)
    lines += list(public_safety_warnings(state))
    lines.append("如症状加重或出现新的不适，请及时就医。")
    return "\n".join("- " + item for item in dict.fromkeys(_clean(value, 300) for value in lines) if item)


def compose(state: dict, data: dict, *, reason_code: str, details=(), blocked=()) -> str:
    """Always return the three perspectives plus explicit limitations.

    blocked marks artifacts named by unresolved blocking review findings: their
    content is withheld, while the perspective itself is still shown.
    """
    payloads = _payloads(data)
    sections = [
        ("## 辨证结果（受限参考）", assessment_section(state, payloads, blocked)),
        ("## 方剂知识对照", formula_section(state, payloads, blocked)),
        ("## 本草核对", herb_section(state, payloads, blocked)),
        ("## 尚待确认的事项", pending_section(state, payloads)),
        ("## 安全说明", safety_section(state, reason_code, details)),
    ]
    return "\n\n".join(f"{title}\n\n{body}" for title, body in sections if str(body or "").strip())
