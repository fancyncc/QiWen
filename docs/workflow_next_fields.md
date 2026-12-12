# 岐问目标字段契约审核稿

状态：设计契约，不是当前代码导出的Schema。实现时优先扩展已有Contract，更新导出器和迁移测试；不得手工把本文件内容写入[当前生成Schema](unified_workflow_contracts.schema.json)冒充已实现。

关联：[决策与流程](workflow_next_review.md)、[实施计划](workflow_next_implementation_plan.md)。对象为逻辑职责划分，不要求每个对象都新建一张表。

实现后的实际字段请审核[专业链完整字段索引](workflow_fields.md)、[专业链机器契约](unified_workflow_contracts.schema.json)及[入口、摘要、检索、结构化知识和MCP工具契约](context_runtime_contracts.schema.json)。差异及存储映射见[交付记录](workflow_next_delivery.md)。本文件继续保留原始目标，不能替代实际生成契约。

## 1. 通用类型、生产者和校验

| 记号 | 约束 |
| --- | --- |
| ID | 非空string，最长200；新业务ID由服务端生成；兼容已有来源ID，不强制全部改UUID |
| Hash | 64位小写十六进制SHA-256 |
| Timestamp | 带时区ISO8601时间；系统事件规范化为UTC；未知实际病程时间使用null，不能用记录时间补齐 |
| Revision | integer >= 1 |
| Counter | integer >= 0 |
| Ref[] | 无重复引用；存在性、版本、归属及用途均由代码核验 |
| Text | string；每具体Schema设置长度上限，超出显式拒绝／分批，不静默截断关键内容 |
| JSON | 受指定schema_version约束的对象，不接受无界任意字段 |

下表“可空”表示字段仍须出现但值可null；“可省略”明确标注，其他字段均为必填。所有对象及嵌套对象拒绝额外字段；严格校验类型、枚举、边界和跨字段关系。服务端权威字段不接受LLM／客户端覆盖。

`ArtifactRef={artifact_id:ID,revision:Revision,payload_sha256:Hash}`，复用现有引用。

`FactVersionRef={fact_id:ID,fact_version_id:ID,version_no:Revision}`。

`SourceRef={source_type:message|attachment|knowledge|profile,source_id:ID,source_revision_id:ID|null,thread_id:ID|null,start_char:Counter|null,end_char:Counter|null}`。字符区间为原文Unicode码点半开区间；索引方式在schema_version中固定，校验原文、范围和归属。profile引用只展开独立画像，不沿来源读取旧聊天。

哈希使用版本化的确定性JSON规范化，排除对象自身哈希字段；字段集合在代码中固定。仅有哈希不代表支持关系成立，必须能读取有权限的真实记录。

## 2. 会话、执行与预算

### ThreadState（服务端生成）

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| thread_id / user_id | ID | 会话及归属；所有会话内容必须绑定 |
| state_version | Revision | 事务更新的CAS版本 |
| next_message_seq | integer >= 1 | 会话内单调分配，不以created_at排序代替 |
| active_workflow_instance_id | ID，可空 | 当前专业任务 |
| active_run_id | ID，可空 | 同一聊天仅一个有效执行者 |
| inquiry_rounds_used | integer 0..2 | 跨Run、暂停和新话题累计，不能重置 |
| lifecycle | active / deleting / deleted | 删除先撤销读写资格 |
| execution_epoch | Counter | 撤销旧执行权的代次 |

### WorkflowInstance（复用并扩展现有游标）

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| workflow_instance_id / thread_id | ID | 专业任务及所属会话 |
| workflow_definition_id | ID | 固定专业主链定义，不由模型改写 |
| state_version | Revision | 并发检查 |
| status | running / waiting_user / repairing / waiting_recovery / completed / blocked / failed / cancelled | 工作流状态 |
| active_stage | bianzheng / formula / herb / reviewer，可空 | 空仅适用于主链前或终态 |
| stage_artifact_refs | ArtifactRef[] | 当前可用产物，另校验stage和依赖 |
| pending_question_ids | ID[] | 真正的待答问题，不能从摘要恢复 |
| repair_rounds_used | integer 0..2 | 同一次交付累计返修 |
| last_committed_event_sequence | Counter | 关联实际Run事件，不单独作为消息序号 |
| checkpoint_id | ID，可空 | 已提交恢复点 |
| created_at / updated_at | Timestamp | 服务端记录 |

