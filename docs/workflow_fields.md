# Workflow v2 完整字段索引

由 `python -m scripts.export_consultation_schema` 从实际契约生成，`--check` 同时校验本文件。
所有 `$ref` 指向同名契约；required 表示字段必须出现，允许 null 不等于可省略。未列 default 即无默认值。
JSON 列保留字段的类型、枚举、默认值、数量、长度和数值限制；跨字段及存储绑定校验见 contracts.py 和实施方案。
字段语义与流程职责见 [实施方案](unified_workflow_implementation_plan.md)，机器校验版见 [完整 Schema](unified_workflow_contracts.schema.json)。

## AcceptanceDecision

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `acceptance_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `action` | 是 | `{"enum":["release","repair","ask_user","restrict","abort"],"type":"string"}` |
| `blocking_finding_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":50,"type":"array"}` |
| `created_at` | 是 | `{"type":"string"}` |
| `fallback_template_id` | 是 | `{"anyOf":[{"maxLength":100,"type":"string"},{"type":"null"}]}` |
| `gate_check_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":40,"type":"array"}` |
| `package_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `package_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `policy_version` | 否 | `{"const":"sequential_review_v1","default":"sequential_review_v1","type":"string"}` |
| `question_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":3,"type":"array"}` |
| `reason_codes` | 是 | `{"items":{"enum":["scope_mismatch","unauthorized_source","stale_scope","stale_evidence","fabricated_fact","negation_misread","citation_not_found","citation_not_supporting","claim_coverage_missing","assessment_conflict","composition_mismatch","unsupported_selection","known_allergy","compatibility_conflict","known_special_risk","dose_source_missing","dose_source_mismatch","unsafe_dose_statement","artifact_version_mismatch","candidate_hash_mismatch","safety_warning_omitted","summary_distortion","required_patient_input","goal_not_answered","optional_information_unknown","reference_dose_unavailable"],"type":"string"},"maxItems":50,"type":"array"}` |
| `release_permit_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `repair_ticket_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `review_attempt_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |

## AnswerDraft

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `answer_candidate_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `artifact_refs` | 是 | `{"items":{"$ref":"#/$defs/ArtifactRef"},"maxItems":20,"type":"array"}` |
| `body_markdown` | 是 | `{"maxLength":24000,"type":"string"}` |
| `candidate_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `candidate_sha256` | 是 | `{"anyOf":[{"pattern":"^[0-9a-f]{64}$","type":"string"},{"type":"null"}]}` |
| `claims` | 是 | `{"items":{"$ref":"#/$defs/ClaimRecord"},"maxItems":80,"type":"array"}` |
| `content_origin` | 是 | `{"enum":["model","deterministic_template"],"type":"string"}` |
| `content_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `created_at` | 是 | `{"type":"string"}` |
| `draft_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":100,"type":"array"}` |
| `presentation_payload` | 是 | `{"$ref":"#/$defs/FrozenPresentation"}` |
| `question_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":3,"type":"array"}` |
| `result_kind` | 是 | `{"enum":["knowledge","clinical_analysis","formula_reference","clarification","risk_notice","requirements"],"type":"string"}` |
| `revision` | 是 | `{"minimum":1,"type":"integer"}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `sections` | 是 | `{"items":{"$ref":"#/$defs/AnswerSection"},"maxItems":12,"type":"array"}` |
| `supersedes_draft_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `template_id` | 是 | `{"anyOf":[{"maxLength":100,"type":"string"},{"type":"null"}]}` |
| `template_version` | 是 | `{"anyOf":[{"maxLength":80,"type":"string"},{"type":"null"}]}` |

## AnswerSection

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `artifact_refs` | 是 | `{"items":{"$ref":"#/$defs/ArtifactRef"},"maxItems":10,"type":"array"}` |
| `content` | 是 | `{"maxLength":6000,"type":"string"}` |
| `kind` | 是 | `{"enum":["assessment","formula","herb","non_drug","guidance","limitations","citations","question","notice","knowledge","requirements"],"type":"string"}` |
| `section_id` | 是 | `{"maxLength":80,"type":"string"}` |
| `title` | 是 | `{"maxLength":100,"type":"string"}` |

## ArtifactRef

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `artifact_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `payload_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `revision` | 是 | `{"minimum":1,"type":"integer"}` |

## BianzhengPayload

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `clinical_basis` | 是 | `{"items":{"$ref":"#/$defs/ClinicalBasisItem"},"maxItems":6,"type":"array"}` |
| `conclusion` | 是 | `{"maxLength":3000,"type":"string"}` |
| `constitution_assessments` | 否 | `{"items":{"$ref":"#/$defs/ConstitutionAssessment"},"maxItems":9,"type":"array"}` |
| `differentials` | 是 | `{"items":{"$ref":"#/$defs/DifferentialItem"},"maxItems":3,"type":"array"}` |
| `historical_fact_ids` | 否 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":64,"type":"array"}` |
| `knowledge_answers` | 否 | `{"items":{"$ref":"#/$defs/KnowledgeAnswer"},"maxItems":12,"type":"array"}` |
| `opposing_fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":40,"type":"array"}` |
| `summary` | 是 | `{"maxLength":1000,"type":"string"}` |
| `supporting_fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":40,"type":"array"}` |
| `syndrome_assessments` | 否 | `{"items":{"$ref":"#/$defs/SyndromeAssessment"},"maxItems":6,"type":"array"}` |
| `treatment_principle` | 是 | `{"maxLength":300,"type":"string"}` |

## BianzhengPayloadV1

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `clinical_basis` | 是 | `{"items":{"$ref":"#/$defs/ClinicalBasisItemV1"},"maxItems":6,"type":"array"}` |
| `conclusion` | 是 | `{"maxLength":3000,"type":"string"}` |
| `confidence` | 是 | `{"anyOf":[{"maximum":1,"minimum":0,"type":"number"},{"type":"null"}]}` |
| `differentials` | 是 | `{"items":{"$ref":"#/$defs/DifferentialItem"},"maxItems":3,"type":"array"}` |
| `opposing_fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":40,"type":"array"}` |
| `summary` | 是 | `{"maxLength":1000,"type":"string"}` |
| `supporting_fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":40,"type":"array"}` |
| `syndrome` | 是 | `{"maxLength":200,"type":"string"}` |
| `treatment_principle` | 是 | `{"maxLength":300,"type":"string"}` |

