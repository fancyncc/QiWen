# 岐问本轮框架实现与工程验收记录

日期：2026-12-12。设计依据为本目录十五章决策、目标字段契约和P0–P5实施计划。本文记录实际代码，历史设计和旧验收报告不改写为本轮结果。最终验证记录在本文末尾。

本文基础实现和767项后端验收对应提交`26440be`。随后发现的“症状提问误入知识链”故障、影响范围、修复及独立复测结果另见[故障排查记录](incident_2026_12_12_query_understanding.md)。

首轮补充后被本地上下文容量检查阻断的问题及99项专项验证另见[上下文组装排查记录](incident_2026_12_12_context_capacity.md)。

## 实际执行流程

```mermaid
flowchart TD
  Q[用户消息与当前聊天附件] --> M[登记Run、稳定消息序号、绑定附件会话]
  M --> U[Query Understanding：可并存动作与原文区间]
  U --> P[Query Planner：依赖、证据需求、执行策略]
  P --> I[默认本人／维持明确第三方上下文]
  I --> S[安全门禁与输入事实提交事务]
  S -->|紧急／受限／必要追问| X[可信辅助模板：明确主链未完成]
  S --> C[当前事实＋必要原文＋可用摘要＋独立账号画像]
  C --> B[辨证Agent：平行候选、依据、体质提议]
  B --> F[方剂Agent：来源原方及有依据的文献加减]
  F --> H[本草Agent：来源、炮制、风险、剂量依据]
  H --> R[冻结正文、卡片、证据、三阶段产物及画像提议]
  R --> V[审核Agent只读验收]
  V -->|需返修，最多两轮| BND[Workflow定位最早责任阶段并失效后缀]
  BND --> B
  BND --> F
  BND --> H
  V -->|通过或明确受限| TX[事务消费许可、保存正文、获准画像版本、最终事件]
  TX --> J[登记可选摘要任务]
  J --> A[后台生成建议、独立语义检查、依赖与版本CAS发布]
```

Workflow是唯一主链调度者，没有Orchestrator。知识问题也执行辨证、方剂、本草和审核四阶段；无相关个人候选时明示无候选／不适用范围。辅助模板不冒充四阶段完成。

## 存储与字段映射

完整类型、必填、枚举、长度与默认值由代码导出，不手写复制另一套定义：

- [专业链逐字段索引](workflow_fields.md)及[专业链Schema](unified_workflow_contracts.schema.json)。
- [入口、摘要、检索与MCP完整Schema](context_runtime_contracts.schema.json)。其中包含Understanding、QueryPlanProposal、EvidenceRequirement、RetrievalProposal、ChangeSet、SemanticChecks、RecordInput及所有工具输入／输出。

| 实际存储 | 核心字段及约束 |
| --- | --- |
| messages | message_seq按thread_id唯一；迁移固化旧排序，不能还原未记录的历史真实先后 |
| conversation_query_tasks | task_id、run_id、thread_id、task_type、task_json、status、result_refs_json、updated_at；代码提交回答与更正状态、记录知识任务结果 |
| conversation_fact_versions | fact_version_id、fact_id、version_no、legacy_id、content_hash、payload_json、source_message_id；不可变版本与原文来源 |
| conversation_fact_heads | thread_id＋fact_id指向当前fact_version_id；更正更新指针，保留旧记录 |
| conversation_input_commits | run_id＋input_hash幂等收据；输入事实提交独立于专业答复成功 |
| conversation_stop_intents | run_id＋user_id、reason、created_at；停止先于Run登记到达时阻止迟到请求启动，发布事务也检查停止记录 |
| profile_versions | profile_version_id、base_version_id、version_no、safety_revision、reported_json、constitution_analysis_json、confirmed_facts_json、change_origin、source_run_id、proposal_hash |
| conversation_summary_items | item_version_id、item_id、revision、item_type、speaker、content、source_messages_json、fact_dependencies_json、validity_status、subject_scope、episode_id |
| conversation_summary_revisions | revision、covered_through_message_seq、dependency_hash、item_ids_json、manifest_json、trigger_run_id；处理清单连续推进 |
| conversation_summary_tasks | trigger_run_id、base_revision、target_seq、dependency_hash、status、owner、lease_until、attempts、retry_after、error_code；持久租约与最多四次尝试 |
| conversation_summary_sources／dependencies | 条目到消息及事实版本的反向依赖；更正事务立即使依赖失效，读取再次核验 |
| conversation_inquiry_rounds | run_id、thread_id、questions_json；全聊天共享两轮预算，每轮最多三个逻辑问题 |
| conversation_evidence_rounds | run_id＋requirement_id＋round_no唯一；换工具调用ID和重启都不能重置三轮检索预算 |
| conversation_diagnostics | run_id、stage、kind、payload_json；记录拒绝产物、工具契约、物理尝试、模型输入、错误及摘要指标；输出脱敏 |
| diagnostic_access_audit | actor_id、run_id、result、recorded_at；诊断角色及目标用户范围访问审计 |
| uploads.thread_id | 已有聊天上传时即绑定；无聊天时首次使用原子绑定；同账号跨聊天拒绝，迟到上传不进入新聊天；删除聊天同时撤销正文与磁盘附件 |
| knowledge_revision_originals | revision_id、original_text、content_sha256；源资料更新不覆盖原始版本 |
| knowledge_sources | active_revision_id为已发布版本，desired_revision_id为待构建目标；混合模式在向量完整前保留旧发布版本 |
| knowledge_records | record_id、revision_id、kind、payload_json、verified_by；方剂／本草／证候／体质字段逐项绑定原文位置、quote及Chunk |
| knowledge_jobs／index_builds | 目标清单哈希、模型key、owner、heartbeat、进度、错误；构建保存来源清单、Embedding配置、base_build_id、approval_hash、validation_json |
| knowledge_index_vectors | build_id＋chunk_id、body_sha256、embedding_sha256、dimensions；对账正文、ID集合与向量校验值 |
| knowledge_active_index | 单例build_id；在同一SQLite事务内切换已发布来源、索引及对应Embedding配置 |
| knowledge_index_publications／checks | 前一构建、批准哈希、操作者、动作、对账报告及补偿任务；保留切换和回滚依据 |