### Run与BudgetSnapshot

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| run_id / thread_id / workflow_instance_id | ID | 一次消息处理与专业实例关联 |
| source_message_id | ID | 本轮输入，必须属于thread |
| base_state_version | Revision | 创建时状态版本 |
| context_snapshot_ids | ID[] | 实际模型调用的上下文 |
| tool_contract_snapshot_id | ID | 固定工具与Schema |
| budget_policy_version | ID | 配置版本 |
| agent_limits | 各stage到AgentLimit映射 | 每个Agent独立上限 |
| run_limits | AgentLimit | 全局上限；不能由阶段额度求和替代 |
| model_decisions_used / tool_attempts_used | Counter | 失败和重试照计；预执行原子预留 |
| elapsed_ms | Counter | 按策略累计执行时间；等待用户不冒充活跃执行耗时 |
| budget_stop_reason | model_limit / tool_limit / time_limit / cancelled，可空 | 实际终止原因 |

AgentLimit字段：`max_model_decisions:integer>=1`、`max_tool_attempts:Counter`、`max_elapsed_ms:integer>=1`。具体上限是尚待评测的配置，不将现有值写成用户批准值。

### InquiryRound / Question

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| inquiry_round_id / thread_id | ID | 共享聊天追问预算 |
| round_no | integer 1..2 | 正式发布才消耗一轮 |
| question_ids | ID[]，1..3项 | 逻辑问题不能通过合并句子绕过数量 |
| question_id / requested_by_stage | ID / stage | 问题及提出方 |
| question_text / target_fact_keys | Text / string[] | 原问题和目标字段 |
| answer_status | pending / answered / partial / unknown / declined / superseded | 未知和拒答不重复问 |
| answer_message_ids | ID[] | 真实用户回答来源 |
| resolved_fact_refs | FactVersionRef[] | 已确认的事实版本 |
| asked_at / resolved_at | Timestamp / Timestamp可空 | 生命周期 |

追问对象实际存储可复用现有Inquiry契约，迁移映射旧negative、unknown等状态；不修改历史消息内容。

## 3. 原始消息与查询理解

### Message

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| message_id / thread_id | ID | 复用messages.id和thread_id |
| message_seq | integer >= 1 | thread内唯一，删除不复用 |
| role | user / assistant | 工具记录独立保存，不伪装用户消息 |
| content | Text | 原始表达，不用改写Query覆盖 |
| created_at | Timestamp | 系统记录时间 |
| lifecycle | active / withdrawn / deleted | 读取时检查来源有效性 |

### QueryUnderstanding（LLM建议＋代码校验）

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| understanding_id / message_id / context_snapshot_id | ID | 可复现解析输入 |
| original_query / resolved_query | Text | 原文与消解结果分开 |
| segments | QuerySegment[] | 多个并存语义动作，不取单一主意图后丢弃其他 |
| entities / attributes / exact_terms | 受控对象数组 / string[] / string[] | 保留药名、文献名、单位等原始约束 |
| requested_scope | JSON | 用户请求的资料范围，不是授权范围 |
| temporal_scope | TemporalScope | current / at_time / interval / version；相关time或version必须出现 |
| require_exhaustive | boolean | 是否要求完整范围 |
| ambiguities | Ambiguity[] | 问题位置、歧义、受影响任务、是否必须澄清 |
| parse_mode | rule / llm / hybrid / fallback | 实际采用方式 |

QuerySegment字段：`segment_id:ID`、`source_span:{start_char,end_char}`、`intent_types:Intent[]`、`resolved_query:Text`、`reply_to_question_ids:ID[]`、`consultation_target:self|third_party|mixed|not_applicable`、`target_context_id:ID|null`、`proposed_fact_changes:FactChangeProposal[]`。

Intent包括：ANSWER_PENDING_QUESTION、CORRECT_FACT、RETRACT_FACT、REPORT_SYMPTOM、ASK_KNOWLEDGE、ASK_HISTORY、DEFINITION、EXPLANATION、CONDITION、RESTRICTION、EXCEPTION、ENUMERATION、COMPARISON、SEQUENCE。知识意图可多标签；对象／时间另列。未知意图必须保留原文为未解决项，不能丢弃。

target_context_id只用于当前会话内指代延续，不是家属长期档案。明确第三方后的短回答继承上下文；纯知识和假设不提议本人事实。

