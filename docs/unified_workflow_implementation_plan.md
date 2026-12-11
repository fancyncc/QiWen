# Workflow 直接调度实施方案（v2）

本次删除 Orchestrator Agent、模型角色与对应请求，Workflow 代码直接管理任务派发、固定前后继、上下文交接、暂停、返工和发布。三个专业 Agent 与独立审核 Agent 保留自主工具循环。实际字段见 [完整 Schema](unified_workflow_contracts.schema.json) 和 [逐字段索引](workflow_fields.md)。

## 实际流程图

```mermaid
flowchart TD
    Q[用户 Query、已选附件] --> P[Workflow：归属、对象、病程、画像、前置安全和必要追问]
    P -->|正式任务| W[workflow_start：创建范围、目标、游标]
    W --> B[辨证 Agent：model → tools → model → validate]
    B -->|有效产物| F[方剂 Agent：model → tools → model → validate]
    F -->|候选或明确空候选| H[本草 Agent：model → tools → model → validate]
    H --> S[Workflow：综合正文、卡片、程序检查、冻结审查包]
    S --> R[审核 Agent：只读核验完整交付]
    R -->|通过且程序门禁通过| L[Workflow：签发单次发布许可]
    R -->|可返工且预算允许| T[Workflow：登记工单、失效受影响后缀]
    T -->|辨证问题| B
    T -->|方剂或候选安全问题| F
    T -->|本草问题| H
    T -->|仅正文综合问题| S
    P -->|风险、不可用、必要追问| A[可信模板验收]
    B -->|必要患者资料缺失| A
    F -->|必要患者资料缺失| A
    H -->|必要患者资料缺失| A
    R -->|必要追问、拒绝、预算耗尽| A
    A -->|标记主链未完成| L
    L --> C[事务内复核范围、版本、来源、正文、卡片及许可]
    C --> O[原子保存答复与状态、消费许可、写入 answer.final]
```

图中正文综合、冻结和验收裁定是 reviewer 节点内的程序步骤；主图显式专业节点为 bianzheng、formula、herb、reviewer，节点间调度边由 `consultation/graph.py` 定义。正式任务正常顺序固定为辨证→方剂→本草→审核，知识任务、空候选都实际执行四阶段。前置风险或必要追问属于辅助出口，不伪造专业阶段完成记录。专业 Agent 不能选择后继、跳过阶段、修改游标或签发许可。

每个专业节点先同步执行 `prepare_stage`，检查当前游标、真实前缀产物和阶段预算，生成程序派发记录、专业任务与实际执行记录。执行成功后保存带指纹和验收凭据的产物，由 Workflow 按固定 ORDER 推进唯一后继。各阶段仍保留原 multi-agent 的自主工具循环和累计上下文交接。

审核前沿用综合函数及程序规则生成完整正文、参考卡片和风险说明，再冻结审查包。审核 Agent 只读冻结产物与证据，提交逐项判定、问题和必要追问；Workflow 按规则决定发布、返工或可信模板出口。审核不能覆盖程序检测到的范围、来源、过敏、配伍、剂量和版本阻断。

## 字段与状态边界

所有契约拒绝额外字段并使用严格类型。[逐字段索引](workflow_fields.md) 列出完整字段、必填性、默认值、枚举、长度、范围及嵌套引用；跨字段校验以 contracts.py 为准。

