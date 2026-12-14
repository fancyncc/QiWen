"""Clinical-facing explanations shared by both consultation modes.

These helpers select stored clinical prose; they never infer a syndrome or
promote a prescription. Numerical references live in a separate source layer.
"""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .prescription_reference import dose_free


class SyndromeAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    assessment_id: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=200)
    supporting_fact_ids: list[str] = Field(min_length=1, max_length=40,
        description="每个候选均必填，至少一个允许support的fact_id。只有反证或未知时不列该候选，改写入鉴别或不确定性。")
    opposing_fact_ids: list[str] = Field(default_factory=list, max_length=40)
    evidence_ids: list[str] = Field(default_factory=list, max_length=30)
    uncertainties: list[str] = Field(default_factory=list, max_length=20)


class ConstitutionAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    label: Literal["平和质", "气虚质", "阳虚质", "阴虚质", "痰湿质", "湿热质", "血瘀质", "气郁质", "特禀质"]
    assessment_method: Literal["conversation_analysis"] = "conversation_analysis"
    assessment_status: Literal["provisional", "supported", "insufficient"]
    basis_fact_ids: list[str] = Field(max_length=40)
    uncertainties: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def require_basis(self):
        if self.assessment_status != "insufficient" and not self.basis_fact_ids:
            raise ValueError("Constitution analysis requires factual sources")
        return self


class PortraitProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    proposal_id: str = Field(min_length=1, max_length=64)
    user_id: str = Field(min_length=1, max_length=64)
    base_profile_version_id: str = Field(min_length=1, max_length=64)
    constitution_assessments: list[ConstitutionAssessment] = Field(min_length=1, max_length=9)
    source_fact_version_ids: list[str] = Field(min_length=1, max_length=64)
    proposal_hash: str = Field(pattern="^[0-9a-f]{64}$")


class KnowledgeAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query_id: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(max_length=2500)
    status: Literal["supported", "insufficient_evidence", "conflict"]
    evidence_ids: list[str] = Field(max_length=30)

    @model_validator(mode="after")
    def supported_source(self):
        if self.status == "supported" and (not self.answer.strip() or not self.evidence_ids):
            raise ValueError("Knowledge answer requires actual evidence")
        return self


class BasisClaim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, json_schema_extra={
        "description": "每条依据至少引用一个实际提供的支持事实、反证事实或文献ID；全部为空时不得生成该条目。无可引用依据时clinical_basis应为[]，不得编造引用。",
        "anyOf": [{"properties": {key: {"minItems": 1}}, "required": [key]}
                  for key in ("supporting_fact_ids", "opposing_fact_ids", "evidence_ids")],
    })
    statement: str = Field(min_length=1, max_length=1000)
    supporting_fact_ids: list[str] = Field(default_factory=list, max_length=10)
    opposing_fact_ids: list[str] = Field(default_factory=list, max_length=40)
    evidence_ids: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def sourced(self):
        if not self.supporting_fact_ids and not self.opposing_fact_ids and not self.evidence_ids:
            raise ValueError("Assessment statement requires actual references")
        return self


class DifferentialClaim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=200)
    supporting_fact_ids: list[str] = Field(default_factory=list, max_length=10)
    opposing_fact_ids: list[str] = Field(default_factory=list, max_length=10)
    unknown_items: list[str] = Field(default_factory=list, max_length=5)
    explanation: str = Field(max_length=1000)


class ClinicalAssessmentFields(BaseModel):
    syndrome_assessments: list[SyndromeAssessment] = Field(default_factory=list, max_length=6,
        description="平行辨证候选及各自依据；不标记主要、首选或推荐方向；证据不足可为空")
    constitution_assessments: list[ConstitutionAssessment] = Field(default_factory=list, max_length=9,
        description="独立中医体质分析提议，不是当前证候，不因用户问定义就认定其体质")
    supporting_fact_ids: list[str] = Field(default_factory=list, max_length=40,
        description="支持判断的当前对象、当前病程肯定事实ID；只能引用患者上下文实际提供的事实，不能引用否认、未知或其他对象")
    opposing_fact_ids: list[str] = Field(default_factory=list, max_length=40,
        description="反证或待核对事实的实际ID；必须保留原始否认、未知及对象范围")
    clinical_basis: list[BasisClaim] = Field(default_factory=list, max_length=6,
        description="逐项解释已确认症状与病机的联系，不只罗列症状，不把未报告当作否认")
    differentials: list[DifferentialClaim] = Field(default_factory=list, max_length=3,
        description="主要鉴别证候、支持或欠缺的实际依据，未问到的资料保持未知")
    treatment_principle: str = Field(default="", max_length=300, description="与初步辨证对应的治法，不含药物剂量或服法")