### QueryPlan / Task

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| plan_id / understanding_id | ID | 规划标识及理解结果 |
| plan_version / base_state_version | Revision | 规划版本和执行前CAS |
| tasks | PlannedTask[] | 有向无环依赖图；不改变固定专业链 |
| task_id | ID | 稳定逻辑任务身份 |
| task_type | commit_answer / commit_fact_change / retrieve_knowledge / read_thread_history / validate_dependencies / resume_professional_chain / compose_answer | 白名单，不能任意SQL或脚本 |
| input_refs | 受控引用[] | 片段、问题、事实、产物及证据 |
| depends_on_task_ids | ID[] | 依赖必须存在且无环 |
| preconditions / completion_criteria | 受控谓词[] | 代码可验证，不用自然语言代替执行规则 |
| evidence_requirements | EvidenceRequirement[] | 需要补齐的证据 |
| budget_ref | ID | 使用已有额度，LLM不增加 |
| failure_policy | block_dependents / retain_independent_results / request_clarification | 与硬边界一致 |
| status | pending / running / completed / blocked / failed / cancelled | 执行状态 |
| result_refs / operation_key | 受控引用[] / Hash | 幂等执行及追溯 |

read_thread_history强制当前thread，工具不提供跨会话参数。返回旧画像版本不等于读取旧聊天。

## 4. 事实版本与画像

### FactVersion / FactHead / FactChange

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| fact_id / fact_version_id | ID | 逻辑身份与不可变内容版本 |
| thread_id | ID | 会话事实仅原会话可用 |
| version_no | Revision | fact内单调、唯一 |
| fact_key / value | string / 按fact_key指定类型 | 如症状、时长、安全事实；不能任意无Schema对象 |
| assertion | present / absent / uncertain / unspecified | 否认、未知与未说明分开 |
| consultation_target / target_context_id | self / third_party / mixed；ID可空 | 区分归属；mixed未拆清前不写本人画像 |
| temporal_scope | current / past / unknown | 当前性不由记录时间决定 |
| valid_from / valid_to | Timestamp，可空 | 实际描述时间，允许不确定 |
| source_refs | SourceRef[] | 真正可核验来源 |
| recorded_at | Timestamp | 系统记录时间 |
| change_type | assertion / correction / temporal_update / retraction | 区分错误更正与真实变化 |
| supersedes_version_id | ID，可空 | 更正／撤回目标；同逻辑身份和归属 |
| change_reason | Text | 更正原因及原始表达依据 |
| idempotency_key | Hash | 同一消息动作不重复追加 |

FactHead：`fact_id,current_fact_version_id,head_revision`；用CAS更新。FactChange事件追加保存`change_event_id,old_version_id,new_version_id,change_type,source_message_id,recorded_at`。旧版本内容不改写；是否被替代／撤回由关系和访问状态计算。

FactCatalog统一为各阶段和验收器提供：`FactVersionRef,category,assertion,temporal_scope,consultation_target,source_refs,allowed_usages`。allowed_usages为support/opposition/background/history的受控集合，必须结合具体结论重新核验；ID存在不代表可支持任意结论。

### ProfileVersion（账号级独立档案）

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| user_id / profile_version_id | ID | 不建subject家属档案 |
| version_no / base_version_id | Revision / ID可空 | 首版本base可空；后续CAS |
| reported_profile | ReportedProfile | 手填／明确自述与推导分开 |
| constitution_analysis | ConstitutionAssessment[] | 有依据的中医体质分析，可为空 |
| change_origin | manual / reviewed_conversation | 用户编辑或审核后写入 |
| source_refs | SourceRef[] | 只索引来源；新聊天不可展开旧会话 |
| source_run_id / reviewed_proposal_hash | ID可空 / Hash可空 | manual可空；对话更新必须有 |
| idempotency_key / change_reason / created_at | Hash / Text / Timestamp | 幂等与追溯 |

ReportedProfile包含`disease_history,allergens,family_history`及项目既有适用健康字段；每项保留原词、来源类型、记录时间和状态，不把空白解释成否认。`reported_health_descriptions`保留“体寒”等原话，不自动当标准体质。

ConstitutionAssessment字段：`assessment_id,type_code:受控枚举|null,label,assessment_method:conversation_analysis|questionnaire|manual_report,assessment_status:provisional|supported|insufficient,basis_refs:FactVersionRef[],evidence_ids:ID[],uncertainties:Text[]`。一项或多项须有依据；没有标准问卷不得标记完成问卷测评。当前证候单独保存。