| 字段或契约 | 生成方及含义 |
| --- | --- |
| architecture_version | 新运行由程序写入 workflow_sequential_agents_v2；历史 v1 保持原值 |
| workflow_definition_id | 新目标和游标固定为 qiwen_sequential_consultation_v2 |
| policy_version | 保留 sequential_review_v1；删除调度模型不改变审核政策 |
| workflow_state | 内部状态，替代 orchestration；保存 envelope、cursor、scope、goal、facts、artifacts、evidence、candidate、candidate_revision、prior_candidate_id、findings、repair_ticket、draft、review_attempt、acceptance、permit、limits、template_used，执行时补充 dispatch、current_task、review_attempt_id |
| stage_task | 替代 orchestrator_task；供专业 Agent 读取完整程序任务，审核节点提供程序目标文本 |
| WorkflowCursor | 当前阶段、1 起始索引、状态、真实完成引用、累计派发次数、返工轮数、范围指纹 |
| WorkflowDispatchRecord | 程序生成，origin=workflow；保存到 workflow_decisions.kind=workflow_dispatch |
| decision_id | 保留追溯关联，标识程序派发记录，不表示模型决策 |
| ExpertTask | 目标、派发、专业阶段、工具白名单、前序产物、范围、修复问题、模型步数上限 |
| StageInvocation | 实际执行派发记录；专业阶段仅绑定 task，审核阶段仅绑定 review_attempt |
| HandoffContext | 原 Query、对象模式、事实 ID、证据 ID、前序产物的 ID/版本/哈希；短摘要不替代原产物 |
| ExpertArtifact | 实际产物、输入引用、payload 类型/哈希、验收凭据、版本和生命周期 |
| CandidateEnvelope | 临床计划候选及来源指纹；与整份输出候选 ID 分离 |
| AnswerDraft / ReviewPackage | 冻结全部待验收内容，审核后不重建正文、卡片或来源 |
| ReviewAttempt / ReviewFinding | 审核执行情况和精确到目标/版本/字段路径的问题；旧阻断保留到有效解决 |
| RepairTicket | 由程序验收规则生成，绑定审核记录、范围、问题、失效后缀和恢复阶段 |
| ReleasePermit | 绑定范围、草稿、审查包、审核尝试、候选指纹和发布能力，只可消费一次 |

WorkflowDispatchRecord 的全部字段为 `decision_id, run_id, current_stage, stage_index, origin, purpose, goal_text, input_artifact_ids, evidence_ids, issue_ids, repair_ticket_id, reason_code, scope_sha256, created_at`。阶段与索引须一致；purpose=repair 必须绑定工单及问题，reason_code=review_repair；初始辨证为 initial_analysis，初始后继为 upstream_ready。

| 派发记录字段 | 类型与约束 | 写入规则 |
| --- | --- | --- |
| decision_id | 非空字符串，最多64字符 | 程序生成 UUID；被 ExpertTask 和 StageInvocation 引用 |
| run_id | 非空字符串，最多64字符 | 当前已登记运行，不能由 Agent 指定其他运行 |
| current_stage | bianzheng / formula / herb / reviewer | 取自 Workflow 当前固定节点 |
| stage_index | 整数1–4 | 对应 ORDER 的1起始索引，须与 current_stage 一致 |
| origin | 固定 workflow，默认同值 | 标明这是一条程序审计记录 |
| purpose | initial / repair | 存在当前返工工单时为 repair，否则 initial |
| goal_text | 字符串，最多1000字符 | 取自专业职责模板，不请求调度模型生成 |
| input_artifact_ids | ID数组，最多20项 | 当前 active 前序产物；完整版本/指纹由任务引用另存 |
| evidence_ids | 来源ID数组，最多60项 | 记录派发显式选择的证据；当前不额外筛选，为空数组；全部累计证据见 handoff_context.evidence_ids |
| issue_ids | ID数组，最多30项 | 初始为空；返工复制有效工单的问题ID |
| repair_ticket_id | ID或null，必填 | 初始为null；返工绑定登记工单 |
| reason_code | initial_analysis / upstream_ready / review_repair | 分别表示初始辨证、前序已就绪、审核要求返工 |
| scope_sha256 | 64位小写十六进制 | 当前范围快照指纹 |
| created_at | 字符串 | 程序写入时间 |

| 交接对象 | 字段含义与实际来源 |
| --- | --- |
| HandoffContext.original_query | 本轮原始用户问题，1–4000字符，始终保留，不被专业摘要替换 |
| identity_mode / scope_sha256 | clinical、knowledge 或 unresolved 以及当前范围指纹；知识任务不带入患者专属上下文 |
| fact_ids | 当前范围事实ID，最多256项；事实的肯定、否定、未知状态保存在 FactRecord 中 |
| inquiry_question_ids | 当前任务显式关联的既有问题ID，最多30项；目前初始化为空，实际问答事实由范围事实和现有追问状态承接 |
| prior_artifact_refs | 最多20项 ArtifactRef，每项含 artifact_id、revision、payload_sha256；专业 Agent 从当前 workflow_state 取得对应完整产物 |
| evidence_ids | 全部累计证据ID，最多128项；对应完整目录和持久化内容，不把ID当作已完成语义核验 |
| ExpertTask.input_artifact_refs | 与交接前序引用绑定，供存储、产物输入及验收比对 |
| ExpertTask.tool_allowlist | 按专业和 clinical/knowledge 模式由程序给出；辨证可附加本轮授权附件工具 |
| ExpertTask.max_model_steps | 当前辨证6、方剂8、本草12，同时受全局模型/工具/token/时长预算约束 |
| StageInvocation.expert_task_id / review_attempt_id | 二者恰好有一个非null；reviewer仅关联审核尝试，专业阶段仅关联真实任务 |