def assessment_text(artifact: dict) -> str:
    parts = [artifact.get("conclusion", "")]
    for title, values in (("辨证依据与病机", artifact.get("clinical_basis", [])),
                          ("鉴别与判断条件", artifact.get("differentials", []))):
        values = [dose_free(value if isinstance(value, str) else value.get("statement", value.get("name", "") + "：" + value.get("explanation", ""))) for value in values]
        if any(values):
            parts.extend(["### " + title, "\n".join("- " + value for value in values if value)])
    principle = dose_free(artifact.get("treatment_principle", ""))
    if principle:
        parts.extend(["### 治法", principle])
    for item in artifact.get("knowledge_answers", []):
        parts.extend(["### " + item["question"], item["answer"] or "本轮未取得足以回答该知识问题的证据。"])
    return "\n\n".join(part for part in parts if part)


ASSESSMENT_STYLE = (
    "conclusion概括已知依据、平行候选及局限，不设主次、首选或推荐证候。具体候选填写syndrome_assessments，逐项绑定真实支持、反对事实和证据。"
    "体质分析另填constitution_assessments，不能把当前证候当长期体质；不足时留空。已能初步分析时必须填写clinical_basis、differentials、treatment_principle："
    "clinical_basis逐项解释实际症状为何支持病机（资料允许时至少两组），不能只说这些症状支持某证；differentials解释一至两个鉴别方向及区分条件；"
    "treatment_principle只写治法原则，不写方名和药物，选方由后续方剂专家处理；具体局限写uncertainties。未询问的热象等不能声称未见或不存在，只能写尚未确认。"
    "不将未报告的舌质、脉象、体质或过敏史当作事实，不以缺少脉象为由抹去已有辨证。"
    "已有舌脉描述必须承接；仅缺细项时具体指出缺什么，不能笼统声称缺乏舌象脉象。"
    "不把检索命中、程序状态、专家运行情况作为辨证结论，不输出内部思维链。"
    "古籍原句仅在实际取得并核对的证据支持时引用，否则说明临床依据即可。"
)
FORMULA_STYLE = (
    "选方说明须写治法、该方与已确认症状的对应、与其他候选的区别和适用条件；"
    "只展示原方及有明确原文依据的加减，并说明文献条件与当前未知项；禁止自行组合新方或将多份文献的加减拼成原方。"
    "组成与剂量由独立处方卡承载，comparison/rationale 不含数值剂量或服法。"
    "避免只写候选生成完成、审查通过、信息不足或需复核。"
    "若该方只覆盖辨证的一部分，明确不能覆盖的环节，不得声称全面对证。"
    "含有毒药材的方不能通过本轮未经临床批准的处方参考提供，不得因为含有怕冷等单个共有表现就选用急危重症方。"
)


def formula_explanation(state: dict) -> str:
    return dose_free(state.get("formula_reasoning", "")) or dose_free(
        state.get("agent_artifacts", {}).get("formula", {}).get("comparison", ""))


def herb_explanation(state: dict) -> str:
    artifact = state.get("agent_artifacts", {}).get("herb", {}) or state.get("herb_review", {})
    analysis = dose_free(artifact.get("clinical_review", ""))
    actions = [dose_free(value) for value in artifact.get("required_actions", [])]
    problems = [dose_free(value) for value in artifact.get("problems", [])]
    parts = [analysis, *("需处理：" + value for value in dict.fromkeys(problems) if value),
             *("建议：" + value for value in dict.fromkeys(actions) if value)]
    return "\n\n".join(value for value in parts if value)


def selection_advice(state: dict, reference: dict | None) -> str:
    explanation = formula_explanation(state)
    from .consultation_followup import answer_preferences
    if answer_preferences(state).get("comparison_only"):
        return (explanation or "当前没有可核验的方剂资料。") + "\n\n仅作知识对照，未判断个人适用性。"
    if reference:
        return ("**参考方：" + reference["name"] + "**\n\n"
                + (explanation or "方剂条目主治：" + reference.get("indication", "")
                   + "。仍需结合本次辨证确认适用条件。")
                + "\n\n具体组成、出处和限制见下方独立处方参考。")
    unresolved = state.get("safety_errors", [])
    from .safety import mentioned_herbs
    from .safety_context import applicable_facts
    allergies = "、".join([state.get("profile", {}).get("allergies", ""),
        *[f["entity"] for f in applicable_facts({"facts": [], "subject": "unknown", **state.get("safety_state", {})}) if f.get("category") == "allergy" and f.get("assertion") == "present"]])
    hidden = "候选涉及尚未解决的风险，药材清单已隐藏。" if unresolved or mentioned_herbs(allergies) else ""
    return (explanation + "\n\n" if explanation else "") + hidden + (
        "当前尚不能形成可执行的个人处方。具体药材或剂量涉及尚未解决的安全或来源问题，需医师核对；"
        "上述辨证和治法可供面诊时参考。")