ProfileUpdateProposal字段：`proposal_id,user_id,thread_id,base_profile_version_id,changes,source_fact_refs,profile_write_allowed,proposal_hash`。审核结果绑定proposal_hash和基础版本；第三方／纯知识内容禁止进入本人提议。

## 5. 上下文与摘要

### ContextSnapshot

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| context_snapshot_id / run_id / thread_id | ID | 实际模型输入绑定 |
| stage / state_version | stage或entry / Revision | 使用位置与状态 |
| current_message_id / recent_message_ids | ID / ID[] | 当前消息及可见近期原文 |
| current_fact_refs / historical_fact_refs | FactVersionRef[] | 历史明确标记且仅当前thread |
| workflow_state_ref / upstream_artifact_refs | ID / ArtifactRef[] | 权威执行状态与完整产物 |
| summary_item_version_ids | ID[] | 仅有效且相关条目 |
| profile_version_id | ID，可空 | 按需读取独立账号画像 |
| evidence_bundle_ids / tool_contract_snapshot_id | ID[] / ID | 可见证据和工具契约 |
| budget_unit | conservative_bytes / provider_tokens | 预算口径，不混算 |
| budget_limit / measured_input_size | Counter | 实际组装与协议封装都检查 |
| omitted_refs / omission_reasons | 引用[] / string[] | 被移除的可选内容及原因 |
| dependency_hash / created_at | Hash / Timestamp | 调用前与提交前重新核验 |

### SummaryRevision（一次原子发布）

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| summary_revision_id / thread_id | ID | 整体发布版本 |
| revision / base_revision_id | Revision / ID可空 | 首次base空；发布CAS |
| item_version_ids | ID[] | 本版有效条目 |
| covered_through_message_seq | Counter | 连续处理水位，仅成功发布推进 |
| processing_manifest_ref | ID | 每条已处理／跳过原因，防止水位跨空洞 |
| source_state_version / dependency_hash | Revision / Hash | 防止基于旧事实发布 |
| trigger_run_id / generation_task_id | ID | 必须关联成功提交且未被取消的触发任务 |
| created_at | Timestamp | 发布时间 |

### SummaryItemVersion

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| summary_item_id / summary_item_version_id | ID | 条目稳定身份及不可变内容版本 |
| thread_id / topic_id | ID | 仅本聊天话题 |
| type | TOPIC_CONTEXT / CONSULTATION_CONTEXT / CORRECTION_CONTEXT / KNOWLEDGE_DISCUSSION / USER_CONCERN / DECISION_CONTEXT / OPEN_TOPIC | OPEN_TOPIC不是待办 |
| content | Text | 语义脉络，不自行生成专业结论 |
| source_message_ids | ID[]，至少1项 | 必须真实存在且可读取 |
| fact_dependencies | SummaryFactDependency[] | 当前／历史依赖明确区分 |
| source_speaker_kind | user_statement / assistant_explanation / professional_assessment / unconfirmed | 不把助手解释变成用户事实；混合来源拆项 |
| revision / supersedes_item_version_id | Revision / ID可空 | 替代指向版本，不混用稳定ID |
| created_at | Timestamp | 生成时间 |

SummaryFactDependency：`fact_ref:FactVersionRef,usage:current|historical,relation:support|correction_context|temporal_context`。

独立Lifecycle记录：`summary_item_version_id,validity_status:PENDING|ACTIVE|INVALIDATED|SUPERSEDED|REJECTED,reason_code,changed_at`。修改生命周期不原地覆盖条目正文。读取时还要核验真实依赖，不只相信ACTIVE标签。

### SummaryTask / SummaryChangeSet

Task字段：`task_id,thread_id,trigger_run_id,base_summary_revision_id,target_from_message_seq,target_through_message_seq,source_state_version,fact_dependency_snapshot,idempotency_key,status,lease_owner,lease_expires_at,execution_epoch,attempt_count,error_ref,model_config_ref,prompt_version,schema_version`。

ChangeSet字段：`task_id,base_revision_id,operations[]`；Operation为`operation_id,action:ADD|REPLACE|KEEP|INVALIDATE,target_item_version_id:ID|null,proposed_item:SummaryItemVersion|null,reason`。ADD不带目标，REPLACE必须同时有旧目标和新建议，KEEP／INVALIDATE不带新正文。所有引用限任务输入允许集合。