`workflow_state` 是图内运行容器，不是对外响应 DTO；其成员分别由严格契约约束。前端收到的是脱敏 flow/verification/进度及最终冻结展示，不接收整个容器。不得把内部字段改名误当作历史数据库迁移：历史记录仍保持原始键和值。

普通阶段状态为 pending→running→completed→下一阶段 pending。必要追问为 awaiting_input，执行异常为 failed。审核通过后签发许可并进入提交阶段，单次消费与最终事件落库处于同一事务。

## 返工与预算

审核 revise 且有阻断问题时，Workflow 选择最早责任阶段。方剂来源、候选过敏、配伍和剂量问题至少回方剂，再执行本草和审核；仅综合文本问题重新综合并审核。

回退前校验数据库内登记的完整工单与当前工单一致、运行/scope 一致、状态 executing、游标恢复阶段及轮次一致；关联审核须为本运行实际完成且 verdict=revise 的记录。受影响产物标为 superseded，完成引用标为 invalidated，候选与旧许可失效。未受影响前缀保留，后缀必须实际重做，最后重新冻结和审核。

默认最多12次阶段派发、2轮返工；审核最多6次模型决策、12次工具调用，同时受全局预算限制。返工前检查完成整个后缀的剩余派发数，预算不足不启动返工。必要追问仅发布可信模板，main_chain_completed=false；下一轮基于已提交业务事实重新建立合法主链。

## 代码改造与迁移

| 模块 | 实现职责 |
| --- | --- |
| consultation/graph.py | 固定四节点，普通、辅助、返工、发布边 |
| consultation/state.py | 范围、初始化、前缀守卫、预算、上下文发布 |
| consultation/tasks.py | 同步派发、审计记录、固定推进、登记工单验证 |
| consultation/artifacts.py | 实际专业循环、证据、产物、候选溯源 |
| consultation/contracts.py | v2 契约和固定顺序验证 |
| agents/multi.py / consultation/knowledge_agents.py | 保留专业自治循环，读取 stage_task 与完整累计上下文 |
| verification/ | 保留独立审核、冻结包、程序阻断、返工裁定与单次许可 |
| model.py / evaluation/runtime.py | 移除 orchestrator 注册、探针和测评调用；行为版本升至 v10 |
| 前端展示与事件 | 同时识别 v1/v2，原样展示冻结结果，task.started 驱动进度 |

删除 consultation/orchestrator.py，不引入替代调度 LLM。新配置 QIWEN_WORKFLOW_MAX_STAGE_DISPATCHES 默认12、范围4–12；旧 QIWEN_ORCHESTRATOR_MAX_STAGE_DISPATCHES 仅为弃用别名，新配置优先。QIWEN_MODEL_ORCHESTRATOR 不再启用角色。

数据表不重建，历史包和哈希不重写；旧 kind=orchestrator、旧事件和 v1 消息只供读取。新运行使用独立 run_id 和新图，不把旧检查点当作本轮产物。完整旧设计见 [v1 历史档案](archive/v1_unified_workflow_implementation_plan.md)。

## 验收交付顺序

1. 固定边、真实四阶段、知识及空候选全链；派发 origin=workflow。
2. 原生和 JSON 协议下调度模型请求为零；旧角色覆盖项不能启用该角色；新旧预算优先级、边界合法。
3. 验证追问、后缀返工、伪造工单、旧阻断、取消、审核后篡改、来源变更及许可重复消费。
4. v1/v2 前端冻结展示测试，全量前后端回归、TypeScript、ESLint、Schema --check。
5. 备份实际 Docker 数据卷，docker compose up --build -d，检查前后端健康及 /api/health、/chat。
6. 核对差异及敏感内容，创建本地提交，写入 [本轮验证记录](unified_workflow_validation.md)，不推送远程。