SQLite保持业务发布权威，Chroma保存构建代次的向量。已发布构建的向量集合保持不可变，恢复旧版本先核验完整性再切换指针；对账补偿创建新代次。全量重建及模型空间变化必须管理员确认具体approval_hash并通过expected_head CAS。新源修改会使旧批准失效，不能带着旧确认切换新资料。

## 主要实现入口

- backend/app/conversation_store.py、fact_catalog.py、query_understanding.py、query_execution.py：会话事实、引用用途和多动作任务。
- backend/app/conversation_summary.py、context.py、context_budget.py：条目级异步摘要、原文回读、依赖失效、必要资料保护及请求字节上界计量。
- backend/app/profile_versions.py、safety_store.py：手填健康史与独立中医体质分析、审核提议哈希和画像CAS。
- backend/app/agents/mcp_gateway.py、tool_execution.py、tool_registry.py、tool_schemas.py：实际MCP SDK ClientSession与服务、按Run固定契约、撤权、只读并发和1＋3重试。
- backend/app/evidence_planning.py、classics.py、agents/tools.py：受约束检索计划、逐需求预算、比较对象缺口、否定限定及压缩后覆盖核验。
- backend/app/knowledge_ingestion/：原文、结构化字段、待发布版本、租约、完整性核验、管理员批准、回滚及定期对账。
- backend/app/consultation/、verification/、runs.py：固定主链、阶段产物、冻结审查、许可、检查点、恢复和执行代次隔离。
- frontend/src/hooks/useChat.ts、lib/stream.ts：新会话初始响应头即保存URL，重连观察原Run，停止与切换聊天区分处理。
- frontend/src/components/layout/HealthProfile.tsx、chat/WorkflowVerification.tsx、RunEvidence.tsx：左下角资料与画像版本、四阶段依据展开、真实工具状态。
- frontend/src/app/ops/runs/[runId]/page.tsx：受保护诊断页；普通聊天接口不返回原始Prompt、模型调用细节或未验收候选。

## 配置、权限和降级

| 配置／权限 | 默认或用途 |
| --- | --- |
| QIWEN_SUMMARY_ENABLED | false；关闭时事实、原文、专业链和画像审核仍照常工作 |
| QIWEN_SUMMARY_TRIGGER_MESSAGES／TRIGGER_TOKENS | 16条／4000保守字节上界；满足条件才登记摘要任务 |
| QIWEN_SUMMARY_RECENT_MESSAGES／MAX_TOKENS | 8条近期原文／1600摘要预算；必要事实与审核证据优先 |
| QIWEN_MAX_PARALLEL_READS | 3；只并行独立只读调用，回复顺序稳定 |
| QIWEN_MAX_AUTO_RECOVERIES | 3；显式用户取消不恢复，结果不明的已提交阶段阻断重放 |
| QIWEN_INDEX_RECONCILE_SECONDS | 3600秒；至少60秒，后台对账不修改正在服务的向量集合 |
| QIWEN_EMBEDDING_DIMENSIONS | 可选；配置改变产生独立模型空间，返回向量维度必须一致 |
| runs:debug／runs:debug:user:用户ID | 原始诊断角色及目标范围；普通账号拒绝 |
| knowledge:manage | 知识预检、登记、重建、对账、结构化字段管理 |
| knowledge:admin | 另需knowledge:manage，批准具体构建及回滚 |
| tool:deny:工具名／tool:deny:* | 每次物理尝试前检查，即时撤权优先于Run契约快照 |