摘要默认关闭。采用用户材料的实验阈值16条未处理消息／4000估算Token／0.65占用、近期8条、摘要1600Token；实现时可配置并记录计量口径。不提供cross_conversation.enabled开关。

## 6. MCP契约与工具执行

### ToolContractSnapshot / ToolContract

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| contract_snapshot_id / run_id | ID | 每Run固定 |
| registry_revision / server_id | ID | 单服务的逻辑分组与注册版本 |
| tool_contracts | ToolContract[] | 该阶段可见清单 |
| tool_name / tool_version | string / string | 不兼容变化使用新版本 |
| input_schema / output_schema | JSON Schema对象 | LLM可见，执行器严格校验 |
| input_schema_hash / output_schema_hash | Hash | 防同版契约漂移 |
| allowed_stages | stage[] | 每次调用另查当前权限 |
| group | knowledge / personal_read / verification | 逻辑分组不授予额外权限 |
| read_only / idempotency_required | boolean | 只读才进并发读执行器 |
| timeout_ms / max_retries | integer>=1 / integer 0..3 | 默认重试上限3 |
| lifecycle | active / deprecated / retired | 已固定版本按退役策略处理 |

### ToolCall / ToolAttempt / ToolObservation

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| tool_call_id / run_id / stage | ID / ID / stage | 逻辑调用 |
| operation_key | Hash | 工具版本＋规范参数＋会话／数据快照＋逻辑任务范围；耗尽记录共享 |
| contract_snapshot_id / tool_version | ID / string | 调用不得静默换版 |
| input_ref / output_ref | ID / ID可空 | 实际可审计输入输出 |
| tool_batch_id / depends_on_call_ids | ID可空 / ID[] | 并发及前置关系 |
| data_snapshot_ref | ID | 同批只读使用同一版本 |
| attempt_id / attempt_no | ID / integer 1..4 | 每次物理执行 |
| max_retries / retry_count | integer 0..3 / integer 0..3 | retry_count=已额外执行次数 |
| retryable / error_code / error_detail_ref | boolean / string可空 / ID可空 | 可见错误脱敏，详细错误受控 |
| started_at / duration_ms / retry_delay_ms | Timestamp / Counter / Counter | 时序和预算 |
| rpc_status | succeeded / failed / timed_out / cancelled | 传输状态不等于业务有证据 |
| outcome | evidence_found / empty / non_retryable_error / retry_exhausted / contract_error / cancelled / budget_exhausted | 返回给模型的真实结果 |
| result_data / attempts | 受output_schema约束的JSON可空 / AttemptRef[] | 耗尽附历史，不编造成功结果 |

只读工具重试退避受时间预算约束。重复operation_key共享耗尽状态；新查询必须确实改变任务参数／需求，不能仅换ID。任意外部错误文本在保存／显示前过滤凭证和认证信息。

## 7. 检索、资料与一致性

### EvidenceNeed / RetrievalPlan / CoverageReport

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| evidence_need_id / run_id / stage | ID / ID / stage | 稳定需求身份，关联工作流避免跨Run绕过额度 |
| requirement_id / question | ID / Text | 单项证据需求 |
| entity_refs / attribute / evidence_type | ID[] / string / string | 需要证明的具体对象与属性 |
| required / require_exhaustive | boolean | 关键需求及完整性 |
| temporal_scope / acceptable_source_types | TemporalScope / string[] | 版本和来源要求 |
| plan_id / plan_revision / round_no | ID / Revision / integer 1..3 | 首次加最多两轮补充 |
| tasks | RetrievalTask[] | 独立任务、依赖、策略、参数、对应requirement_ids |
| strategy | STRUCTURED_LOOKUP / EXACT_LOOKUP / HYBRID_SEARCH / RULE_RETRIEVAL / COVERAGE_RETRIEVAL / AGGREGATION_QUERY | 仅启用实际有数据源的策略 |
| access_scope_ref / index_generation_id | ID / ID | 服务端范围及固定索引版本 |
| coverage_status | covered / partial / missing / conflicting / outdated / not_applicable | 未找到不能冒充不适用 |
| evidence_ids / missing_reason | ID[] / Text可空 | 逐需求支持及缺口 |
| completeness_verified / completeness_basis_refs | boolean / ID[] | 完整枚举另查范围依据 |
| conflicts | Conflict[] | 对象、字段、数值／单位／条件／版本差异及双方来源 |
| stop_reason | sufficient / no_progress / source_unavailable / round_limit / budget_exhausted / cancelled | 达到额度不是充分性证明 |