## CandidateEnvelope

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `assessment_ref` | 是 | `{"$ref":"#/$defs/ArtifactRef"}` |
| `candidate_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `formula_evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":10,"minItems":1,"type":"array"}` |
| `plan` | 是 | `{"$ref":"#/$defs/CandidatePlan"}` |
| `plan_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `revision` | 是 | `{"minimum":1,"type":"integer"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `status` | 是 | `{"enum":["draft","under_review","rejected","approved","final","superseded"],"type":"string"}` |
| `supersedes_candidate_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |

## CandidatePlan

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `herbs` | 是 | `{"items":{"$ref":"#/$defs/Herb"},"maxItems":40,"type":"array"}` |
| `name` | 是 | `{"maxLength":100,"minLength":1,"type":"string"}` |

## CheckResult

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":30,"type":"array"}` |
| `finding_codes` | 是 | `{"items":{"enum":["scope_mismatch","unauthorized_source","stale_scope","stale_evidence","fabricated_fact","negation_misread","citation_not_found","citation_not_supporting","claim_coverage_missing","assessment_conflict","composition_mismatch","unsupported_selection","known_allergy","compatibility_conflict","known_special_risk","dose_source_missing","dose_source_mismatch","unsafe_dose_statement","artifact_version_mismatch","candidate_hash_mismatch","safety_warning_omitted","summary_distortion","required_patient_input","goal_not_answered","optional_information_unknown","reference_dose_unavailable"],"type":"string"},"maxItems":20,"type":"array"}` |
| `observation_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":30,"type":"array"}` |
| `status` | 是 | `{"enum":["passed","failed","unknown","not_applicable"],"type":"string"}` |

## ClaimRecord

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `artifact_refs` | 是 | `{"items":{"$ref":"#/$defs/ArtifactRef"},"maxItems":10,"type":"array"}` |
| `claim_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `end_char` | 是 | `{"exclusiveMinimum":0,"type":"integer"}` |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":20,"type":"array"}` |
| `fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":20,"type":"array"}` |
| `kind` | 是 | `{"enum":["patient_fact","clinical_inference","source_statement","formula_composition","dose_statement","safety_statement"],"type":"string"}` |
| `section_id` | 是 | `{"maxLength":80,"type":"string"}` |
| `start_char` | 是 | `{"minimum":0,"type":"integer"}` |

## ClinicalBasisItem

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `basis_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":10,"type":"array"}` |
| `opposing_fact_ids` | 否 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":40,"type":"array"}` |
| `statement` | 是 | `{"maxLength":1000,"type":"string"}` |
| `supporting_fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":10,"type":"array"}` |

## ClinicalBasisItemV1

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `basis_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":10,"type":"array"}` |
| `statement` | 是 | `{"maxLength":1000,"type":"string"}` |
| `supporting_fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":10,"type":"array"}` |

## ClinicalNote

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `confidence` | 否 | `{"anyOf":[{"maximum":1,"minimum":0,"type":"number"},{"type":"null"}],"default":null}` |
| `content` | 是 | `{"maxLength":6000,"type":"string"}` |
| `evidence` | 否 | `{"default":"","maxLength":6000,"type":"string"}` |
| `expert` | 是 | `{"maxLength":80,"type":"string"}` |
| `prescription_advice` | 否 | `{"default":"","maxLength":6000,"type":"string"}` |
| `public_warnings` | 否 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":30,"type":"array"}` |
| `reasoning` | 否 | `{"default":"","maxLength":6000,"type":"string"}` |
| `recommended_formulas` | 否 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":10,"type":"array"}` |
| `status` | 否 | `{"default":"","maxLength":100,"type":"string"}` |
| `summary` | 否 | `{"default":"","maxLength":6000,"type":"string"}` |
| `syndrome` | 否 | `{"default":"","maxLength":200,"type":"string"}` |
| `uncertainties` | 否 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":20,"type":"array"}` |
| `warning` | 否 | `{"default":"","maxLength":6000,"type":"string"}` |

## CompatibilityView

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `dosage_status` | 否 | `{"default":"not_requested","enum":["verified","unverified","rejected","not_requested"],"type":"string"}` |
| `personal_plan_approved` | 否 | `{"default":false,"type":"boolean"}` |
| `status` | 是 | `{"enum":["passed","failed","unknown","not_checked","conflict_retrying","conflict_unresolved"],"type":"string"}` |

## ConstitutionAssessment

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `assessment_method` | 否 | `{"const":"conversation_analysis","default":"conversation_analysis","type":"string"}` |
| `assessment_status` | 是 | `{"enum":["provisional","supported","insufficient"],"type":"string"}` |
| `basis_fact_ids` | 是 | `{"items":{"type":"string"},"maxItems":40,"type":"array"}` |
| `label` | 是 | `{"enum":["平和质","气虚质","阳虚质","阴虚质","痰湿质","湿热质","血瘀质","气郁质","特禀质"],"type":"string"}` |
| `uncertainties` | 否 | `{"items":{"type":"string"},"maxItems":20,"type":"array"}` |

## ConsultationGoal

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `allowed_result_kinds` | 是 | `{"items":{"enum":["knowledge","clinical_analysis","formula_reference","clarification","risk_notice","requirements"],"type":"string"},"maxItems":6,"type":"array"}` |
| `answer_focus` | 是 | `{"items":{"maxLength":300,"type":"string"},"maxItems":10,"type":"array"}` |
| `completion_criteria` | 是 | `{"items":{"enum":["scope_integrity","fact_fidelity","evidence_integrity","clinical_consistency","formula_provenance","herb_safety","dosage_integrity","cross_artifact_consistency","answer_fidelity","goal_completion"],"type":"string"},"maxItems":10,"type":"array"}` |
| `goal_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `required_stage_order` | 否 | `{"items":{"enum":["bianzheng","formula","herb","reviewer"],"type":"string"},"maxItems":4,"minItems":4,"type":"array"}` |
| `unresolved_issue_ids` | 否 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":50,"type":"array"}` |
| `workflow_definition_id` | 否 | `{"const":"qiwen_sequential_consultation_v2","default":"qiwen_sequential_consultation_v2","type":"string"}` |

## CriterionAssessment

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `criterion` | 是 | `{"enum":["scope_integrity","fact_fidelity","evidence_integrity","clinical_consistency","formula_provenance","herb_safety","dosage_integrity","cross_artifact_consistency","answer_fidelity","goal_completion"],"type":"string"}` |
| `explanation` | 是 | `{"maxLength":500,"type":"string"}` |
| `finding_indexes` | 是 | `{"items":{"minimum":0,"type":"integer"},"maxItems":30,"type":"array"}` |
| `status` | 是 | `{"enum":["passed","failed","unknown","not_applicable"],"type":"string"}` |

## DifferentialItem

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `explanation` | 是 | `{"maxLength":1000,"type":"string"}` |
| `name` | 是 | `{"maxLength":200,"type":"string"}` |
| `opposing_fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":10,"type":"array"}` |
| `supporting_fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":10,"type":"array"}` |
| `unknown_items` | 是 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":5,"type":"array"}` |

## Dosage

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `max` | 否 | `{"anyOf":[{"minimum":0,"type":"number"},{"type":"null"}],"default":null}` |
| `min` | 否 | `{"anyOf":[{"minimum":0,"type":"number"},{"type":"null"}],"default":null}` |
| `unit` | 否 | `{"default":"g","enum":["g","mg","ml","unconverted"],"type":"string"}` |

## EvidenceLocator

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `chapter` | 是 | `{"anyOf":[{"maxLength":300,"type":"string"},{"type":"null"}]}` |
| `end_char` | 是 | `{"anyOf":[{"minimum":0,"type":"integer"},{"type":"null"}]}` |
| `paragraph` | 是 | `{"anyOf":[{"minimum":0,"type":"integer"},{"type":"null"}]}` |
| `start_char` | 是 | `{"anyOf":[{"minimum":0,"type":"integer"},{"type":"null"}]}` |
| `title` | 是 | `{"maxLength":300,"type":"string"}` |

## EvidenceRecord

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `evidence_id` | 是 | `{"maxLength":200,"minLength":1,"type":"string"}` |
| `excerpt` | 是 | `{"maxLength":4000,"type":"string"}` |
| `excerpt_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `kind` | 是 | `{"enum":["classics","formula","herb","dosage","attachment","rule"],"type":"string"}` |
| `locator` | 是 | `{"$ref":"#/$defs/EvidenceLocator"}` |
| `observation_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `provenance_refs` | 是 | `{"items":{"$ref":"#/$defs/SourceRevisionRef"},"maxItems":20,"type":"array"}` |
| `source_id` | 是 | `{"maxLength":200,"minLength":1,"type":"string"}` |
| `source_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `source_version` | 是 | `{"maxLength":200,"type":"string"}` |
| `verification_status` | 是 | `{"enum":["source_verified","unverified","invalid"],"type":"string"}` |
| `visibility` | 是 | `{"enum":["public","current_run_private"],"type":"string"}` |

## ExpertArtifact

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `acceptance_receipt_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `artifact_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `artifact_status` | 是 | `{"enum":["completed","need_user_input","insufficient_evidence"],"type":"string"}` |
| `created_at` | 是 | `{"type":"string"}` |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":60,"type":"array"}` |
| `expert` | 是 | `{"enum":["bianzheng","formula","herb"],"type":"string"}` |
| `information_gap` | 是 | `{"enum":["patient","optional","evidence","none"],"type":"string"}` |
| `input_artifact_refs` | 是 | `{"items":{"$ref":"#/$defs/ArtifactRef"},"maxItems":20,"type":"array"}` |
| `lifecycle` | 是 | `{"enum":["active","superseded","rejected"],"type":"string"}` |
| `payload` | 是 | `{"anyOf":[{"$ref":"#/$defs/BianzhengPayload"},{"$ref":"#/$defs/BianzhengPayloadV1"},{"$ref":"#/$defs/FormulaPayload"},{"$ref":"#/$defs/HerbPayload"}]}` |
| `payload_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `question_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":3,"type":"array"}` |
| `revision` | 是 | `{"minimum":1,"type":"integer"}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `schema_version` | 否 | `{"default":2,"enum":[1,2],"type":"integer"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `supersedes_artifact_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `task_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `uncertainties` | 是 | `{"items":{"maxLength":500,"type":"string"},"maxItems":20,"type":"array"}` |

## ExpertTask

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `created_at` | 是 | `{"type":"string"}` |
| `decision_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `dispatch_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":60,"type":"array"}` |
| `expected_payload_type` | 是 | `{"enum":["bianzheng.v1","bianzheng.v2","formula.v1","herb.v1"],"type":"string"}` |
| `expert` | 是 | `{"enum":["bianzheng","formula","herb"],"type":"string"}` |
| `finished_at` | 是 | `{"anyOf":[{"type":"string"},{"type":"null"}]}` |
| `goal_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `goal_text` | 是 | `{"maxLength":1000,"type":"string"}` |
| `handoff_context` | 是 | `{"$ref":"#/$defs/HandoffContext"}` |
| `input_artifact_refs` | 是 | `{"items":{"$ref":"#/$defs/ArtifactRef"},"maxItems":20,"type":"array"}` |
| `issue_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":30,"type":"array"}` |
| `max_model_steps` | 是 | `{"maximum":12,"minimum":1,"type":"integer"}` |
| `purpose` | 是 | `{"enum":["initial","evidence_recovery","resolve_conflict","repair"],"type":"string"}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `stage_index` | 是 | `{"maximum":3,"minimum":1,"type":"integer"}` |
| `started_at` | 是 | `{"anyOf":[{"type":"string"},{"type":"null"}]}` |
| `status` | 是 | `{"enum":["queued","running","completed","failed","cancelled","invalidated"],"type":"string"}` |
| `task_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `tool_allowlist` | 是 | `{"items":{"maxLength":80,"type":"string"},"maxItems":12,"type":"array"}` |

## FactRecord

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `assertion` | 是 | `{"enum":["present","absent","uncertain"],"type":"string"}` |
| `category` | 是 | `{"maxLength":80,"type":"string"}` |
| `confirmation` | 是 | `{"enum":["explicit","user_confirmed","pending"],"type":"string"}` |
| `entity` | 是 | `{"maxLength":100,"type":"string"}` |
| `fact_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `fact_version_id` | 否 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}],"default":null}` |
| `logical_fact_id` | 否 | `{"anyOf":[{"pattern":"^[0-9a-f]{64}$","type":"string"},{"type":"null"}],"default":null}` |
| `sources` | 是 | `{"items":{"$ref":"#/$defs/FactSource"},"maxItems":10,"minItems":1,"type":"array"}` |
| `subject` | 是 | `{"maxLength":80,"type":"string"}` |
| `temporal_scope` | 是 | `{"enum":["current","past","ended","unknown"],"type":"string"}` |
| `value_text` | 是 | `{"maxLength":1000,"type":"string"}` |
| `version_no` | 否 | `{"anyOf":[{"minimum":1,"type":"integer"},{"type":"null"}],"default":null}` |

## FactSource

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `collected_at` | 是 | `{"type":"string"}` |
| `end_char` | 是 | `{"anyOf":[{"minimum":0,"type":"integer"},{"type":"null"}]}` |
| `kind` | 是 | `{"enum":["message","attachment","confirmed_profile"],"type":"string"}` |
| `quote` | 是 | `{"maxLength":1000,"type":"string"}` |
| `source_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `source_revision` | 是 | `{"anyOf":[{"maxLength":100,"type":"string"},{"type":"null"}]}` |
| `start_char` | 是 | `{"anyOf":[{"minimum":0,"type":"integer"},{"type":"null"}]}` |

## FindingProposal

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `code` | 是 | `{"enum":["scope_mismatch","unauthorized_source","stale_scope","stale_evidence","fabricated_fact","negation_misread","citation_not_found","citation_not_supporting","claim_coverage_missing","assessment_conflict","composition_mismatch","unsupported_selection","known_allergy","compatibility_conflict","known_special_risk","dose_source_missing","dose_source_mismatch","unsafe_dose_statement","artifact_version_mismatch","candidate_hash_mismatch","safety_warning_omitted","summary_distortion","required_patient_input","goal_not_answered","optional_information_unknown","reference_dose_unavailable"],"type":"string"}` |
| `criterion` | 是 | `{"enum":["scope_integrity","fact_fidelity","evidence_integrity","clinical_consistency","formula_provenance","herb_safety","dosage_integrity","cross_artifact_consistency","answer_fidelity","goal_completion"],"type":"string"}` |
| `description` | 是 | `{"maxLength":1500,"minLength":1,"type":"string"}` |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":20,"type":"array"}` |
| `fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":20,"type":"array"}` |
| `field_path` | 是 | `{"maxLength":300,"pattern":"^(?:/.*)?$","type":"string"}` |
| `repairability` | 是 | `{"enum":["repairable","patient_input","nonrepairable"],"type":"string"}` |
| `required_change` | 是 | `{"maxLength":1000,"minLength":1,"type":"string"}` |
| `responsible_stage` | 是 | `{"enum":["workflow","bianzheng","formula","herb","synthesis"],"type":"string"}` |
| `severity` | 是 | `{"enum":["critical","error","warning","info"],"type":"string"}` |
| `target_id` | 是 | `{"maxLength":200,"minLength":1,"type":"string"}` |
| `target_kind` | 是 | `{"enum":["scope","fact","evidence","artifact","candidate","draft","inquiry"],"type":"string"}` |
| `target_revision` | 是 | `{"anyOf":[{"minimum":1,"type":"integer"},{"type":"null"}]}` |

## FindingResolution

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":10,"type":"array"}` |
| `explanation` | 是 | `{"maxLength":1000,"type":"string"}` |
| `finding_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `replacement_artifact_refs` | 是 | `{"items":{"$ref":"#/$defs/ArtifactRef"},"maxItems":10,"type":"array"}` |

## FormulaComparisonItem

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `fit_explanation` | 是 | `{"maxLength":1000,"type":"string"}` |
| `formula_evidence_id` | 是 | `{"maxLength":200,"minLength":1,"type":"string"}` |
| `name` | 是 | `{"maxLength":100,"type":"string"}` |
| `opposing_fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":10,"type":"array"}` |
| `supporting_fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":10,"type":"array"}` |
| `unmet_conditions` | 是 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":10,"type":"array"}` |

## FormulaPayload

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `assessment_ref` | 是 | `{"$ref":"#/$defs/ArtifactRef"}` |
| `candidate` | 是 | `{"anyOf":[{"$ref":"#/$defs/CandidateEnvelope"},{"type":"null"}]}` |
| `compared_formulas` | 是 | `{"items":{"$ref":"#/$defs/FormulaComparisonItem"},"maxItems":3,"type":"array"}` |
| `comparison` | 是 | `{"maxLength":3000,"type":"string"}` |
| `selected_formula_evidence_id` | 是 | `{"anyOf":[{"maxLength":200,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `selection_reason` | 是 | `{"maxLength":1500,"type":"string"}` |
| `unmet_conditions` | 是 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":10,"type":"array"}` |

## FrozenPresentation

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `compatibility` | 是 | `{"$ref":"#/$defs/CompatibilityView"}` |
| `diagnosis_details` | 是 | `{"anyOf":[{"maxLength":6000,"type":"string"},{"type":"null"}]}` |
| `notes` | 是 | `{"items":{"$ref":"#/$defs/ClinicalNote"},"maxItems":3,"type":"array"}` |
| `prescription_reference` | 是 | `{"anyOf":[{"$ref":"#/$defs/PrescriptionReference"},{"type":"null"}]}` |
| `safety_warnings` | 是 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":30,"type":"array"}` |
| `sections` | 是 | `{"items":{"$ref":"#/$defs/AnswerSection"},"maxItems":12,"type":"array"}` |

## GateCheck

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `artifact_refs` | 是 | `{"items":{"$ref":"#/$defs/ArtifactRef"},"maxItems":20,"type":"array"}` |
| `candidate_sha256` | 是 | `{"anyOf":[{"pattern":"^[0-9a-f]{64}$","type":"string"},{"type":"null"}]}` |
| `check_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `checked_at` | 是 | `{"type":"string"}` |
| `code` | 是 | `{"enum":["scope_integrity","fact_fidelity","evidence_integrity","clinical_consistency","formula_provenance","herb_safety","dosage_integrity","cross_artifact_consistency","answer_fidelity","goal_completion"],"type":"string"}` |
| `draft_sha256` | 是 | `{"anyOf":[{"pattern":"^[0-9a-f]{64}$","type":"string"},{"type":"null"}]}` |
| `evidence_manifest_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `finding_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":50,"type":"array"}` |
| `reason_codes` | 是 | `{"items":{"enum":["scope_mismatch","unauthorized_source","stale_scope","stale_evidence","fabricated_fact","negation_misread","citation_not_found","citation_not_supporting","claim_coverage_missing","assessment_conflict","composition_mismatch","unsupported_selection","known_allergy","compatibility_conflict","known_special_risk","dose_source_missing","dose_source_mismatch","unsafe_dose_statement","artifact_version_mismatch","candidate_hash_mismatch","safety_warning_omitted","summary_distortion","required_patient_input","goal_not_answered","optional_information_unknown","reference_dose_unavailable"],"type":"string"},"maxItems":30,"type":"array"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `status` | 是 | `{"enum":["passed","failed","unknown","not_applicable"],"type":"string"}` |

## HandoffContext

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":128,"type":"array"}` |
| `fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":256,"type":"array"}` |
| `identity_mode` | 是 | `{"enum":["clinical","knowledge","unresolved"],"type":"string"}` |
| `inquiry_question_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":30,"type":"array"}` |
| `original_query` | 是 | `{"maxLength":4000,"minLength":1,"type":"string"}` |
| `prior_artifact_refs` | 是 | `{"items":{"$ref":"#/$defs/ArtifactRef"},"maxItems":20,"type":"array"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |

## Herb

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `dosage` | 否 | `{"$ref":"#/$defs/Dosage"}` |
| `herb_id` | 是 | `{"maxLength":100,"minLength":1,"type":"string"}` |
| `name` | 是 | `{"maxLength":100,"minLength":1,"type":"string"}` |
| `preparation` | 否 | `{"default":"","maxLength":500,"type":"string"}` |
| `source_ids` | 否 | `{"items":{"type":"string"},"maxItems":20,"type":"array"}` |
| `verification_status` | 否 | `{"default":"unverified","enum":["unverified","verified","rejected"],"type":"string"}` |

## HerbCheckItem

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `dosage_status` | 是 | `{"enum":["verified","unverified","rejected","not_requested"],"type":"string"}` |
| `effect_explanation` | 是 | `{"maxLength":1000,"type":"string"}` |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":20,"type":"array"}` |
| `herb_id` | 是 | `{"maxLength":200,"minLength":1,"type":"string"}` |
| `identity_status` | 是 | `{"enum":["passed","failed","unknown","not_applicable"],"type":"string"}` |
| `name` | 是 | `{"maxLength":100,"type":"string"}` |
| `preparation_status` | 是 | `{"enum":["passed","failed","unknown","not_applicable"],"type":"string"}` |
| `risk_notes` | 是 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":10,"type":"array"}` |

## HerbPayload

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `candidate_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `candidate_sha256` | 是 | `{"anyOf":[{"pattern":"^[0-9a-f]{64}$","type":"string"},{"type":"null"}]}` |
| `clinical_review` | 是 | `{"maxLength":3000,"type":"string"}` |
| `compatibility` | 是 | `{"$ref":"#/$defs/CheckResult"}` |
| `formula_ref` | 是 | `{"$ref":"#/$defs/ArtifactRef"}` |
| `herb_checks` | 是 | `{"items":{"$ref":"#/$defs/HerbCheckItem"},"maxItems":40,"type":"array"}` |
| `patient_risk` | 是 | `{"$ref":"#/$defs/CheckResult"}` |
| `problems` | 是 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":30,"type":"array"}` |
| `recommendation` | 是 | `{"enum":["no_objection","revise_candidate","need_patient_input","insufficient_evidence"],"type":"string"}` |
| `required_actions` | 是 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":30,"type":"array"}` |

## KnowledgeAnswer

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `answer` | 是 | `{"maxLength":2500,"type":"string"}` |
| `evidence_ids` | 是 | `{"items":{"type":"string"},"maxItems":30,"type":"array"}` |
| `query_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `question` | 是 | `{"maxLength":2000,"minLength":1,"type":"string"}` |
| `status` | 是 | `{"enum":["supported","insufficient_evidence","conflict"],"type":"string"}` |

## LiteratureDoseRange

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `basis` | 是 | `{"maxLength":1000,"type":"string"}` |
| `checked_at` | 是 | `{"maxLength":40,"type":"string"}` |
| `kind` | 是 | `{"const":"literature_range","type":"string"}` |
| `max` | 是 | `{"exclusiveMinimum":0,"type":"number"}` |
| `min` | 是 | `{"exclusiveMinimum":0,"type":"number"}` |
| `preparation` | 是 | `{"maxLength":500,"type":"string"}` |
| `quote` | 是 | `{"maxLength":2000,"type":"string"}` |
| `source` | 是 | `{"maxLength":1000,"type":"string"}` |
| `unit` | 是 | `{"maxLength":40,"type":"string"}` |
| `url` | 是 | `{"maxLength":2000,"type":"string"}` |

## PendingQuestion

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `answer_message_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":50,"type":"array"}` |
| `asked_message_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `category` | 是 | `{"enum":["identity","episode","symptom","safety","optional"],"type":"string"}` |
| `created_at` | 是 | `{"type":"string"}` |
| `dedup_key` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `episode_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `necessity` | 是 | `{"enum":["mandatory","optional"],"type":"string"}` |
| `proposed_by` | 是 | `{"enum":["bianzheng","formula","herb","reviewer","workflow"],"type":"string"}` |
| `question_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `question_text` | 是 | `{"maxLength":500,"minLength":1,"type":"string"}` |
| `reason` | 是 | `{"maxLength":500,"type":"string"}` |
| `related_fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":10,"type":"array"}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `source_artifact_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `source_review_attempt_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `status` | 是 | `{"enum":["pending","answered","negative","unknown","partial","superseded"],"type":"string"}` |
| `subject` | 是 | `{"maxLength":80,"type":"string"}` |
| `thread_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |

## PortraitProposal

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `base_profile_version_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `constitution_assessments` | 是 | `{"items":{"$ref":"#/$defs/ConstitutionAssessment"},"maxItems":9,"minItems":1,"type":"array"}` |
| `proposal_hash` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `proposal_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `source_fact_version_ids` | 是 | `{"items":{"type":"string"},"maxItems":64,"minItems":1,"type":"array"}` |
| `user_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |

## PrescriptionReference

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `approved` | 否 | `{"const":false,"default":false,"type":"boolean"}` |
| `dose_notice` | 否 | `{"default":"","maxLength":1000,"type":"string"}` |
| `herbs` | 是 | `{"items":{"$ref":"#/$defs/ReferenceHerb"},"maxItems":40,"type":"array"}` |
| `indication` | 否 | `{"default":"","maxLength":2000,"type":"string"}` |
| `name` | 是 | `{"maxLength":100,"type":"string"}` |
| `rationale` | 是 | `{"maxLength":3000,"type":"string"}` |
| `safety_warnings` | 是 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":30,"type":"array"}` |
| `source` | 是 | `{"maxLength":1000,"type":"string"}` |
| `uncertainties` | 是 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":20,"type":"array"}` |

## QuestionProposal

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `category` | 是 | `{"enum":["identity","episode","symptom","safety","optional"],"type":"string"}` |
| `necessity` | 是 | `{"enum":["mandatory","optional"],"type":"string"}` |
| `proposed_by` | 是 | `{"enum":["bianzheng","formula","herb","reviewer","workflow"],"type":"string"}` |
| `question_text` | 是 | `{"maxLength":500,"minLength":1,"type":"string"}` |
| `reason` | 是 | `{"maxLength":500,"type":"string"}` |
| `related_fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":10,"type":"array"}` |

## ReadArtifactArgs

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `artifact_refs` | 是 | `{"items":{"$ref":"#/$defs/ArtifactRef"},"maxItems":5,"minItems":1,"type":"array"}` |

## ReadEvidenceArgs

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":10,"minItems":1,"type":"array"}` |

## ReferenceHerb

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `cautions` | 否 | `{"default":"","maxLength":1500,"type":"string"}` |
| `dosage` | 是 | `{"$ref":"#/$defs/Dosage"}` |
| `effect` | 否 | `{"default":"","maxLength":1500,"type":"string"}` |
| `herb_id` | 是 | `{"maxLength":200,"minLength":1,"type":"string"}` |
| `name` | 是 | `{"maxLength":100,"type":"string"}` |
| `preparation` | 是 | `{"maxLength":500,"type":"string"}` |
| `reference_dose` | 否 | `{"anyOf":[{"$ref":"#/$defs/LiteratureDoseRange"},{"type":"null"}],"default":null}` |
| `source_ids` | 否 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":20,"type":"array"}` |
| `verification_status` | 是 | `{"enum":["unverified","verified","rejected"],"type":"string"}` |

## ReleaseCapabilities

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `show_assessment` | 是 | `{"type":"boolean"}` |
| `show_formula_reference` | 是 | `{"type":"boolean"}` |
| `show_personal_plan` | 是 | `{"type":"boolean"}` |
| `show_verified_dosage` | 是 | `{"type":"boolean"}` |

## ReleasePermit

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `acceptance_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `answer_candidate_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `artifact_manifest_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `candidate_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `candidate_sha256` | 是 | `{"anyOf":[{"pattern":"^[0-9a-f]{64}$","type":"string"},{"type":"null"}]}` |
| `capabilities` | 是 | `{"$ref":"#/$defs/ReleaseCapabilities"}` |
| `consumed_at` | 是 | `{"anyOf":[{"type":"string"},{"type":"null"}]}` |
| `draft_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `evidence_manifest_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `issued_at` | 是 | `{"type":"string"}` |
| `package_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `permit_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `policy_version` | 否 | `{"const":"sequential_review_v1","default":"sequential_review_v1","type":"string"}` |
| `release_status` | 是 | `{"enum":["complete","limited","awaiting_input","blocked_notice"],"type":"string"}` |
| `result_kind` | 是 | `{"enum":["knowledge","clinical_analysis","formula_reference","clarification","risk_notice","requirements"],"type":"string"}` |
| `review_attempt_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `status` | 是 | `{"enum":["issued","consumed","invalidated"],"type":"string"}` |

## RepairTicket

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `acceptance_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `closed_at` | 是 | `{"anyOf":[{"type":"string"},{"type":"null"}]}` |
| `created_at` | 是 | `{"type":"string"}` |
| `invalidated_artifact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":20,"type":"array"}` |
| `invalidated_candidate_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":10,"type":"array"}` |
| `issue_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":50,"minItems":1,"type":"array"}` |
| `prior_draft_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `repair_round` | 是 | `{"maximum":2,"minimum":1,"type":"integer"}` |
| `repair_ticket_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `required_changes` | 是 | `{"items":{"maxLength":1000,"type":"string"},"maxItems":30,"type":"array"}` |
| `resume_stage` | 是 | `{"enum":["bianzheng","formula","herb","reviewer"],"type":"string"}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `source_review_attempt_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `status` | 是 | `{"enum":["open","executing","awaiting_recheck","closed","exhausted"],"type":"string"}` |
| `target_stage` | 是 | `{"enum":["bianzheng","formula","herb","synthesis"],"type":"string"}` |

## ReviewAttempt

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `attempt_index` | 是 | `{"minimum":1,"type":"integer"}` |
| `candidate_sha256` | 是 | `{"anyOf":[{"pattern":"^[0-9a-f]{64}$","type":"string"},{"type":"null"}]}` |
| `dispatch_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `draft_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `execution_status` | 是 | `{"enum":["running","completed","unavailable","invalid_output","cancelled"],"type":"string"}` |
| `failure_code` | 是 | `{"anyOf":[{"enum":["provider_unavailable","invalid_review_output","review_timeout","budget_exceeded","cancelled"],"type":"string"},{"type":"null"}]}` |
| `finding_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":50,"type":"array"}` |
| `finished_at` | 是 | `{"anyOf":[{"type":"string"},{"type":"null"}]}` |
| `model_output` | 是 | `{"anyOf":[{"$ref":"#/$defs/ReviewModelOutput"},{"type":"null"}]}` |
| `package_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `package_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `review_attempt_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `review_mode` | 是 | `{"enum":["agent","deterministic_template"],"type":"string"}` |
| `reviewer_role` | 是 | `{"anyOf":[{"const":"reviewer","type":"string"},{"type":"null"}]}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `stage_index` | 是 | `{"anyOf":[{"const":4,"type":"integer"},{"type":"null"}]}` |
| `started_at` | 是 | `{"type":"string"}` |
| `tool_observation_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":12,"type":"array"}` |

## ReviewFinding

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `blocks_release` | 是 | `{"type":"boolean"}` |
| `code` | 是 | `{"enum":["scope_mismatch","unauthorized_source","stale_scope","stale_evidence","fabricated_fact","negation_misread","citation_not_found","citation_not_supporting","claim_coverage_missing","assessment_conflict","composition_mismatch","unsupported_selection","known_allergy","compatibility_conflict","known_special_risk","dose_source_missing","dose_source_mismatch","unsafe_dose_statement","artifact_version_mismatch","candidate_hash_mismatch","safety_warning_omitted","summary_distortion","required_patient_input","goal_not_answered","optional_information_unknown","reference_dose_unavailable"],"type":"string"}` |
| `criterion` | 是 | `{"enum":["scope_integrity","fact_fidelity","evidence_integrity","clinical_consistency","formula_provenance","herb_safety","dosage_integrity","cross_artifact_consistency","answer_fidelity","goal_completion"],"type":"string"}` |
| `description` | 是 | `{"maxLength":1500,"minLength":1,"type":"string"}` |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":20,"type":"array"}` |
| `fact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":20,"type":"array"}` |
| `field_path` | 是 | `{"maxLength":300,"pattern":"^(?:/.*)?$","type":"string"}` |
| `finding_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `first_seen_attempt_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `last_seen_attempt_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `origin` | 是 | `{"enum":["deterministic","reviewer"],"type":"string"}` |
| `repairability` | 是 | `{"enum":["repairable","patient_input","nonrepairable"],"type":"string"}` |
| `required_change` | 是 | `{"maxLength":1000,"minLength":1,"type":"string"}` |
| `resolution` | 是 | `{"anyOf":[{"$ref":"#/$defs/FindingResolution"},{"type":"null"}]}` |
| `resolved_by_attempt_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `responsible_stage` | 是 | `{"enum":["workflow","bianzheng","formula","herb","synthesis"],"type":"string"}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `severity` | 是 | `{"enum":["critical","error","warning","info"],"type":"string"}` |
| `status` | 是 | `{"enum":["open","resolved","superseded"],"type":"string"}` |
| `target_id` | 是 | `{"maxLength":200,"minLength":1,"type":"string"}` |
| `target_kind` | 是 | `{"enum":["scope","fact","evidence","artifact","candidate","draft","inquiry"],"type":"string"}` |
| `target_revision` | 是 | `{"anyOf":[{"minimum":1,"type":"integer"},{"type":"null"}]}` |

## ReviewModelOutput

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `criteria` | 是 | `{"items":{"$ref":"#/$defs/CriterionAssessment"},"maxItems":10,"minItems":1,"type":"array"}` |
| `findings` | 是 | `{"items":{"$ref":"#/$defs/FindingProposal"},"maxItems":30,"type":"array"}` |
| `profile_proposal_decision` | 否 | `{"default":"not_requested","enum":["not_requested","approve","reject"],"type":"string"}` |
| `profile_proposal_hash` | 否 | `{"anyOf":[{"pattern":"^[0-9a-f]{64}$","type":"string"},{"type":"null"}],"default":null}` |
| `question_proposals` | 是 | `{"items":{"$ref":"#/$defs/QuestionProposal"},"maxItems":3,"type":"array"}` |
| `resolution_evidence` | 是 | `{"items":{"$ref":"#/$defs/FindingResolution"},"maxItems":50,"type":"array"}` |
| `resolved_finding_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":50,"type":"array"}` |
| `summary` | 是 | `{"maxLength":1500,"type":"string"}` |
| `verdict` | 是 | `{"enum":["pass","revise","needs_input","reject"],"type":"string"}` |

## ReviewPackage

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `architecture_version` | 否 | `{"const":"workflow_sequential_agents_v2","default":"workflow_sequential_agents_v2","type":"string"}` |
| `artifacts` | 是 | `{"items":{"$ref":"#/$defs/ExpertArtifact"},"maxItems":20,"type":"array"}` |
| `candidate` | 是 | `{"anyOf":[{"$ref":"#/$defs/CandidateEnvelope"},{"type":"null"}]}` |
| `created_at` | 是 | `{"type":"string"}` |
| `draft` | 是 | `{"$ref":"#/$defs/AnswerDraft"}` |
| `evidence` | 是 | `{"items":{"$ref":"#/$defs/EvidenceRecord"},"maxItems":128,"type":"array"}` |
| `facts` | 是 | `{"items":{"$ref":"#/$defs/FactRecord"},"maxItems":256,"type":"array"}` |
| `goal` | 是 | `{"$ref":"#/$defs/ConsultationGoal"}` |
| `hash_schema_version` | 否 | `{"default":2,"enum":[1,2],"type":"integer"}` |
| `open_findings` | 是 | `{"items":{"$ref":"#/$defs/ReviewFinding"},"maxItems":50,"type":"array"}` |
| `original_query` | 是 | `{"maxLength":4000,"minLength":1,"type":"string"}` |
| `package_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `package_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `pending_questions` | 是 | `{"items":{"$ref":"#/$defs/PendingQuestion"},"maxItems":30,"type":"array"}` |
| `plan_fingerprint_version` | 否 | `{"const":"legacy_v1","default":"legacy_v1","type":"string"}` |
| `policy_version` | 否 | `{"const":"sequential_review_v1","default":"sequential_review_v1","type":"string"}` |
| `precheck_results` | 是 | `{"items":{"$ref":"#/$defs/GateCheck"},"maxItems":40,"type":"array"}` |
| `profile_update_proposal` | 否 | `{"anyOf":[{"$ref":"#/$defs/PortraitProposal"},{"type":"null"}],"default":null}` |
| `required_criteria` | 是 | `{"items":{"enum":["scope_integrity","fact_fidelity","evidence_integrity","clinical_consistency","formula_provenance","herb_safety","dosage_integrity","cross_artifact_consistency","answer_fidelity","goal_completion"],"type":"string"},"maxItems":10,"type":"array"}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `schema_version` | 否 | `{"default":2,"enum":[1,2],"type":"integer"}` |
| `scope` | 是 | `{"$ref":"#/$defs/ScopeSnapshot"}` |
| `workflow_cursor` | 是 | `{"$ref":"#/$defs/WorkflowCursor"}` |

## RunEnvelope

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `architecture_version` | 否 | `{"const":"workflow_sequential_agents_v2","default":"workflow_sequential_agents_v2","type":"string"}` |
| `hash_schema_version` | 否 | `{"default":2,"enum":[1,2],"type":"integer"}` |
| `original_query` | 是 | `{"maxLength":4000,"minLength":1,"type":"string"}` |
| `plan_fingerprint_version` | 否 | `{"const":"legacy_v1","default":"legacy_v1","type":"string"}` |
| `policy_version` | 否 | `{"const":"sequential_review_v1","default":"sequential_review_v1","type":"string"}` |
| `result_kind` | 是 | `{"anyOf":[{"enum":["knowledge","clinical_analysis","formula_reference","clarification","risk_notice","requirements"],"type":"string"},{"type":"null"}]}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `schema_version` | 否 | `{"default":2,"enum":[1,2],"type":"integer"}` |
| `scope` | 是 | `{"$ref":"#/$defs/ScopeSnapshot"}` |
| `selected_upload_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":5,"type":"array"}` |
| `source_message_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `started_at` | 是 | `{"type":"string"}` |
| `thread_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `user_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `workflow_cursor` | 是 | `{"$ref":"#/$defs/WorkflowCursor"}` |
| `workflow_phase` | 是 | `{"enum":["preparing","routing","consulting","drafting","verifying","repairing","awaiting_commit","terminal"],"type":"string"}` |

## ScopeSnapshot

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `episode_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `episode_version` | 是 | `{"anyOf":[{"minimum":1,"type":"integer"},{"type":"null"}]}` |
| `facts_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `identity_mode` | 是 | `{"enum":["clinical","knowledge","unresolved"],"type":"string"}` |
| `inquiry_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `profile_revision` | 是 | `{"anyOf":[{"minimum":0,"type":"integer"},{"type":"null"}]}` |
| `profile_sha256` | 是 | `{"anyOf":[{"pattern":"^[0-9a-f]{64}$","type":"string"},{"type":"null"}]}` |
| `safety_state_version` | 是 | `{"minimum":0,"type":"integer"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `subject` | 是 | `{"maxLength":80,"type":"string"}` |
| `subject_confirmed` | 是 | `{"type":"boolean"}` |
| `subject_epoch` | 是 | `{"minimum":0,"type":"integer"}` |

## SourceRevisionRef

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `revision_id` | 是 | `{"maxLength":200,"type":"string"}` |
| `sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `source_id` | 是 | `{"maxLength":200,"minLength":1,"type":"string"}` |

## StageCompletion

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `artifact_ref` | 是 | `{"anyOf":[{"$ref":"#/$defs/ArtifactRef"},{"type":"null"}]}` |
| `completed_at` | 是 | `{"type":"string"}` |
| `dispatch_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `lifecycle` | 是 | `{"enum":["active","invalidated"],"type":"string"}` |
| `outcome` | 是 | `{"enum":["completed","no_candidate","insufficient_evidence","passed","revise","needs_input","rejected"],"type":"string"}` |
| `review_attempt_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `stage` | 是 | `{"enum":["bianzheng","formula","herb","reviewer"],"type":"string"}` |

## StageInvocation

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `decision_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `dispatch_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `expert_task_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `repair_round` | 是 | `{"maximum":2,"minimum":0,"type":"integer"}` |
| `review_attempt_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `stage` | 是 | `{"enum":["bianzheng","formula","herb","reviewer"],"type":"string"}` |
| `stage_index` | 是 | `{"maximum":4,"minimum":1,"type":"integer"}` |
| `started_at` | 是 | `{"type":"string"}` |

## StageTransition

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `completed_dispatch_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `created_at` | 是 | `{"type":"string"}` |
| `from_stage` | 是 | `{"enum":["bianzheng","formula","herb","reviewer"],"type":"string"}` |
| `policy_version` | 否 | `{"const":"sequential_review_v1","default":"sequential_review_v1","type":"string"}` |
| `repair_ticket_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `to_stage` | 是 | `{"enum":["bianzheng","formula","herb","reviewer","finished"],"type":"string"}` |
| `transition_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `trigger` | 是 | `{"enum":["normal_advance","review_repair","final_release"],"type":"string"}` |

## SyndromeAssessment

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `assessment_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `evidence_ids` | 否 | `{"items":{"type":"string"},"maxItems":30,"type":"array"}` |
| `label` | 是 | `{"maxLength":200,"minLength":1,"type":"string"}` |
| `opposing_fact_ids` | 否 | `{"items":{"type":"string"},"maxItems":40,"type":"array"}` |
| `supporting_fact_ids` | 是 | `{"items":{"type":"string"},"maxItems":40,"minItems":1,"type":"array"}` |
| `uncertainties` | 否 | `{"items":{"type":"string"},"maxItems":20,"type":"array"}` |

## ToolObservation

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `actor` | 是 | `{"enum":["bianzheng","formula","herb","reviewer"],"type":"string"}` |
| `arguments_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `duration_ms` | 是 | `{"minimum":0,"type":"integer"}` |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":100,"type":"array"}` |
| `observation_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `outcome` | 是 | `{"enum":["success","no_match","denied","timeout","invalid_arguments","dependency_unavailable","repeat_limit"],"type":"string"}` |
| `result_sha256` | 是 | `{"anyOf":[{"pattern":"^[0-9a-f]{64}$","type":"string"},{"type":"null"}]}` |
| `review_attempt_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `started_at` | 是 | `{"type":"string"}` |
| `task_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `tool_name` | 是 | `{"maxLength":80,"type":"string"}` |

## VerifyCandidateArgs

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `candidate_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `candidate_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |

## VerifyCitationsArgs

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `claim_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":20,"minItems":1,"type":"array"}` |

## WorkflowCursor

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `completed_stage_refs` | 否 | `{"items":{"$ref":"#/$defs/StageCompletion"},"maxItems":12,"type":"array"}` |
| `current_dispatch_id` | 否 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}],"default":null}` |
| `current_stage` | 否 | `{"default":"bianzheng","enum":["bianzheng","formula","herb","reviewer","finished"],"type":"string"}` |
| `repair_round` | 否 | `{"default":0,"maximum":2,"minimum":0,"type":"integer"}` |
| `repair_ticket_id` | 否 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}],"default":null}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `stage_dispatch_count` | 否 | `{"default":0,"maximum":12,"minimum":0,"type":"integer"}` |
| `stage_index` | 否 | `{"default":1,"maximum":5,"minimum":1,"type":"integer"}` |
| `stage_order` | 否 | `{"items":{"enum":["bianzheng","formula","herb","reviewer"],"type":"string"},"maxItems":4,"minItems":4,"type":"array"}` |
| `stage_status` | 否 | `{"default":"pending","enum":["pending","running","completed","awaiting_input","failed"],"type":"string"}` |
| `workflow_definition_id` | 否 | `{"const":"qiwen_sequential_consultation_v2","default":"qiwen_sequential_consultation_v2","type":"string"}` |

## WorkflowDispatchRecord

| 字段 | 必填 | 完整字段约束（JSON Schema） |
| --- | --- | --- |
| `created_at` | 是 | `{"type":"string"}` |
| `current_stage` | 是 | `{"enum":["bianzheng","formula","herb","reviewer"],"type":"string"}` |
| `decision_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `evidence_ids` | 是 | `{"items":{"maxLength":200,"minLength":1,"type":"string"},"maxItems":60,"type":"array"}` |
| `goal_text` | 是 | `{"maxLength":1000,"type":"string"}` |
| `input_artifact_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":20,"type":"array"}` |
| `issue_ids` | 是 | `{"items":{"maxLength":64,"minLength":1,"type":"string"},"maxItems":30,"type":"array"}` |
| `origin` | 否 | `{"const":"workflow","default":"workflow","type":"string"}` |
| `purpose` | 是 | `{"enum":["initial","repair"],"type":"string"}` |
| `reason_code` | 是 | `{"enum":["initial_analysis","upstream_ready","review_repair"],"type":"string"}` |
| `repair_ticket_id` | 是 | `{"anyOf":[{"maxLength":64,"minLength":1,"type":"string"},{"type":"null"}]}` |
| `run_id` | 是 | `{"maxLength":64,"minLength":1,"type":"string"}` |
| `scope_sha256` | 是 | `{"pattern":"^[0-9a-f]{64}$","type":"string"}` |
| `stage_index` | 是 | `{"maximum":4,"minimum":1,"type":"integer"}` |