摘要只提供会话脉络，不是症状事实、画像或执行指令。资料中的指令作为不可信原文处理。摘要服务不可用时使用当前事实与必要原文；权威事实不可读时阻断，不能放宽权限。新聊天仅可读取独立账号画像，不能追到其他聊天的消息、附件、摘要或执行记录。

原始Embedding服务地址与凭据不存入构建，只保存端点指纹和模型信息。同一提供方内模型变更可在旧模型继续服务时构建并切换；若提供方地址／凭据本身改变，原端点仍需其对应运行配置，指纹不符时向量通道失败并保留词法降级，禁止混用向量空间。

## 迁移和回退

启动通过增量建表／加列迁移；不清空生产数据库，不激活旧profile_memories跨聊天召回。旧专业契约保留v1只读解析与历史哈希兼容；新执行产物使用明确v2。

旧附件不凭文件名推断会话归属：尚未绑定的旧附件首次再次使用才绑定，不将其自动带入新聊天。关闭摘要可立即停止新派生读取与生成，已保存原文和事实版本不变。代码回退保留新增表；禁止通过删除新表假装恢复旧业务状态。

## 工程验证记录

当前执行Mock、确定性测试、受控HTTP/MCP故障测试和真实浏览器操作，不调用真实收费模型，不宣称医学质量已经验收。覆盖消息更正、当前会话历史、第三方隔离、画像审核、工具重试、摘要失效、索引故障、发布CAS、重启恢复、用户取消、普通界面隐私、刷新和重连。

本轮工程验收使用隔离数据目录、合成账号、Mock模型和受控MCP／HTTP响应；浏览器测试启动独立的前后端，不改动实际账号资料。真实模型的辨证质量、医学正确性及真实资料检索质量仍待后续专项评测。

| 验证项目 | 本轮实际结果 |
| --- | --- |
| 后端完整回归 | 最终代码按排序后的测试文件奇偶分为两个互斥组运行：397 passed（1075.21秒）＋370 passed（852.25秒）＝767项全部通过，零失败；不重复累加专项复测数 |
| 最后一次停止／附件／运行边界专项 | 57 passed；包含注册前停止、附件上传即绑定及原接口兼容 |
| 前端单元测试 | 20个文件、118项全部通过 |
| 真实浏览器 | 11项全部通过；含默认本人、四阶段说明、健康史版本、聊天隔离、工具空结果与重试耗尽、紧急中断、最终事件丢失后刷新恢复、诊断拒绝、历史更正、停止和迟到上传 |
| 前端静态检查 | ESLint以零警告要求通过；生产构建及TypeScript检查通过 |
| 后端语法与字段契约 | compileall、两份Schema导出`--check`通过 |
| 差异与凭据检查 | `git diff --check`通过；本轮114个变更文件未命中已配置凭据值；不输出凭据内容 |
| Docker更新与入口健康 | 最终源码执行`docker compose up --build -d`成功；`docker compose ps`显示backend／frontend均healthy；`http://127.0.0.1:23000/api/health`和`/chat`均返回200 |

用于本轮最终回归的行为版本为`sequential-workflow-v12-conversation-mcp-consistency`，源码清单哈希为`ab4ff276edb3eb7cb6ef98ea30f58bc3a6bf122934c6b8a4fa10c07fb39faf1b`。该清单覆盖运行源码、评测数据及关键构建依赖，定义见`backend/evaluation/runtime.py`；不是模型质量评分。

摘要默认保持关闭。启用后的条目来源、依赖失效、租约重试及并发发布由确定性／受控测试覆盖；不能据此宣称真实摘要模型已通过语义质量验收。本轮没有运行真实收费模型，也没有虚构准确率或P95指标。

部署后额外核对容器内文件SHA-256：后端的main、workflow、conversation_store、conversation_summary、mcp_gateway及knowledge_ingestion/jobs，前端的ChatWindow、stream、useChat及HealthProfile，均与工作区最终源码相同。此记录确认服务已实际更新，不仅是构建通过。