EvidenceItem字段：`evidence_id,source_id,source_revision_id,chunk_id:ID|null,knowledge_record_id:ID|null,index_generation_id:ID|null,entity_ids,locator,excerpt_or_value,supported_requirement_ids,retrieval_task_id,retrieved_at`。至少能定位真实原文或权威结构化记录；压缩后仍校验支持、否定、单位、例外和引用。

### Source / Revision / Chunk / KnowledgeRecord

| 对象 | 必填字段及约束 |
| --- | --- |
| Source | source_id, source_type:book|guideline|article|uploaded_document, access_scope:knowledge_base|thread, knowledge_base_id可空, owner_user_id可空, thread_id可空, title, authors:string[], edition可空, publication_year可空, origin_uri可空；thread范围必须有owner和thread |
| SourceRevision | source_revision_id, source_id, revision_no, content_sha256, raw_object_ref, created_at；内容不可变 |
| Chunk | chunk_id, source_revision_id, ordinal, text, page_start可空, page_end可空, section_path:string[], locator_status:verified|approximate|unavailable, processing_config_id；ID与版本、切分配置、顺序绑定 |
| KnowledgeRecord | record_id, source_revision_id, record_type:formula|herb|syndrome|constitution, schema_version, payload, supporting_chunk_ids, field_evidence_refs, extraction_run_id, verification_status:pending|passed|rejected |
| FieldEvidenceRef | field_path, chunk_id, quote_start, quote_end；路径必须存在，字符范围与内容必须支持该字段 |
| Attachment | attachment_id, source_id, owner_user_id, thread_id, original_filename, media_type, size_bytes, processing_status, error_ref可空；所有派生物继承thread范围 |

原始文件checksum只标识内容，不能代替parser／chunk／embedding配置版本。确定性Chunk ID包含来源版本与处理配置，不能仅用正文哈希合并不同来源。

### IngestionJob / IndexGeneration / Reconciliation

Job字段：`ingestion_job_id,source_revision_id,build_generation_id,idempotency_key,operation_key,status,current_step,lease_owner,lease_expires_at,fencing_token,parser_config_id,chunk_policy_id,embedding_config_id,record_schema_version,attempt_count,error_ref,created_at,updated_at`。

Job状态：queued/running/validating/ready/awaiting_approval/published/failed/cancelled/superseded。current_step表示parse/chunk/extract/embed/write/reconcile等步骤，不与整体状态混用。

Generation字段：`generation_id,collection_name,manifest_hash,embedding_config_id,expected_chunk_count,stored_chunk_count,stored_vector_count,validated_id_set_hash,status,base_publication_version,created_at`。

Publication字段：`active_generation_id,previous_generation_id,publication_version,approved_by:ID|null,approved_at:Timestamp|null,approval_report_ref:ID|null`。全量切换批准必填且绑定构建哈希；CAS检查基准和增量追平。模型／维度／处理策略变化构建新版本。

Reconciliation字段：`reconciliation_id,generation_id,source_revision_id:ID|null,missing_vector_ids,orphan_vector_ids,mismatched_content_ids,compensation_job_ids,status,started_at,completed_at:Timestamp|null`。不是数量相同就判一致。

## 8. 专业阶段产物

复用ExpertTask、ExpertArtifact、ArtifactRef和冻结ReviewPackage；目标调整为输入／输出版本可核对，而不是另建不受现有验收约束的平行产物体系。

### 公共产物与Claim

| 字段 | 类型 | 语义／约束 |
| --- | --- | --- |
| artifact_id / revision / supersedes_artifact_id | ID / Revision / ID可空 | 原内容不可变，生命周期另存 |
| run_id / stage / schema_version | ID / stage / ID | 真实执行与契约 |
| context_snapshot_id / scope_sha256 | ID / Hash | 输入与归属绑定 |
| upstream_artifact_refs | ArtifactRef[] | 实际读入的完整上游版本 |
| status | ready / needs_input / insufficient_evidence / conflict | 无证据不伪造ready结论 |
| claims / uncertainties | Claim[] / Text[] | 每项结论独立依据 |
| requested_questions | QuestionProposal[] | 提议，不自行增加追问轮数 |
| payload / payload_sha256 | 阶段类型JSON / Hash | 审核后不能重建替换 |

Claim：`claim_id,statement,supporting_fact_refs:FactVersionRef[],opposing_fact_refs:FactVersionRef[],evidence_ids:ID[],limitations:Text[]`。是否必须有用户事实依赖由claim类别决定；纯知识结论依专业证据，不能硬造用户事实ID。

### 辨证Payload

| 字段 | 类型 | 规则 |
| --- | --- | --- |
| syndrome_assessments | SyndromeAssessment[] | 只提供候选，没有primary／preferred／recommended方向 |
| differential_points | DifferentialPoint[] | 候选差别、已知支持、未知信息 |
| treatment_principles | Claim[] | 关联相应候选，不把所有候选治则混合 |
| constitution_assessments | ConstitutionAssessment[] | 与当前证候分开 |
| profile_update_proposal | ProfileUpdateProposal，可空 | 审核后才能写入 |
| missing_information | MissingItem[] | 字段、影响、是否必要及追问建议 |

SyndromeAssessment：`assessment_id,label,claims,uncertainties`。不通过列表顺序、首选标签或固定高置信度暗设主要方向。

### 方剂Payload

| 字段 | 类型 | 规则 |
| --- | --- | --- |
| formula_candidates | FormulaCandidate[] | 每项来源和对应候选独立 |
| comparison_dimensions | string[] | 比较维度和各项证据 |
| applicability_limits | Text[] | 未确定适用性 |
| empty_reason | Text，可空 | 无候选／知识不适用必须说明，不能捏造方剂 |

FormulaCandidate字段：`candidate_id,revision,formula_name,formula_source_revision_id,matched_assessment_ids,match_claims,mismatch_claims,ingredients,dosage_references,documented_modifications,limitations`。

Ingredient：`ingredient_id,name,original_name,medicinal_part:Text|null,processing:Text|null,dosage_reference_ids:ID[],evidence_ids`。

DosageReference：`reference_id,source_revision_id,chunk_id,original_text,value:number|null,range_min:number|null,range_max:number|null,unit:Text|null,preparation_context:Text|null,administration_context:Text|null,limitations`。数值未知保留原句，不凭空换算；这些不是个人推荐剂量。

DocumentedModification：`modification_id,base_formula_ref,source_revision_id,supporting_chunk_ids,original_text,applicable_conditions,ingredient_changes,matched_fact_refs,unverified_conditions,limitations`。ingredient_changes必须有对应文献，不合成新方；各来源分别保存。

### 本草Payload

字段：`formula_candidate_refs,herb_items,composition_findings,compatibility_findings,user_fact_checks,unresolved_items,repair_proposals`。

HerbItem：`herb_id,name,aliases,medicinal_part,processing,properties,meridian_affinities,functions,indications,dosage_references,contraindications,evidence_ids`。未知字段为null／空数组并说明，不以常识补成确定文献。

Finding：`finding_id,target_ref,field_path,reason_code,statement,supporting_refs,required_action`。本草不能直接改写上游产物。

### 审核Payload

字段：`review_id,reviewed_artifact_refs,reviewed_draft_ref,reviewed_content_hashes,findings,decision:pass|repair_required|needs_input|blocked,required_repairs,answerable_scope,profile_proposal_decision`。

ProfileProposalDecision：`proposal_id,proposal_hash,base_profile_version_id,decision,findings`。审核决定不能覆盖程序权限／来源／版本阻断。实现映射到现有ReviewAttempt、AcceptanceDecision动作，不制造两套不一致裁定。

## 9. 返修、恢复与发布许可

### RepairTicket

字段：`repair_id,workflow_instance_id,trigger_review_id,target_stage,target_artifact_ref,findings,required_changes,invalidated_artifact_refs,repair_round_no:1..2,max_repair_rounds:2,resume_stage,resolution_status,created_at`。

一次轮次包含修复最早阶段、重做／重验受影响后缀及再次审核；返修轮数在执行前持久化预留，失败／重启不归零。格式／引用一次纠错另计，同一逻辑阶段的纠错机会不因更换产物ID重置。

### RecoveryCheckpoint

字段：`checkpoint_id,workflow_instance_id,run_id,last_committed_event_sequence,interrupted_step_id,operation_key,accepted_artifact_refs,budget_snapshot_ref,lease_owner,lease_expires_at,execution_epoch,recovery_count,recovery_reason,recovery_status,resume_from_step_id,created_at`。

recovery_status：needs_verification/resumable/recovering/completed/blocked。恢复阈值为配置；已取消／完成不得恢复，工具副作用结果不明先核实，禁止旧owner提交。

### ReleasePermit

复用现有许可，确保绑定：`permit_id,run_id,thread_id,review_id,reviewed_artifact_refs,draft_id,answer_content_hash,scope_sha256,fact_dependency_hash,profile_proposal_hash:null|Hash,status:issued|consumed|revoked,issued_at,consumed_at:null|Timestamp`。

发布事务重验真实存储中的全部绑定并消费一次。可信辅助模板另记录template_id／version和main_chain_completed=false；风险／追问提示不冒充完整专业审核。

## 10. 安全、事件、前端与评测

### SafetyFinding

字段：`finding_id,category:access|schema|provenance|professional_safety|integrity,rule_id,rule_version,severity,target_ref,field_path,supporting_refs,required_action,override_allowed,resolution_ref`。权限、会话范围和确定完整性阻断不可由LLM放宽。紧急规则命中记录`interrupted_stage,notice_version`并暂停专业链。

### ExecutionEvent（持久化、受控详情）

字段：`event_id,run_id,workflow_instance_id,thread_id,sequence,parent_event_id:null|ID,stage,actor_type:workflow|agent|tool|summary_task,action,status,reason_code,input_ref:null|ID,output_ref:null|ID,schema_version,recorded_at`。

唯一(run_id,sequence)；模型输入输出、Schema／Prompt／模型配置、拒绝产物、重试及错误均有受控索引。敏感配置不进入记录，内部思维链不采集。关键轨迹无法持久化时停止依赖它的写入／发布，不以无记录成功掩盖。

### PublicProgressEvent（普通用户）

字段：`event_id,run_id,sequence,stage,step_id,event_type,status,reason_code,user_message,attempt_no:null|integer,retry_count:null|integer,repair_round_no:null|integer,recorded_at`。白名单投影，不返回原始Prompt、参数、拒绝产物及内部栈。最终证据引用通过独立授权接口展开。

详情入口额外校验开发／运维权限和业务范围，访问审计字段为`access_event_id,actor_id,target_run_id,action,result,recorded_at`；角色不能自动获得所有用户医疗记录。

### EvaluationRun

字段：`evaluation_run_id,case_id,dataset_version,workspace_revision,configuration_fingerprint,model_binding_snapshot,prompt_schema_versions,feature_flags,expected_invariants,observed_run_refs,check_results,latency_metrics,usage_metrics,failure_artifact_refs,started_at,completed_at`。

CheckResult：`check_id,status:passed|failed|inconclusive,expected,observed,reason_code,evidence_refs`。一期Mock／确定性和浏览器自动化，不调用真实付费模型，不标记真实医学质量通过。功能开／关采用同一合成输入与隔离状态对照。

## 11. 关系、索引和迁移约束

- 会话数据索引至少包含thread_id；唯一(user_id,thread_id,message_seq)或thread已有归属约束后的(thread_id,message_seq)。
- FactVersion唯一(fact_id,version_no)，来源动作幂等键唯一；FactHead更新检查head_revision。
- SummaryRevision唯一(thread_id,revision)；SummaryItemVersion唯一(summary_item_id,revision)；建立按source_message_id及fact_version_id反查依赖的索引。
- SummaryTask幂等键包括thread、目标范围、基础版本和依赖快照；事件登记与业务提交同事务，claim／发布检查租约代次。
- ToolAttempt唯一(tool_call_id,attempt_no)；operation_key耗尽计数按逻辑任务范围持久化，不只存在内存。
- 资料唯一键区分知识库／会话范围、内容版本及处理配置；同内容跨会话不得合并成可越权的共享来源。
- 旧消息序号回填采用稳定排序并固化结果；不声称历史created_at能恢复未记录的真实先后。旧事实只迁移可核验来源，不臆造版本关系。
- 旧profile_memories不自动激活、发布或回填。已有安全／问诊状态兼容读取；需要的摘要由原会话内有效原文重建。
- 删除先撤权，再幂等清理数据库关系及外部索引；失败清理可补偿，但被删内容立即不可读。源被删除的摘要不能继续被检索。
- 有效账号画像版本独立于聊天存续；不得为溯源便利复制被删原文到画像，也不得恢复被撤销的健康事实。
- 既有生成Schema和字段索引在代码契约实现后重新导出；设计文档与实际代码状态分开记录。
