# 岐问统一工作流与独立验收 Agent：详细实施计划

状态：核心实现已接入；实际部署及验证结果见 [验收记录](unified_workflow_validation.md)。最初方案日期：2026-12-10。

逐项审核入口：[流程图与完整字段审核稿](workflow_review_packet.md)，集中展示主链、Agent内部循环、审核返工、交接时序和本文字段字典。

本计划承接 [统一架构设计](unified_workflow_design.md)，并将其中的独立 reviewer 明确升级为 **Review & Verification Agent（审查核验 Agent，简称验收 Agent）**。目标结构为 **一套 Workflow + 一个 Orchestrator + 三个专业子 Agent + 一个独立验收 Agent**。现有 `review_agents()`／`ReviewResult(approved, reason)` 被新验收契约替代，不在旧 reviewer 后额外叠加一套含义重复的审批。

**固定主链：用户Query → 辨证Agent → 方剂Agent → 本草Agent → 审核Agent → 最终答复。** Orchestrator调度这四个阶段，Workflow在总体上限制顺序、交接、暂停、白名单返工和提交。保留之前multi-agent各阶段内部的自主工具调用。本计划已撤回自由选择专家、按需省略阶段和仅辨证提前完成的设计；无候选不等于未执行方剂／本草。

本文定义目标流程、字段、状态、存储、接口、代码改造和验收标准。核心契约、主链、独立审核、返工、存储、接口与前端已接入代码。实际字段约束以 [导出 Schema](unified_workflow_contracts.schema.json) 为准，当前模块映射和执行行为见 [Agent 文档](agent.md)。本计划的文件拆分属于职责划分，实际实现将 dispatcher/artifacts 合并在 consultation/orchestrator.py，将 policy/findings 合并在 verification/engine.py，将只读审核工具放在 verification/agent.py，将存储统一在 consultation/store.py；三个专业子图继续复用 agents/multi.py。

## 1. 实现范围与基本约定

### 1.1 最终职责

| 组件 | 职责 | 控制边界 |
| --- | --- | --- |
| Workflow | 限定辨证→方剂→本草→审核的总流程，约束阶段交接、权限、追问、预算、取消、返工与提交 | 程序检查整体流程合法性，不固化Agent内部每一步推理和工具选择 |
| Orchestrator Agent | 沿固定顺序调度四个阶段，为当前Agent准备任务与上下文、交接结果、协调追问并执行审核返工 | 当前阶段由游标绑定，后继由固定顺序确定；审核结论不能被它覆盖 |
| 辨证 Agent | 证候、病机、鉴别、治法和相关证据 | 不能替患者补造事实或直接选定未经核验处方 |
| 方剂 Agent | 对比实际来源条目、解释选择、形成候选或无候选结果 | 不能自行把剂量证据标为已核验 |
| 本草 Agent | 组成、炮制、药性、配伍、过敏、特殊风险和剂量核对 | 返回专业核对建议；不能替代整轮验收 |
| 验收 Agent | 作为最后阶段，独立复核事实忠实度、证据支持、专家一致性、候选与正文一致性、风险表达及任务完成度 | 由Orchestrator依序调度、独立上下文只读审查；程序执行其验收与门禁，Orchestrator无权改判 |

### 1.2 共同字段规则

- 全部新 Pydantic 模型使用 `extra="forbid"`、严格类型和有限长度；不能用任意 `dict` 承载决定权限的字段。TypeScript 类型由同一契约对齐。
- `ID` 为服务端生成的不透明字符串，最长64字符；现有古籍、药材及外部来源标识使用 `SourceID`，最长200字符，按来源命名空间校验。模型只能引用输入中已有 ID。
- `Hash` 为64位小写 SHA-256 十六进制串；时间为 UTC ISO-8601 字符串。耗时为非负整数毫秒。版本为正整数；计数从0开始。
- 表中 `T?` 表示字段必须出现但允许 `null`；`T[]` 表示必须出现、可以为空的数组。标为“可省略”的兼容字段除外。内部 ID、版本、哈希、预算、权限和时间均由程序写入。
- 文本默认最长1000字符、数组默认最多50项；特别规定的字段使用其单独限制，超限报错不截断。事实及证据正文属于受归属保护的业务数据，不进入普通日志或 metadata-only 回放。
- 模型自评、工具执行成功、Schema 合法、程序阶段验收、最终发布许可分别保存。任何单个 `approved=true` 都不能代表上述所有状态。

## 2. 完整流程与三种循环

```mermaid
flowchart TD
    A[接收请求、鉴权和附件归属] --> B[恢复成功状态、确认对象和病程]
    B --> C[绑定问答与事实、适用画像、安全预审]
    C -->|可进入正式问答| BZ
    C -->|必要补充| Q[统一生成待答项]
    C -->|风险阻断| X[固定风险提示]
    C -->|只读资料清单| N[确定性资料清单]

    subgraph MAIN[固定主链：Orchestrator负责阶段调度与交接]
        BZ[辨证Agent：自主分析与工具调用] -->|验收产物并传递| FM[方剂Agent：自主比较与查询]
        FM -->|验收产物并传递| HB[本草Agent：自主核对与补证]
        HB --> S[整理综合结果与卡片]
        S --> F[冻结完整答复包]
        F --> G[确定性预核验]
        G -->|可进入末端审核| R[审核Agent：独立验收]
    end

    BZ -->|必要补充| Q
    FM -->|必要补充| Q
    HB -->|必要补充| Q
    Q --> AUX[辅助答复模板校验：不标记主链完成]
    X --> AUX
    N --> AUX
    AUX --> P[执行审核结果与程序门禁]
    G -->|范围或权限失效| FAIL
    R --> P
    P -->|返工| T
    T[生成白名单返工单]
    T -->|白名单回退到辨证| BZ
    T -->|白名单回退到方剂| FM
    T -->|白名单回退到本草| HB
    T -->|仅整理文字| S
    P -->|需要患者补充| Q
    P -->|拒绝且可安全收束| X
    P -->|放行| J[事务内重新核对全部版本与许可]
    P -->|故障或无法安全收束| FAIL[失败结束，不提交成功答复]
    J --> Z[原子保存答复、状态和最终事件]
    Z --> END[发送 answer.final]
```

三种循环各自计数：

1. **专家工具循环**：单个专家的模型—工具交互，复用 `agents/runtime.py`；不能改变工作流路由。
2. **阶段推进与交接**：Orchestrator只能调度当前游标对应的Agent，完成后按辨证→方剂→本草→审核交接；建议整轮最多12次阶段派发，含审核和受限重试，不包含单纯advance事件。
3. **整体验收返工循环**：验收问题回到责任节点，产生新草稿后重新冻结、核验；建议最多2轮返工。与现有候选修订预算同时约束，任何一项先耗尽即停止对应修订。

循环计数属于整轮运行，不随专家、协议切换、候选 ID 或新审查包重置。一次返工单可包含多个问题，计一次返工轮；实际改变候选时另消耗一次候选修订额度。

正式问答的正常前进路径只有一条。常见返工沿用原multi的审核→方剂→本草→审核；其他回退必须由代码白名单和有效审核单批准，回退后按原顺序重做受影响后缀。前置暂停／阻断不算主链执行成功。阶段内仍使用原有model→tools→model→validate，Orchestrator不替专家决定每次工具调用。

## 3. 路由、验收范围与结束状态

### 3.1 ResultKind：本轮交付的业务类型

| 值 | 含义 | 必需的产物或检查 |
| --- | --- | --- |
| `knowledge` | 公开知识解答 | 辨证、方剂、本草按知识任务依次执行，最后审核；不读取个人画像，不强造方剂候选 |
| `clinical_analysis` | 病例的初步辨证及分析，无可展示方剂参考 | 三个专业阶段均已执行，方剂／本草可记录无候选／证据不足，再由审核Agent验收 |
| `formula_reference` | 含具体方剂组成的参考分析 | 辨证、方剂、本草、候选及来源核对、验收 Agent；剂量逐项独立判断 |
| `clarification` | 等待用户确认或补充 | 待答项及来源、追问政策、对象绑定；确定性模板可豁免模型验收 |
| `risk_notice` | 已触发风险或无法释放候选的提示 | 对应程序风险发现、白名单模板、发布内容门禁 |
| `requirements` | 只读列出已知资料及真实待答项 | 只读状态快照、确定性模板、无新医学推断 |

`result_kind`只表示最终交付内容，不决定省略哪些Agent。所有正式分析结果必须有辨证、方剂、本草和审核的真实阶段记录；模型不能通过改标knowledge／clinical_analysis绕过主链。方剂候选为空时，仍由方剂Agent说明比较结果，本草Agent实际处理该产物并说明可核对范围。知识检索与解释能力在相应专业阶段内复用，不设绕过四阶段的知识直答出口。`formula_reference`不等同于个人可执行处方。

所有模型生成的最终内容都经过验收 Agent。确定性追问、风险提示及只读清单使用版本化固定模板，可由程序验收，记录 `review_mode=deterministic_template`；模板必须无自由生成临床文字。当前紧急风险可以立即走该路径，不等待模型队列。任何模板插入模型生成的医学判断都应重新标记为模型内容并接受语义验收。

### 3.2 状态分开存放

| 状态域 | 枚举 | 说明 |
| --- | --- | --- |
| `chat_runs.status` | 沿用当前 `running / cancelling / completed / failed / cancelled` | cancelling 不允许成功提交，不以临床结论改变基础运行表状态 |
| `workflow_phase` | `preparing / routing / consulting / drafting / verifying / repairing / awaiting_commit / terminal` | 程序执行阶段，等待用户属于本轮完成后的业务结果 |
| `artifact_status` | `completed / need_user_input / insufficient_evidence` | 专家任务的业务产物状态，执行故障另存 |
| `artifact_lifecycle` | `active / superseded / rejected` | 是否可供当前下游使用 |
| `task_status` | `queued / running / completed / failed / cancelled / invalidated` | 调度任务执行状态 |
| `review_execution_status` | `running / completed / unavailable / invalid_output / cancelled` | 验收 Agent 是否成功运行；running 仅用于正在执行的记录 |
| `review_verdict` | `pass / revise / needs_input / reject` | 仅在 execution 为 completed 时存在的语义建议 |
| `acceptance_action` | `release / repair / ask_user / restrict / abort` | 确定性策略的最终控制动作 |

`completed` 只表示整轮正常交付。追问、受限提示也可完成；页面通过 `result_kind` 和 `release_status` 区分，不把完成图标当作个人处方批准。

## 4. 权威输入：RunEnvelope、ScopeSnapshot 与病例事实

### 4.1 RunEnvelope：运行与版本外壳

| 字段 | 类型 | 写入者与用途 |
| --- | --- | --- |
| `schema_version` | int，初值1 | 服务端契约版本 |
| `architecture_version` | string | 固定`workflow_sequential_agents_v1`，标识顺序四阶段架构 |
| `workflow_cursor` | WorkflowCursor | 四阶段顺序、当前位置和交接记录，见第6节 |
| `policy_version` | string≤80 | 本轮不可变的调度与验收规则版本 |
| `hash_schema_version` | int，初值1 | 新结构的规范化和指纹覆盖规则版本 |
| `plan_fingerprint_version` | `legacy_v1` | 现有 CandidatePlan fingerprint 算法独立标记 |
| `run_id` | ID | 沿用当前运行标识 |
| `thread_id` | ID | 当前会话 |
| `user_id` | ID | 服务端鉴权绑定；不接受模型或请求体覆盖 |
| `source_message_id` | ID | 本轮用户消息 |
| `original_query` | string，1～4000字符 | 原始query，贯穿四阶段，受业务归属保护，不进入metadata回放 |
| `selected_upload_ids` | ID[]，最多5 | 已校验归属的本轮附件 |
| `workflow_phase` | WorkflowPhase | 程序推进 |
| `result_kind` | ResultKind? | 路由后确定，准备阶段可为空 |
| `started_at` | Timestamp | 审计时间 |
| `scope` | ScopeSnapshot | 当前范围和版本快照 |

取消信号、单调时钟 deadline、活跃网络对象及 `RunBudget` 放在现有 `InvocationContext`，不序列化为模型可修改状态；事件里只投影预算快照和停止原因。

### 4.2 ScopeSnapshot：所有个人产物共享的范围绑定

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `identity_mode` | `clinical / knowledge / unresolved` | 从当前身份解析结果映射 |
| `subject` | string≤80 | 沿用当前对象标识；未知保留 `unknown` |
| `subject_confirmed` | bool | 已确认才能形成个人分析 |
| `subject_epoch` | int≥0 | 沿用对象切换序号 |
| `episode_id` | ID? | 当前会话病程；知识或未确定对象可空 |
| `episode_version` | int? | 病程业务库版本，未有持久化病程为空 |
| `safety_state_version` | int≥0 | 沿用业务会话状态版本 |
| `profile_revision` | int? | 本人已确认画像版本；知识／代问无适用画像时为空 |
| `profile_sha256` | Hash? | 仅对实际适用的画像计算，复用现有患者指纹语义 |
| `facts_sha256` | Hash | 程序对规范化后的有效事实集合及来源绑定计算 |
| `inquiry_sha256` | Hash | 当前病程有效待答项、已答记录和未知项的摘要 |
| `scope_sha256` | Hash | 服务端对 run／thread、以上字段及有效附件内容指纹计算 |

知识任务的四阶段均不装载个人事实或画像；知识scope中个人字段为空，事实集合为空集合。`episode_version`绑定读取时版本，事务提交时可按现有规则递增，不以提交后的版本反过来修改本轮已审快照。

### 4.3 FactRecord 与 FactSource

| FactRecord 字段 | 类型 | 说明 |
| --- | --- | --- |
| `fact_id` | ID | 程序映射到现有事实 ID，无 ID 的旧事实通过版本化迁移分配 |
| `category` | string≤80，受控词表 | 症状、安全、病程等；词表由代码维护 |
| `entity` | string≤100 | 事实实体 |
| `subject` | string≤80 | 所属对象 |
| `assertion` | `present / absent / uncertain` | 保留否定和未知，未报告不等于 absent |
| `temporal_scope` | `current / past / ended / unknown` | 事实时间属性 |
| `confirmation` | `explicit / user_confirmed / pending` | 明确原文、用户确认或待确认；不把抽取成功当成用户确认 |
| `value_text` | string≤1000 | 原有事实的受控投影，保留必要原意 |
| `sources` | FactSource[]，至少1、最多10 | 实际用户消息、附件或已确认画像来源 |

| FactSource 字段 | 类型 | 说明 |
| --- | --- | --- |
| `kind` | `message / attachment / confirmed_profile` | 来源类型 |
| `source_id` | ID | 消息、上传记录或画像事实 ID |
| `source_revision` | string≤100? | 来源有版本时记录 |
| `quote` | string≤1000 | 实际原文；仅受权限保护的上下文和审计可读 |
| `start_char`、`end_char` | int≥0? | 附件或消息有偏移时同时存在，end 为半开区间终点 |
| `collected_at` | Timestamp | 原始采集时间 |

所有支持／反对事实 ID 通过 `FactRecord` 解析；摘要和专家文本不能作为新患者事实来源。

## 5. 证据、工具观察和登记

### 5.1 EvidenceRecord

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `evidence_id` | SourceID | 本轮内部可见证据标识，不复用不同类型的裸数字 |
| `kind` | `classics / formula / herb / dosage / attachment / rule` | 证据类型 |
| `source_id` | SourceID | 权威存储中的实际来源键 |
| `source_version` | string≤200 | 来源版本；现有无版本种子使用内容指纹派生版本 |
| `source_sha256` | Hash | 权威来源内容指纹 |
| `excerpt` | string≤4000 | 提供给模型的实际片段 |
| `excerpt_sha256` | Hash | 精确片段指纹 |
| `locator` | EvidenceLocator | 定位信息 |
| `provenance_refs` | SourceRevisionRef[]，最多20 | 支持同一片段关联多个公开来源 |
| `observation_id` | ID | 取得该证据的真实工具观察 |
| `visibility` | `public / current_run_private` | 附件固定为本轮私有 |
| `verification_status` | `source_verified / unverified / invalid` | 指来源可核对状态，不代表医学结论正确 |

`EvidenceLocator` 字段：`title:string≤300`、`chapter:string≤300?`、`paragraph:int≥0?`、`start_char:int≥0?`、`end_char:int≥0?`。不具备页码的附件不得编造页码。`SourceRevisionRef` 字段：`source_id:SourceID`、`revision_id:string≤200`、`sha256:Hash`；均从资料目录和实际内容取得。

### 5.2 ToolObservation

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `observation_id` | ID | 程序分配 |
| `run_id` | ID | 当前运行 |
| `task_id` | ID? | 所属专家任务；验收工具调用可空 |
| `review_attempt_id` | ID? | 所属验收尝试；与 task_id 至少一个存在 |
| `actor` | `bianzheng / formula / herb / reviewer` | 工具调用方 |
| `tool_name` | string≤80，注册枚举 | 不接受任意工具名 |
| `arguments_sha256` | Hash | 规范化参数的指纹；原参数仅进受保护存储 |
| `outcome` | `success / no_match / denied / timeout / invalid_arguments / dependency_unavailable / repeat_limit` | 从现有工具结果映射 |
| `evidence_ids` | SourceID[]，最多100 | 实际返回且已登记的证据 |
| `result_sha256` | Hash? | 成功或 no_match 的实际返回值指纹 |
| `started_at` | Timestamp | 程序写入 |
| `duration_ms` | int≥0 | 实际耗时 |

失败观察不生成成功证据。所有登记、读取和缓存命中均保留真实来源；模型给出不存在的证据 ID，不能通过补登记使其合法。

## 6. Orchestrator：固定阶段游标、交接与任务外壳

### 6.0 WorkflowCursor：总体顺序的唯一依据

`StageName=bianzheng / formula / herb / reviewer`；`ExpertName=bianzheng / formula / herb`，用于三个专业产物。审核使用独立的ReviewPackage／ReviewAttempt契约，但同样由Orchestrator作为第四阶段调度。synthesis是本草与审核之间的结果整理步骤，不是第五个自由调度Agent。

| 字段 | 类型 | 写入与约束 |
| --- | --- | --- |
| `workflow_definition_id` | 固定`qiwen_sequential_consultation_v1` | 程序绑定本轮工作流定义 |
| `stage_order` | 固定四元组`[bianzheng,formula,herb,reviewer]` | 不能由模型、请求或结果类型修改 |
| `current_stage` | StageName或`finished` | 当前允许执行的阶段；首轮从bianzheng开始 |
| `stage_index` | int，1～4或完成时5 | 必须与current_stage对应 |
| `stage_status` | `pending / running / completed / awaiting_input / failed` | 阶段执行状态，不等同于审核通过 |
| `current_dispatch_id` | ID? | 当前一次阶段调用的程序标识 |
| `stage_dispatch_count` | int≥0 | 每实际调用一次专业或审核Agent加1，整轮最多12 |
| `completed_stage_refs` | StageCompletion[]，最多12 | 包含阶段实际完成记录和有效性；不凭正文推断完成 |
| `repair_round` | int≥0 | 整轮审核返工数，不随回退重置 |
| `repair_ticket_id` | ID? | 回退时必须有对应有效返工单 |
| `scope_sha256` | Hash | 游标与当前病例范围一致 |

`StageCompletion={dispatch_id:ID, stage:StageName, artifact_ref:ArtifactRef|null, review_attempt_id:ID|null, outcome:completed|no_candidate|insufficient_evidence|passed|revise|needs_input|rejected, lifecycle:active|invalidated, scope_sha256:Hash, completed_at:Timestamp}`。专业阶段必须有artifact_ref且review_attempt_id为空；审核阶段相反。no_candidate和insufficient_evidence表示Agent确实执行后的结果，绝不由执行器代填来冒充执行。

正常转移只有`bianzheng→formula→herb→reviewer→finished`。每次advance检查当前阶段已返回、程序验收合格、前缀有效；审核转finished另要求pass和发布门禁满足。必要追问将当前阶段设awaiting_input并结束本轮；故障设failed。审核返工按白名单重设入口并作废后缀，随后仍按同一顺序推进。

Orchestrator读取游标，为当前Agent组织任务重点和累积上下文；正常后继直接由程序表确定，不需要额外让模型自由猜测下一位专家。阶段完成后传递原始结构化产物、证据引用及未知项，不能只传一个丢失重要条件的短摘要。

### 6.1 ConsultationGoal

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `goal_id` | ID | 程序分配 |
| `workflow_definition_id` | 固定`qiwen_sequential_consultation_v1` | 所有正式问答使用同一四阶段顺序 |
| `answer_focus` | string[]，最多10，每项≤300 | 用户期望的答复重点，仅调整各Agent任务内容，不改变阶段集合 |
| `allowed_result_kinds` | ResultKind[] | 本轮可交付范围，不能由模型扩展 |
| `required_stage_order` | 固定`[bianzheng,formula,herb,reviewer]` | 四个阶段均必须真实执行后才能标记主链完成 |
| `completion_criteria` | CriterionCode[] | 必需凭据条件，见验收检查清单 |
| `unresolved_issue_ids` | ID[] | 当前活跃问题，最多50 |

不再使用requested_scope选择性减少专家，也不提供动态required_agents字段。仅辨证类请求改变答复重点，方剂／本草仍依次核对已有产物并明确无候选或不适用项，最后审核。allowed_result_kinds只约束可显示内容，不能缩短required_stage_order。

### 6.2 OrchestratorDecision：模型输出与程序登记分开

| 字段 | 类型 | 责任 |
| --- | --- | --- |
| `current_stage` | StageName | 必须等于程序游标，不允许指定其他专家 |
| `action` | `dispatch_current / advance / pause / retry_current / apply_review_repair / finalize` | 模型提出阶段内动作，程序按游标和凭据验证 |
| `purpose` | `initial / evidence_recovery / resolve_conflict / repair`? | dispatch_current／retry_current时必填 |
| `goal_text` | string≤1000? | 当前阶段任务重点，派发时非空 |
| `input_artifact_ids` | ID[]，最多20 | 引用已验收活跃产物 |
| `evidence_ids` | SourceID[]，最多60 | 引用本轮授权可见证据 |
| `issue_ids` | ID[]，最多30 | apply_review_repair必须引用有效返工单中的未解决问题 |
| `question_ids` | ID[]，最多3 | pause必须引用真实待答项 |
| `repair_ticket_id` | ID? | apply_review_repair时必需；不能自行构造回退入口 |
| `reason_code` | `initial_analysis / upstream_ready / evidence_gap / expert_conflict / review_repair / patient_gap / goal_satisfied / limited_evidence` | 可审计原因，不能用长思维过程替代 |

程序将通过校验的决策登记为 `DecisionRecord`，额外字段：`decision_id:ID`、`run_id:ID`、`decision_index:int≥1`、`scope_sha256:Hash`、`created_at:Timestamp`、`decision_sha256:Hash`。非法决策不执行，最多一次格式或协议修正，仍消耗现有预算；再次无效终止运行。

不接受模型传入expert或next_stage来决定执行对象。dispatch_current由程序映射到当前StageName；advance只取固定后继；retry_current限定当前阶段且消耗重试／派发预算；apply_review_repair只执行审核后的白名单返工；finalize仅允许在reviewer完成且已获得release许可后使用。未到本草完成不得综合后直接交付，未到审核通过不得提前finish_limited。

审核阶段的dispatch_current创建ReviewAttempt并传入ReviewPackage，三个专业阶段创建ExpertTask。统一登记`StageInvocation={dispatch_id:ID, run_id:ID, stage:StageName, stage_index:int[1,4], decision_id:ID, scope_sha256:Hash, expert_task_id:ID|null, review_attempt_id:ID|null, repair_round:int≥0, started_at:Timestamp}`。审核时review_attempt_id必填、expert_task_id为空；专业阶段相反。

### 6.3 ExpertTask

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `task_id`、`run_id`、`goal_id`、`decision_id` | ID | 程序分配及关联 |
| `expert` | ExpertName | 注册专家 |
| `stage_index` | int，1／2／3 | 必须对应游标及expert，不接受任意选择 |
| `dispatch_id` | ID | 关联当前StageInvocation |
| `purpose` | 同上 | 任务用途 |
| `goal_text` | string≤1000 | 经校验的任务描述 |
| `scope_sha256` | Hash | 当前病例范围 |
| `handoff_context` | HandoffContext | 原始query、当前合法事实、前序完整产物及证据的受控交接 |
| `input_artifact_refs` | ArtifactRef[]，最多20 | 精确上游版本，不能只记录逻辑阶段名 |
| `evidence_ids` | SourceID[]，最多60 | 初始允许读取证据；专家按白名单查询后可新增实际证据 |
| `issue_ids` | ID[]，最多30 | 待解决问题 |
| `expected_payload_type` | `bianzheng.v1 / formula.v1 / herb.v1` | 与 expert 必须一一对应 |
| `tool_allowlist` | ToolName[] | 代码计算，模型不能设置 |
| `max_model_steps` | int≥1 | 不超过现有专家上限和剩余额度 |
| `status` | TaskStatus | 程序维护 |
| `created_at`、`started_at`、`finished_at` | Timestamp、Timestamp?、Timestamp? | 生命周期时间 |

`ArtifactRef`字段：`artifact_id:ID`、`revision:int≥1`、`payload_sha256:Hash`。任务去重键为`expert + purpose + scope_sha256 + 上游refs + issue_ids + evidence集合版本`。相同任务没有新输入、有效同阶段重试或审核返工授权时不允许重复派发。固定阶段图只需要维护顺序及后缀有效性，不引入自由任务DAG规划器。

`HandoffContext={original_query:string[1,4000], identity_mode:clinical|knowledge|unresolved, scope_sha256:Hash, fact_ids:ID[], inquiry_question_ids:ID[], prior_artifact_refs:ArtifactRef[], evidence_ids:SourceID[]}`，由程序绑定并在模型调用时解析成实际上下文。辨证接收query和事实；方剂接收query、事实及完整辨证产物；本草再接收方剂比较与候选；审核接收三份产物和完整冻结答复。上下游原文按预算投影但不得丢失安全条件。retry_current在原任务内受限重试，不创建同输入的重复任务来绕过去重。

### 6.4 ExpertArtifact：三个专家共享的程序外壳

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `artifact_id`、`run_id`、`task_id` | ID | 程序生成／绑定 |
| `expert` | ExpertName | 产物所属专家 |
| `schema_version` | int，初值1 | 产物契约版本 |
| `revision` | int≥1 | 同一逻辑任务的产物修订序号 |
| `supersedes_artifact_id` | ID? | 被替代版本 |
| `scope_sha256` | Hash | 不能与任务范围不同 |
| `input_artifact_refs` | ArtifactRef[] | 精确依赖 |
| `artifact_status` | ArtifactStatus | 专家模型给出的业务结果，经校验后登记 |
| `information_gap` | `patient / optional / evidence / none` | 复用现有缺口语义 |
| `question_ids` | ID[]，最多3 | 由 QuestionProposal 经程序登记后绑定 |
| `uncertainties` | string[]，最多20，每项≤500 | 未解决局限，不作安全许可 |
| `evidence_ids` | SourceID[]，最多60 | 本专家实际可见并引用的来源 |
| `payload` | BianzhengPayload、FormulaPayload 或 HerbPayload | 以 expert 区分的严格联合类型 |
| `payload_sha256` | Hash | 程序计算 |
| `acceptance_receipt_id` | ID | 绑定结构与引用验收凭据 |
| `lifecycle` | ArtifactLifecycle | 程序维护 |
| `created_at` | Timestamp | 登记时间 |

模型仅返回业务状态、缺口、问题建议、局限、证据引用和专业 payload；其余外壳字段不能由模型写入。`need_user_input` 必须包含可核对的缺口和问题；`insufficient_evidence` 不得伪装成患者问题。

知识型任务仍逐一实际调用三个专家：辨证阶段解释所问概念和依据，个人syndrome／治法可留空；方剂阶段核对是否涉及方剂及实际来源，不相关则返回plan=null及理由；本草阶段实际核对上一阶段及药物知识范围，不相关项明确not_applicable。完整阶段记录必须存在，不能由Orchestrator或程序代填空产物。审核最后判断这些处理是否符合原query。

## 7. 三个专家的专业字段

### 7.1 BianzhengPayload

| 字段 | 类型 | 当前衔接及含义 |
| --- | --- | --- |
| `syndrome` | string≤200 | 沿用现有初步证候 |
| `conclusion` | string≤3000 | 沿用辨证结论 |
| `summary` | string≤1000 | 展示摘要，不能替代完整结论 |
| `supporting_fact_ids` | ID[]，最多40 | 当前对象病程的有效肯定事实 |
| `opposing_fact_ids` | ID[]，最多40 | 反证或不确定事实，必须保留原 assertion |
| `clinical_basis` | ClinicalBasisItem[]，最多6 | 将现有纯文本依据扩为结构化依据 |
| `differentials` | DifferentialItem[]，最多3 | 主要鉴别 |
| `treatment_principle` | string≤300 | 沿用治法；不得含提前选方或剂量 |
| `confidence` | number[0,1]? | 沿用可空模型自评，不参与通过阈值 |

`ClinicalBasisItem`：`basis_id:ID`（程序登记）、`statement:string≤1000`、`supporting_fact_ids:ID[]≤10`、`evidence_ids:SourceID[]≤10`。

`DifferentialItem`：`name:string≤200`、`supporting_fact_ids:ID[]≤10`、`opposing_fact_ids:ID[]≤10`、`unknown_items:string[]≤5`、`explanation:string≤1000`。鉴别中未知项不能自动改写为反证。

### 7.2 FormulaPayload 与候选封装

| 字段 | 类型 | 当前衔接及含义 |
| --- | --- | --- |
| `assessment_ref` | ArtifactRef | 已验收辨证版本 |
| `comparison` | string≤3000 | 沿用选方比较理由并允许适度扩长 |
| `compared_formulas` | FormulaComparisonItem[]，最多3 | 实际检索条目的比较 |
| `selected_formula_evidence_id` | SourceID? | 选择实际来源；不适合时可空 |
| `selection_reason` | string≤1500 | 与事实、治法和适用条件的对应 |
| `unmet_conditions` | string[]，最多10 | 尚未满足的条件 |
| `candidate` | CandidateEnvelope? | 有可核对候选才存在 |

`FormulaComparisonItem`：`formula_evidence_id:SourceID`、`name:string≤100`、`supporting_fact_ids:ID[]≤10`、`opposing_fact_ids:ID[]≤10`、`fit_explanation:string≤1000`、`unmet_conditions:string[]≤10`。所有名字和组成必须能回查真实条目，不自动选检索首项。

`CandidateEnvelope` 的程序外壳字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `candidate_id` | ID | 复用现有候选表；每次修订分配新 ID |
| `revision` | int≥1 | 当前运行内候选版本 |
| `supersedes_candidate_id` | ID? | 前一版本 |
| `scope_sha256` | Hash | 候选归属 |
| `assessment_ref` | ArtifactRef | 上游辨证版本 |
| `formula_evidence_ids` | SourceID[]，至少1、最多10 | 方剂组成来源，新增侧栏字段，不塞入剂量 source_ids |
| `plan` | CandidatePlan | 保留现有处方结构 |
| `plan_sha256` | Hash | 复用 `prescription.fingerprint(plan)`，不悄悄改变旧算法 |
| `status` | `draft / under_review / rejected / approved / final / superseded` | 按现有候选状态适配；新 superseded 先验证兼容 |

`CandidatePlan` 保留现有字段及限制：`name:string[1,100]`；`herbs:Herb[]≤40`。`Herb` 字段为 `herb_id:string[1,100]`、`name:string[1,100]`、`dosage:Dosage`、`preparation:string≤500`、`source_ids:SourceID[]≤20`、`verification_status:unverified|verified|rejected`。

`Dosage` 保留 `min:number?`、`max:number?`、`unit:g|mg|ml|unconverted`；上下限同时为空或同时为正，max≥min，拒绝 NaN／Infinity。当前 `Herb.source_ids` 在 `review_plan()` 中用于剂量证据核对，必须保留该语义；通用方剂／古籍证据放在新增外壳中。只有程序核验器可写入 `verified`。

### 7.3 HerbPayload

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `formula_ref` | ArtifactRef | 已验收方剂版本 |
| `candidate_id` | ID? | 无候选的文献核对可空 |
| `candidate_sha256` | Hash? | 必须对应实际候选 |
| `recommendation` | `no_objection / revise_candidate / need_patient_input / insufficient_evidence` | 代替旧 HerbReviewArtifact 中易与最终审批混淆的 approved |
| `clinical_review` | string≤3000 | 沿用药物作用及具体风险解释 |
| `herb_checks` | HerbCheckItem[]，最多40 | 每味药的独立检查 |
| `compatibility` | CheckResult | 配伍规则检查 |
| `patient_risk` | CheckResult | 过敏及已收录特殊风险 |
| `problems` | string[]，最多30 | 实际发现的问题 |
| `required_actions` | string[]，最多30 | 建议处理动作 |

`HerbCheckItem`：`herb_id:SourceID`、`name:string≤100`、`identity_status:CheckStatus`、`preparation_status:CheckStatus`、`dosage_status:verified|unverified|rejected|not_requested`、`evidence_ids:SourceID[]≤20`、`effect_explanation:string≤1000`、`risk_notes:string[]≤10`。

`CheckStatus=passed|failed|unknown|not_applicable`；`CheckResult` 字段为 `status:CheckStatus`、`finding_codes:FindingCode[]≤20`、`evidence_ids:SourceID[]≤30`、`observation_ids:ID[]≤30`。工具返回已知风险时，模型不能以 no_objection 覆盖程序发现。

## 8. 追问字段与病例补充协议

| QuestionProposal 字段 | 类型 | 含义 |
| --- | --- | --- |
| `question_text` | string≤500 | 面向用户的清晰问题 |
| `category` | `identity / episode / symptom / safety / optional` | 问题类别 |
| `necessity` | `mandatory / optional` | 模型建议，Workflow 按政策重算 |
| `related_fact_ids` | ID[]，最多10 | 需要确认的事实或矛盾项 |
| `reason` | string≤500 | 回答将如何改变鉴别、候选或安全判断 |
| `proposed_by` | `bianzheng / formula / herb / reviewer / workflow` | 程序绑定来源 |

登记后的 `PendingQuestion` 额外具有：`question_id:ID`、`run_id:ID`、`thread_id:ID`、`subject:string≤80`、`episode_id:ID?`、`scope_sha256:Hash`、`dedup_key:Hash`、`status:pending|answered|negative|unknown|partial|superseded`、`source_artifact_id:ID?`、`source_review_attempt_id:ID?`、`asked_message_id:ID?`、`answer_message_ids:ID[]`、`created_at:Timestamp`。

复用 `pending_inquiry / inquiry_answers / inquiry_observations` 的持久化内容，通过适配器输出上述契约，不另建彼此冲突的患者问题真相源。同病程常规追问默认最多两轮、每轮最多三项；关键对象、安全和事实冲突继续按现有独立门禁处理。

用户回复后创建新运行并重新构建 ScopeSnapshot。上一轮问题来源可以保留，但专家草稿、候选、验收许可不得直接升级为新一轮已审产物。

## 9. 最终草稿与冻结的验收输入包

### 9.1 AnswerDraft：先形成完整交付，再验收

| 字段 | 类型 | 写入与约束 |
| --- | --- | --- |
| `draft_id` | ID | 程序生成 |
| `answer_candidate_id` | ID | 本次整份答复的生成记录，映射既有 run.candidate_id；区别临床候选 ID |
| `revision` | int≥1 | 任何正文、组成、剂量、引用或安全说明变化均增加版本 |
| `supersedes_draft_id` | ID? | 旧草稿 |
| `run_id` | ID | 绑定运行 |
| `scope_sha256` | Hash | 绑定病例范围 |
| `result_kind` | ResultKind | 程序核定 |
| `content_origin` | `model / deterministic_template` | 任一临床文字由模型生成即为 model |
| `template_id` | string≤100? | 确定性模板必须存在；model 为 null |
| `template_version` | string≤80? | 同上 |
| `sections` | AnswerSection[]，最多12 | 唯一正文来源，顺序也是展示顺序 |
| `claims` | ClaimRecord[]，最多80 | 需要核对的陈述定位及依据 |
| `artifact_refs` | ArtifactRef[]，最多20 | 实际采用的专家产物 |
| `candidate_id` | ID? | 当前候选，没有则为空 |
| `candidate_sha256` | Hash? | 与 candidate_id 同时有值或同时为空 |
| `question_ids` | ID[]，最多3 | clarification 时必需 |
| `evidence_ids` | SourceID[]，最多100 | 最终正文和卡片真正引用的来源 |
| `presentation_payload` | FrozenPresentation | 所有将展示的临床卡片、参考组成、说明及警告 |
| `body_markdown` | string≤24000 | 程序由 sections 确定性渲染，不单独让模型生成第二份正文 |
| `content_sha256` | Hash | 对第13节定义的发布内容计算 |
| `created_at` | Timestamp | 程序冻结时间 |

`AnswerSection`：`section_id:string≤80`、`kind:assessment|formula|herb|non_drug|guidance|limitations|citations|question|notice|knowledge|requirements`、`title:string≤100`、`content:string≤6000`、`artifact_refs:ArtifactRef[]≤10`。section_id 在草稿内唯一。

`ClaimRecord`：`claim_id:ID`（程序登记）、`section_id:string≤80`、`start_char:int≥0`、`end_char:int>start_char`、`kind:patient_fact|clinical_inference|source_statement|formula_composition|dose_statement|safety_statement`、`fact_ids:ID[]≤20`、`evidence_ids:SourceID[]≤20`、`artifact_refs:ArtifactRef[]≤10`。偏移按 Unicode code point 计算，必须命中 section.content 原文；前端不可直接当作 UTF-16 偏移。

Claims 帮助定位，不能只审模型主动标记的句子。验收 Agent 同时阅读所有 sections 和卡片；程序扫描实际药名、数值剂量及引用，发现遗漏陈述时生成 `claim_coverage_missing`。对自由文本的语义覆盖仍由验收模型检查，不能宣称仅靠偏移匹配已验证医学推断。

`FrozenPresentation` 固定包含：`sections:AnswerSection[]`（与正文对应且哈希覆盖）、`diagnosis_details:string?`、`prescription_reference:PrescriptionReference?`（沿用当前严格来源生成器）、`safety_warnings:string[]≤30`、`compatibility:CompatibilityView`、`notes:ConsultationNote[]≤3`。`ConsultationNote={expert:ExpertName, content:string≤3000}`。

`CompatibilityView={status:passed|failed|unknown|not_checked, personal_plan_approved:bool, dosage_status:verified|unverified|rejected|not_requested}`，全部由程序从既有检查推导。处方参考 `approved` 始终沿用当前 false，不因为验收通过变成个人处方批准。前端现有 PrescriptionReference 的每个组成、剂量、文献范围、出处和警告字段均纳入哈希，不在验收后重新取数据库内容覆盖卡片。

### 9.2 ReviewPackage：验收 Agent 的只读快照

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `package_id` | ID | 程序分配，每个新草稿对应新包 |
| `schema_version` | int，初值1 | 包契约 |
| `run_id` | ID | 当前运行 |
| `original_query` | string，1～4000字符 | 与RunEnvelope一致，审核据此核对整条主链是否回答原问题 |
| `architecture_version`、`policy_version` | string | 与运行一致 |
| `hash_schema_version`、`plan_fingerprint_version` | int、`legacy_v1` | 与 RunEnvelope 一致，不能混用hash算法 |
| `goal` | ConsultationGoal | 用户目标及完成条件 |
| `workflow_cursor` | WorkflowCursor | 三专业阶段完成、准备进入第四阶段审核时的冻结快照；审核自己的结果写入后续ReviewAttempt，不回改本包 |
| `scope` | ScopeSnapshot | 完整范围快照 |
| `facts` | FactRecord[]，最多256 | 本次允许读取的患者事实；知识为空 |
| `pending_questions` | PendingQuestion[]，最多30 | 真实未答、已答或未知记录的必要投影 |
| `artifacts` | ExpertArtifact[]，最多20 | 仅活跃且通过程序验收的产物 |
| `evidence` | EvidenceRecord[]，最多128 | 与草稿、产物、风险有关的实际证据 |
| `candidate` | CandidateEnvelope? | 被审的精确候选 |
| `draft` | AnswerDraft | 将提交的完整冻结内容 |
| `precheck_results` | GateCheck[]，最多40 | 确定性预核验结果，含风险反证 |
| `open_findings` | ReviewFinding[]，最多50 | 历次尚未关闭问题；不能只发送新版本的好消息 |
| `required_criteria` | CriterionCode[] | 本轮必查项目 |
| `package_sha256` | Hash | 对整个有效输入包的规范化内容计算 |
| `created_at` | Timestamp | 冻结时间 |

独立性通过独立提示词、独立消息上下文和只读权限实现；不提供 Orchestrator 的私有模型消息或思维链。可配置不同模型，但单独配置模型不是独立性的唯一条件。包过大时按统一上下文预算投影；关键安全事实、否定事实、未关闭发现和必要来源不得静默丢弃，无法容纳则停止本轮。

## 10. 验收 Agent 的运行协议与工具

验收 Agent 使用注册角色 `reviewer`，升级其提示词和 Schema。复用现有角色配置机制 `QIWEN_MODEL_REVIEWER` 及对应 timeout／retries，不另建含义重复的 reviewer2 角色。新增 `orchestrator` 角色用于调度；综合继续用已有 `synthesis`。

验收流程为：读取冻结包 → 根据检查项发现疑点 → 按需读取证据／重跑确定性检查 → 输出严格模型报告 → 程序归并确定性发现 → 生成最终 AcceptanceDecision。第一版最多6次模型决策、12次验收工具调用，均受原整轮预算约束；最终报告及格式修正占用该6次额度。

| 工具 | 参数 | 返回 | 权限与用途 |
| --- | --- | --- | --- |
| `read_review_evidence` | `evidence_ids:SourceID[]≤10` | `EvidenceRecord[]` | 只读该 package 已授权来源的固定版本；不能用任意 URL 或路径 |
| `read_review_artifact` | `artifact_refs:ArtifactRef[]≤5` | `ExpertArtifact[]` | 只读该包的精确产物版本 |
| `verify_review_candidate` | `candidate_id:ID, candidate_sha256:Hash` | `GateCheck[]` | 程序重新运行来源、组成、配伍、过敏及剂量核验；不更改候选 |
| `verify_review_citations` | `claim_ids:ID[]≤20` | `GateCheck[]` | 检查 claim 位置、来源存在性、引用可见性和原文匹配；不把字符串匹配当作语义蕴含 |

工具上下文中的 package_id、run_id、user_id 由程序注入，模型不能提供。工具发现来源已变化时返回版本失效，不悄悄改为读取新版本继续批准旧包。新检索、改选方剂和患者追问由返工流程完成，验收 Agent 本身不生成新候选、不写患者资料。

### 10.1 必查 CriterionCode

| 检查项 | 所有模型答复 | clinical_analysis | formula_reference | 主要核验方式 |
| --- | --- | --- | --- | --- |
| `scope_integrity` | 必查 | 必查 | 必查 | 程序核对对象、版本及权限 |
| `fact_fidelity` | 涉及病例时必查 | 必查 | 必查 | 程序引用校验 + 模型语义复核 |
| `evidence_integrity` | 有来源陈述时必查 | 同左 | 必查 | 来源、片段、版本及可见性 |
| `clinical_consistency` | 有临床推断时必查 | 必查 | 必查 | 模型核对事实、辨证、治法、结论 |
| `formula_provenance` | 出现具体方剂组成时必查 | 不应出现；出现则升级类型 | 必查 | 实际条目、组成及方剂来源 |
| `herb_safety` | 出现具体方剂组成时必查 | 同上 | 必查 | 本草产物 + 程序风险检查 |
| `dosage_integrity` | 任何剂量陈述均必查 | 不允许生成个人剂量 | 必查 | 既有剂量证据及参考栏隔离 |
| `cross_artifact_consistency` | 有多产物时必查 | 适用 | 必查 | 上下游版本、候选指纹及语义 |
| `answer_fidelity` | 必查 | 必查 | 必查 | 正文与所有卡片是否忠于已审产物 |
| `goal_completion` | 必查 | 必查 | 必查 | 是否回答用户目标并明确真实局限 |

不适用项记录 `not_applicable` 并附程序原因码，不让模型随意跳过。确定性模板至少检查 scope_integrity、answer_fidelity、模板参数和对应风险／问题来源；不伪造未执行模型审查的通过记录。

### 10.2 模型输出 ReviewModelOutput

| 字段 | 类型 | 校验规则 |
| --- | --- | --- |
| `verdict` | `pass / revise / needs_input / reject` | 语义建议，不直接写入许可 |
| `summary` | string≤1500 | 可核对的简明验收理由，非思维链 |
| `criteria` | CriterionAssessment[] | 覆盖程序指定的全部必查项，恰好一次 |
| `findings` | FindingProposal[]，最多30 | 具体问题与证据位置 |
| `resolved_finding_ids` | ID[]，最多50 | 对旧问题提出关闭建议，不能直接删除旧发现 |
| `resolution_evidence` | FindingResolution[]，最多50 | 每个建议关闭项必须有对应理由和证据／新产物引用 |
| `question_proposals` | QuestionProposal[]，最多3 | 仅患者真实必要信息缺失时使用 |

`CriterionAssessment={criterion:CriterionCode, status:passed|failed|unknown|not_applicable, finding_indexes:int[]≤30, explanation:string≤500}`。finding_indexes 指向本次 findings，必须在数组范围内；not_applicable 必须匹配程序指定的适用性。

`FindingResolution={finding_id:ID, replacement_artifact_refs:ArtifactRef[]≤10, evidence_ids:SourceID[]≤10, explanation:string≤1000}`。程序核对受影响版本和反证后才能更新问题状态。`pass` 与未关闭的阻断项、failed／unknown 必查项矛盾时，输出视为不合规，不能择优采纳 pass。

### 10.3 ReviewFinding：统一的问题记录

| 字段 | 类型 | 写入与约束 |
| --- | --- | --- |
| `finding_id` | ID | 程序生成，跨返工保留关联 |
| `run_id` | ID | 当前运行 |
| `first_seen_attempt_id` | ID? | 首次发现的审查尝试；预核验发现可空 |
| `last_seen_attempt_id` | ID? | 最近复核尝试；预核验发现可空 |
| `origin` | `deterministic / reviewer` | 不把程序证据降级为模型意见 |
| `criterion` | CriterionCode | 对应检查维度 |
| `code` | FindingCode | 白名单问题类型 |
| `severity` | `critical / error / warning / info` | 程序可提高模型建议等级；不能低于 code 的政策下限 |
| `blocks_release` | bool | 程序由问题类型、目标结果及版本计算 |
| `target_kind` | `scope / fact / evidence / artifact / candidate / draft / inquiry` | 定位对象 |
| `target_id` | ID 或 SourceID | 必须存在于当前包 |
| `target_revision` | int? | 有版本的对象必须绑定 |
| `field_path` | string≤300 | RFC 6901 JSON Pointer，定位被审对象内部字段 |
| `description` | string≤1500 | 实际发现，保留可核对理由 |
| `fact_ids` | ID[]，最多20 | 支持该发现的患者事实 |
| `evidence_ids` | SourceID[]，最多20 | 支持或反驳的来源 |
| `responsible_stage` | `workflow / bianzheng / formula / herb / synthesis` | 最小责任节点，程序最终核定；知识内容归实际产生该内容的阶段 |
| `repairability` | `repairable / patient_input / nonrepairable` | 区分修订、补充和整轮停止 |
| `required_change` | string≤1000 | 必须解决的要求，不能以代写方剂替代问题描述 |
| `status` | `open / resolved / superseded` | superseded 仅表示目标已作废；未重新核对替代结果前不得视为解决 |
| `resolved_by_attempt_id` | ID? | 真正解决时写入 |
| `resolution` | FindingResolution? | 对应证据和替代版本 |

模型只提出 `criterion / code / severity建议 / target_* / field_path / description / fact_ids / evidence_ids / responsible_stage建议 / repairability建议 / required_change`；ID、阻断属性、生命周期和最终责任路由由程序登记。

主要 FindingCode 与最低处置：

| code | 最低等级 | 默认动作 |
| --- | --- | --- |
| `scope_mismatch`、`unauthorized_source` | critical | abort；不能对越权内容返工后继续沿用旧包 |
| `stale_scope`、`stale_evidence` | error | abort 当前旧运行；由用户新轮次或明确重新运行获取新快照 |
| `fabricated_fact`、`negation_misread` | error | 事实抽取错归 workflow；专家推断错归对应专家；事实语义变化需新快照 |
| `citation_not_found`、`citation_not_supporting` | error | 返工来源使用者；拒绝虚构来源 |
| `claim_coverage_missing` | error | synthesis补齐可核对表达与映射后重审 |
| `assessment_conflict` | error | bianzheng 返工并作废下游 |
| `composition_mismatch`、`unsupported_selection` | error | formula 返工，重做本草与验收 |
| `known_allergy`、`compatibility_conflict`、`known_special_risk` | error | 阻止旧候选；允许按预算改选，否则受限结果 |
| `dose_source_missing`、`dose_source_mismatch`、`unsafe_dose_statement` | error | 修订／去掉对应剂量，形成新草稿重新验收 |
| `artifact_version_mismatch`、`candidate_hash_mismatch` | error | 程序拒绝旧依赖，重建有效链 |
| `safety_warning_omitted`、`summary_distortion` | error | synthesis返工，若问题来自专业产物则回退对应专业阶段 |
| `required_patient_input` | error | Workflow 核实并统一追问 |
| `goal_not_answered` | error | 对应节点补齐目标或明确允许的受限交付 |
| `optional_information_unknown`、`reference_dose_unavailable` | warning | 如实表达局限，可按更窄发布范围放行；不能宣称剂量已核验 |

其他错误类型须通过代码和测试新增枚举。模型不能返回任意字符串让策略默认通过。

### 10.4 ReviewAttempt：程序登记的完整尝试

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `review_attempt_id`、`package_id`、`run_id` | ID | 程序分配／绑定 |
| `dispatch_id` | ID? | agent模式绑定第四阶段StageInvocation；辅助模板验收为空 |
| `stage_index` | int，4或null | agent审核固定为4；辅助模板为空，不冒充主链审核已执行 |
| `attempt_index` | int≥1 | 同轮递增，不因 draft 更换重置 |
| `package_sha256`、`draft_sha256`、`scope_sha256` | Hash | 精确输入绑定 |
| `candidate_sha256` | Hash? | 无候选时为空 |
| `review_mode` | `agent / deterministic_template` | 明确是否执行模型验收 |
| `reviewer_role` | `reviewer` 或 null | 模板为空 |
| `execution_status` | ReviewExecutionStatus | 故障与语义结论分离 |
| `model_output` | ReviewModelOutput? | agent 且 completed 时必需；其他情况为空 |
| `finding_ids` | ID[]，最多50 | 程序和模型合并的问题集合 |
| `tool_observation_ids` | ID[]，最多12 | 实际验收工具观察 |
| `failure_code` | `provider_unavailable / invalid_review_output / review_timeout / budget_exceeded / cancelled`? | 仅失败或取消终态填；running／completed为空，不保存原始错误正文 |
| `started_at`、`finished_at` | Timestamp、Timestamp? | 时间 |

模型故障、格式错误或预算耗尽绝不转换为 pass。旧 `ReviewResult.approved` 不能通过强制转 bool 迁移到新 verdict，历史记录只读保留。

### 10.5 必须编码的跨字段校验

- ReviewAttempt 在调用模型前以 running 写入；运行中无 verdict，完成后才有最终报告。verification.completed 仅用于终态，不能携带 running。
- agent + completed 必须有 model_output；deterministic_template + completed 的 model_output 必须为空，依据是包内确定性检查及模板版本。
- verdict=pass 必须覆盖全部必查项，且不存在failed／unknown的必查项或未关闭阻断发现；允许存在不阻断当前发布范围的warning。
- verdict=revise 必须至少有一个可修正发现；needs_input 必须有患者事实缺口及问题建议；reject 必须有可核对的阻断理由，不能只返回空结论。
- need_user_input 与 information_gap=patient、有效问题建议一致；completed不能同时要求关键患者追问；optional缺项按现有初步分析政策处理。
- reviewer 提出的追问仍计入同病程常规预算。预算耗尽时按允许的分析范围收束；不得仅靠把常规问题改标safety绕过上限，关键安全属性由Workflow政策核定。
- 同一候选的 candidate_id／hash／scope 必须在方剂、本草、草稿、包、验收尝试和许可中保持一致；无临床候选时对应字段全部为空，不以整份答复候选ID填充。
- action=release 只允许 release_permit_id 非空；repair只允许repair_ticket_id非空；ask_user必须有真实question_ids；restrict必须有fallback_template_id；abort不携带任何发布能力。

## 11. 确定性验收策略、返工单和发布许可

### 11.1 GateCheck：程序检查凭据

`GateCheck` 字段为 `check_id:ID`、`code:CriterionCode`、`status:CheckStatus`、`reason_codes:FindingCode[]`、`scope_sha256:Hash`、`artifact_refs:ArtifactRef[]`、`candidate_sha256:Hash?`、`draft_sha256:Hash?`、`evidence_manifest_sha256:Hash`、`finding_ids:ID[]`、`checked_at:Timestamp`。

预核验发现越权、范围失效或输入结构损坏时直接停止，不伪造末端审核完成。专业错误和风险发现随包交给最后的审核Agent，程序保留不可覆盖的阻断事实，由审核结论与程序门禁共同形成返工单；不能以已有规则结果代替审核Agent执行。程序核验器若需清空无来源剂量，必须在冻结前形成新候选／草稿；冻结后只检查，不原地修改被审对象。

### 11.2 AcceptanceDecision

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `acceptance_id`、`run_id` | ID | 程序生成 |
| `review_attempt_id` | ID? | 仅范围／权限／结构损坏直接终止可空；专业问题交给审核后裁定 |
| `package_id`、`package_sha256` | ID、Hash | 被裁定输入 |
| `action` | `release / repair / ask_user / restrict / abort` | 唯一控制动作 |
| `reason_codes` | FindingCode[] | 受控原因；正常通过为空数组 |
| `gate_check_ids` | ID[] | 参与裁定的确定性检查 |
| `blocking_finding_ids` | ID[] | 仍阻断当前交付的发现 |
| `repair_ticket_id` | ID? | repair 时必须存在，其他为空 |
| `question_ids` | ID[] | ask_user 时1～3项 |
| `release_permit_id` | ID? | release 时必须存在，其他为空 |
| `fallback_template_id` | string≤100? | restrict 时必须指向允许的固定模板 |
| `policy_version` | string≤80 | 裁定规则版本 |
| `created_at` | Timestamp | 裁定时间 |

裁定顺序固定：取消／预算／范围失效先 abort → 已知程序阻断不能被模型覆盖 → 必要患者信息走 ask_user → 可修正问题且预算足够走 repair → 不可发布候选但可安全说明走 restrict → 所有适用检查通过才 release。验收模型 reject 默认不放行被审草稿；是否生成固定受限提示由程序按问题类型决定。

restrict／ask_user 都不直接发布原草稿：先产生新的固定模板草稿和新验收包，再走模板检查获取 release 许可。每轮最多一次终末模板收束，模板检查再失败则 abort，防止“拒绝→受限→再次拒绝”的无限循环。

### 11.3 RepairTicket

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `repair_ticket_id`、`run_id`、`acceptance_id` | ID | 程序关联 |
| `repair_round` | int≥1 | 全局返工轮次 |
| `source_review_attempt_id` | ID? | 预核验发现可空 |
| `issue_ids` | ID[]，至少1 | 必须关联当前 open 发现 |
| `target_stage` | `bianzheng / formula / herb / synthesis` | 审核后的白名单责任节点 |
| `resume_stage` | StageName | 对应回退入口；synthesis只整理原有有效产物，随后仍回到reviewer |
| `required_changes` | string[]，最多30 | 原始验收要求，不被 Orchestrator 静默改写 |
| `invalidated_artifact_ids` | ID[] | 程序计算完整下游闭包 |
| `invalidated_candidate_ids` | ID[] | 不能继续被前端展示或批准的旧候选 |
| `prior_draft_id` | ID | 旧草稿 |
| `scope_sha256` | Hash | 不允许以返工改变病例范围 |
| `status` | `open / executing / awaiting_recheck / closed / exhausted` | 程序维护 |
| `created_at`、`closed_at` | Timestamp、Timestamp? | 闭环时间 |

Orchestrator接收审核返工单后按resume_stage回退，不能自由拆成任意专家调用序列，也不能修改issue最低要求。白名单为：审核→辨证→方剂→本草→审核；审核→方剂→本草→审核；审核→本草→审核；仅综合文字问题则整理后重审。受影响后缀必须按顺序实际重做。若需改变确认事实或scope，则终止旧运行，不能在旧scope下局部修补。

### 11.4 ReleasePermit：最终发布许可

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `permit_id`、`run_id`、`acceptance_id` | ID | 程序生成；不是客户端授权令牌 |
| `answer_candidate_id` | ID | 即将提交的整份答复候选记录 |
| `review_attempt_id` | ID | agent 或模板验收均必须有最终记录 |
| `package_sha256`、`scope_sha256`、`draft_sha256` | Hash | 精确绑定 |
| `candidate_id` | ID? | 被允许引用的候选 |
| `candidate_sha256` | Hash? | 与 candidate_id 同空同有 |
| `artifact_manifest_sha256` | Hash | 活跃依赖版本集合 |
| `evidence_manifest_sha256` | Hash | 所用来源、版本、内容及可见性集合 |
| `result_kind` | ResultKind | 许可的业务结果 |
| `release_status` | `complete / limited / awaiting_input / blocked_notice` | 仅描述本次交付状态 |
| `capabilities` | ReleaseCapabilities | 各展示能力的程序许可 |
| `policy_version` | string≤80 | 与运行及验收一致 |
| `status` | `issued / consumed / invalidated` | 只允许一次事务消费 |
| `issued_at`、`consumed_at` | Timestamp、Timestamp? | 审计时间 |

`ReleaseCapabilities={show_assessment:bool, show_formula_reference:bool, show_verified_dosage:bool, show_personal_plan:bool}`。它们受现有处方参考及个人计划门禁共同约束：验收 pass 不自动开启任何能力；剂量只能显示逐项核验通过的内容；未核验条目保持空；文献范围始终留在独立参考栏。`show_personal_plan` 只有现有个人候选、适用性、剂量和程序审批条件全部满足时才可能为 true，不能由模型设定。

许可按数据库归属和运行状态验证，哈希本身不提供访问权。任何重新生成、局部编辑、卡片更新或版本变化都使旧许可失效，必须重新冻结和验收。

## 12. 依赖失效、阶段凭据与典型执行时序

### 12.1 依赖规则

程序维护固定前后缀依赖：`scope → bianzheng → formula产物（临床候选可空）→ herb → draft → review_attempt → release_permit`。知识任务同样走这四阶段，只有个人事实及候选的适用性不同；不存在knowledge直接生成草稿再审查的捷径。

- 修改辨证：作废方剂、临床候选、本草、草稿、验收和许可。
- 修改临床候选组成、炮制、来源或剂量：作废本草、草稿、验收和许可，保留仍有效的辨证。
- 仅修改本草解释：保留未变的方剂和临床候选，作废草稿、验收和许可。
- 仅修改综合文字／卡片：保留有效专家产物，草稿升版，重新整体验收。
- 对象、患者事实、适用画像或关键证据版本变化：旧运行不能提交；旧许可即使 hash 字符串未被客户端修改也无效。
- 验收工具发现新反证或来源版本变化：登记发现，回到明确控制动作；不得在旧 package 上偷偷替换正文或证据。

`StageReceipt` 新增程序 `receipt_id:ID`、`run_id:ID`、`task_id:ID?`、`artifact_id:ID?`、`artifact_revision:int?`、`input_artifact_refs:ArtifactRef[]`、`policy_version:string`、`created_at:Timestamp`；保留当前 `version / stage / status / blocking / reasons / scope_sha256 / artifact_sha256 / candidate_sha256 / evidence_count / fact_reference_count`。旧 status 保持兼容映射，新运行按精确产物版本取凭据。

现有`verify_commit()`通过“每阶段最后一张凭据”取值，新图改为“固定四阶段当前有效版本及其依赖凭据”。knowledge／clinical_analysis／formula_reference均要求真实三专业产物和最终审核，不能按result_kind减少阶段。旧被拒产物保留审计，不能永久阻止已完整修复的新链，也不能仅靠覆盖同名阶段绕过旧未解决问题。

### 12.2 正常完整会诊

1. Workflow 建立 RunEnvelope 和 ScopeSnapshot，确认允许 `formula_reference`。
2. Orchestrator 创建辨证任务；程序验收并登记 A1。
3. 方剂基于 A1 创建 F1，临床候选 P1 绑定真实组成来源。
4. 本草核对 P1，形成 H1；程序规则核验与引用检查通过。
5. 综合形成 D1，所有卡片和正文一次冻结；创建包 PK1。
6. 验收 Agent 核查 PK1，返回 pass；程序确认必查项通过且无活跃阻断发现。
7. 创建许可 L1，事务内重核 scope、来源、产物、候选和正文，消费 L1，提交 answer.final。

### 12.3 方剂来源问题导致返工

1. PK1 发现 `composition_mismatch`；裁定 repair，返工单 T1 指向 formula。
2. 作废 F1、P1、H1、D1 及相关验收许可；A1 仍有效。
3. Orchestrator 带 T1.issue_ids 派发方剂复核，产生 F2、P2。
4. 本草重新核对 P2，产生 H2；综合生成 D2、PK2。
5. 新验收尝试必须逐项回应 T1；仅 PK2 的全部有效链通过后才可发布。

### 12.4 只改最终总结

若辨证、方剂和本草均有效，但综合漏掉风险警告：生成 synthesis 返工单；保留 A1／F1／P1／H1，形成 D2 和新包，再次验收。不能为了修正文案重跑全部专家，也不能直接在已审 D1 尾部补一句话后提交。

### 12.5 追问、拒绝与故障

- 必要患者信息缺失：登记待答项 → 生成固定追问草稿 → 模板验收 → 本轮 completed，release_status=awaiting_input；下一条用户消息新建运行。
- 候选无法通过且无修订预算：隐藏被阻断组成和剂量 → 生成固定受限提示 → 模板验收后交付 blocked_notice；不声称原临床分析已通过。
- 验收服务不可用：当前模型草稿不发布，run.failed；只有此前已经确定的紧急风险提示可独立使用既定模板路径，不能以普通故障伪造风险事实。
- 用户取消：终止后续专家、验收、返工和许可消费，按现有取消栅栏丢弃迟到结果。

## 13. 哈希规则与最终事务

### 13.1 五类指纹覆盖范围

| 指纹 | 内容 |
| --- | --- |
| `scope_sha256` | 运行／会话、对象、病程、事实、问答、适用画像及本轮附件内容版本 |
| `plan_sha256` | 继续使用现有 fingerprint 的方名、每味药ID／名称／剂量／炮制／剂量来源；不含派生 verification_status |
| `artifact_manifest_sha256` | 所需活跃 artifact_id、revision、payload_sha256、输入依赖及阶段凭据引用，按稳定顺序排序 |
| `evidence_manifest_sha256` | 所用 evidence_id、kind、source_id／version／hash、excerpt_hash、provenance_refs、visibility及附件归属 |
| `draft_sha256` | result_kind、sections、claims、body_markdown、完整 FrozenPresentation、引用、问题 ID、候选绑定、专家产物引用 |

新结构使用统一规范化 JSON：UTF-8、键排序、固定紧凑分隔符、禁 NaN／Infinity；集合语义数组先稳定排序去重，正文和展示顺序不排序。数值沿用统一序列化规则并通过跨语言夹具验证，不由前端重算安全许可。新结构使用hash_schema_version=1；既有plan fingerprint算法维持不变，单独以plan_fingerprint_version=legacy_v1标识，避免旧hash无声失效。

`package_sha256`还覆盖原始query、固定stage_order、当前四阶段完成引用、goal、ScopeSnapshot、实际输入事实、证据、产物、候选、草稿、预检查和未解决问题；排除package_sha256自身、生成时间等纯审计元数据。旧发现按发现时版本冻结，后续解决状态写入新尝试，不修改历史package。所有哈希均由服务端重算。

### 13.2 提交顺序

模型和工具调用全部在数据库写事务外结束。`_save_answer()` 重构为以下顺序：

1. 事务外确认当前草稿有 action=release 和对应 issued 许可，先做一次便宜的范围／预算检查。
2. 开启现有 `BEGIN IMMEDIATE`，重新读取 run、会话状态、适用画像、病程、候选、来源和许可。
3. 确认 run 仍为 running、未取消、未超时，架构和政策版本相同；cancelling 不允许提交。
4. 重新核对 ScopeSnapshot 与业务库版本；复用并扩展 `verify_evidence()` 覆盖方剂／本草／剂量的实际来源和附件。
5. 对正式分析结果检查辨证、方剂、本草三阶段真实产物及最后审核记录，顺序和版本匹配；有无候选均不得少阶段。辅助模板只能标记main_chain_completed=false，不能借模板许可发布未经审核的专业内容。
6. 重算 draft、候选、依赖和证据指纹，与 permit 及 review_attempt 一致；核对没有新 open 阻断发现。
7. 按 permit.capabilities 读取已经冻结的发布内容，不再调用模型、不重建临床卡片、不原地清洗剂量。
8. 条件更新 permit：只有 `status=issued AND run_id匹配` 才能改为 consumed，必须恰好更新一行。
9. 在同一事务保存消息、最后成功病例状态、病程／待答项、画像建议、最终答复候选及 answer.final，条件更新运行状态。
10. 任一步失败全部回滚；提交后再向 SSE 队列发送已落库的最终事件。重连读取相同 sequence，不再次插入或重复消费许可。

运行的终态转换、最终sequence分配及取消使用同一run协调锁，事务中不等待模型或工具。成功提交后停止接收非终态业务事件；迟到工具观察只能丢弃或写明确的内部排障记录，不能改写已发布内容。

验收通过与事务提交间的画像修改、来源停用或取消竞争都必须有测试。发布许可只证明指定版本可进入提交检查，不能覆盖事务时的新变化。

## 14. 数据库存储与迁移

SQLite 继续作为权威存储；不新增消息队列或独立调度服务。第一版仍使用单后端进程。完整输入和发现通过归属保护的存储读取，metadata-only 回放只提供白名单投影。

### 14.1 复用与扩展现有表

| 表 | 改动 | 语义 |
| --- | --- | --- |
| `chat_runs` | 新增 `architecture_version TEXT`、`policy_version TEXT` | 旧记录留空；新图必填，telemetry 保存聚合摘要 |
| `candidates` | 新增 `kind TEXT NOT NULL DEFAULT 'legacy'`、`metadata_json TEXT NOT NULL DEFAULT '{}'` | kind 为 answer／plan／legacy；区分整份输出候选与临床计划 |
| `messages` | 新增 `acceptance_id TEXT`、`release_permit_id TEXT` | 旧消息可空；新消息必须可追溯最终裁定和许可 |
| `run_events` | 沿用主键 `(run_id, sequence)` | 存新增版本化事件，不另建 SSE 真相源 |
| 病例、画像、病程表 | 第一版不重复建表 | 通过适配器生成 ScopeSnapshot 和 FactRecord |

**候选 ID 的兼容必须显式处理。** 当前 `run.candidate_id` 及事件顶层 candidate_id 是“整份输出候选”，即使没有个人处方也会存在。新内部字段 `answer_candidate_id` 对应它；`CandidateEnvelope.candidate_id` 是 kind=plan 的临床候选；两者不要求相同。`answer.final.candidate_id` 继续保留旧的输出候选含义，新增 `plan_candidate_id` 表示临床候选。`_save_answer()` 中从 run.candidate_id 读取个人计划审批的逻辑必须改为显式读取 plan_candidate_id，不能混用。

临床候选内部状态与旧事件状态通过适配器对应：draft→generated、under_review→reviewing、approved／rejected／final 保持相同，superseded 是新失效态。旧 answer 行 generating／generated／reviewing 等状态继续兼容；新 `verification.completed` 事件不能像旧 review.approved 一样无条件把所有相关行都改为 approved。

### 14.2 新增表及全部列

约定：每张 run 子表的 run_id 都外键到 chat_runs 并 ON DELETE CASCADE；表间引用校验同 run，不能仅靠 ID 全局存在。JSON 列写入前用本文严格模型验证；不得用 SQLite 任意 JSON 绕过 Schema。

| 表 | 列定义 | 必要约束／索引 |
| --- | --- | --- |
| `consultation_tasks` | `task_id TEXT PK, run_id TEXT NOT NULL, decision_id TEXT NOT NULL, expert TEXT NOT NULL, status TEXT NOT NULL, dedup_key TEXT NOT NULL, scope_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL` | UNIQUE(run_id,dedup_key)；INDEX(run_id,status) |
| `consultation_artifacts` | `artifact_id TEXT PK, run_id TEXT NOT NULL, task_id TEXT NOT NULL, expert TEXT NOT NULL, revision INTEGER NOT NULL, lifecycle TEXT NOT NULL, scope_sha256 TEXT NOT NULL, payload_sha256 TEXT NOT NULL, receipt_json TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL` | UNIQUE(task_id,revision)；INDEX(run_id,expert,lifecycle) |
| `workflow_decisions` | `record_id TEXT PK, run_id TEXT NOT NULL, kind TEXT NOT NULL, record_index INTEGER NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL` | kind=orchestrator／stage_dispatch／stage_transition／acceptance／repair；UNIQUE(run_id,kind,record_index)；分别保存DecisionRecord／StageInvocation／StageTransition／AcceptanceDecision／RepairTicket |
| `run_evidence` | `run_id TEXT NOT NULL, evidence_id TEXT NOT NULL, source_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL, PRIMARY KEY(run_id,evidence_id)` | 内容与来源版本不可原地替换；新版本使用新内部 evidence_id |
| `tool_observations` | `observation_id TEXT PK, run_id TEXT NOT NULL, task_id TEXT NULL, review_attempt_id TEXT NULL, outcome TEXT NOT NULL, observation_json TEXT NOT NULL, private_result_json TEXT NULL, created_at TEXT NOT NULL` | task／attempt 至少一个存在；INDEX(run_id)；原始必要工具结果受权限保护，不进入回放 |
| `review_packages` | `package_id TEXT PK, run_id TEXT NOT NULL, package_sha256 TEXT NOT NULL, draft_sha256 TEXT NOT NULL, package_json TEXT NOT NULL, created_at TEXT NOT NULL` | 包在预核验阶段后即持久化，包含预核验拒绝；内容不可原地修改 |
| `review_attempts` | `review_attempt_id TEXT PK, run_id TEXT NOT NULL, package_id TEXT NOT NULL, attempt_index INTEGER NOT NULL, package_sha256 TEXT NOT NULL, draft_sha256 TEXT NOT NULL, execution_status TEXT NOT NULL, report_json TEXT NULL, started_at TEXT NOT NULL, finished_at TEXT NULL` | package_id 外键到 review_packages；UNIQUE(run_id,attempt_index)；INDEX(run_id,draft_sha256) |
| `review_findings` | `finding_id TEXT PK, run_id TEXT NOT NULL, first_seen_attempt_id TEXT NULL, status TEXT NOT NULL, code TEXT NOT NULL, blocks_release INTEGER NOT NULL, target_id TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL` | INDEX(run_id,status,blocks_release)；每次状态变更另写事件保留历史 |
| `release_permits` | `permit_id TEXT PK, run_id TEXT NOT NULL, acceptance_id TEXT NOT NULL, answer_candidate_id TEXT NOT NULL, draft_sha256 TEXT NOT NULL, status TEXT NOT NULL, payload_json TEXT NOT NULL, issued_at TEXT NOT NULL, consumed_at TEXT NULL` | UNIQUE(acceptance_id)；同 run 只允许一个 consumed 许可的部分唯一索引 |

预核验发现可能出现在尚无 ReviewAttempt 时：此类 ReviewFinding 的 first_seen_attempt_id／last_seen_attempt_id 允许为空，改由 gate_check_ids 与 workflow_decisions 的裁定记录关联；进入模型尝试后再记录尝试关联，不制造虚假验收 Agent 执行记录。

表中的 payload_json 保存相应完整严格对象；索引列是投影，写入时同事务核对一致。RepairTicket 生命周期可更新，旧内容和裁定事件不可回写；DecisionRecord／AcceptanceDecision 只追加。查询先校验 chat_runs.user_id，删除会话须级联清理全部新表及检查点，不能遗留患者包。

`StageTransition={transition_id:ID, run_id:ID, from_stage:StageName, to_stage:StageName|finished, trigger:normal_advance|review_repair|final_release, completed_dispatch_id:ID, repair_ticket_id:ID|null, scope_sha256:Hash, policy_version:string, created_at:Timestamp}`。normal_advance只允许固定相邻阶段，review_repair必须匹配白名单返工，final_release只允许reviewer→finished。WorkflowCursor每次转移随运行telemetry持久化，事件记录交接；暂停／失败保留当前阶段与真实状态，不额外捏造一条转移。

### 14.3 迁移步骤

1. 使用与现有 db 初始化一致的幂等升级方式加表／加列，先备份业务库和检查点；验证重复升级不产生数据变化。
2. 旧 candidates.kind 保留 legacy，旧记录不补造审查包、凭据或许可；旧消息继续旧适配器展示。
3. 发布前排空活动运行或按现有重启策略取消，禁止同一运行中途切图。
4. 新图仅从业务库已提交事实和待答项恢复，不从旧图检查点导入候选／草稿。检查点 namespace 包含 architecture_version 与 run_id。
5. 新运行写入新版本；旧 mode 接口只作兼容入口，不能选择旧生产主图。
6. 回退应用版本前先停止新运行，保留可向后兼容的新增表列，不自动回滚患者业务数据；老版本只展示自己理解的历史，不能冒充已完成新验收。

## 15. API、SSE 与前端字段

### 15.1 请求与响应

`POST /api/chat` 保留 message、thread_id、files、run_id 等当前字段。mode 暂时继续接受 fixed／multi，统一进入新图并标记弃用；architecture_version、policy_version、review_mode、release capabilities 一律由服务端选择，客户端不能指定或关闭验收。

请求字段逐项如下，沿用当前后端约束：

| 字段 | 类型与默认值 | 来源及含义 |
| --- | --- | --- |
| `message` | 必填string，1～4000字符 | 用户原始query |
| `thread_id` | 可省略string或null | 现有会话；归属必须匹配当前账号，为空则按现有接口建立会话 |
| `files` | 可省略ID[]，默认空，最多5 | 本轮已选且属于当前用户的上传记录 |
| `run_id` | 可省略string；提供时匹配字母、数字、下划线或连字符，8～64字符 | 默认由服务端生成；重复请求沿用当前冲突处理 |
| `mode` | 可省略fixed或multi | 仅旧客户端兼容；新服务统一映射四阶段主链，不作为可选架构 |
| `background` | 可省略bool，默认false | 沿用当前后台运行语义，不改变验收要求 |

`stream`继续使用现有查询参数，默认false，不混入ChatRequest模型；`user_id`从鉴权取得，不接受客户端指定。

`answer.final.payload`、非流式完成响应和历史消息补充统一字段：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `architecture_version`、`policy_version` | string | 实际执行版本 |
| `result_kind` | ResultKind | 实际交付类型 |
| `plan_candidate_id` | ID? | 临床计划候选；旧 candidate_id 仍指整份答复候选 |
| `verification` | PublicVerification | 最终验收摘要 |
| `flow` | 扩展现有 WorkflowPresentation | 保留已有字段及冻结临床展示内容 |

`PublicVerification`完整字段：`schema_version:int=1`、`status:passed|limited|awaiting_input|blocked|legacy_unknown`、`review_mode:agent|deterministic_template|legacy`、`main_chain_completed:bool|null`、`stage_order:[bianzheng,formula,herb,reviewer]|null`、`acceptance_id:ID?`、`review_attempt_id:ID?`、`release_status:complete|limited|awaiting_input|blocked_notice|null`、`checked_criteria:CriterionCode[]`、`warning_codes:FindingCode[]`、`repair_rounds:int≥0`、`verified_at:Timestamp?`。新运行main_chain_completed必须为bool，仅三专业阶段真实执行且最终审核通过时为true，stage_order必须是固定四元组；旧消息两字段为null，不依据文字推断流程，也不把旧fixed历史改标为四阶段。其他字段只表示工程核验范围，不渲染为“临床安全认证”。旧消息为legacy_unknown，不补造passed。

未完成运行的public verification允许为null，以workflow_phase和实时事件表示正在验收，不提前填passed。最终成功交付必须存在PublicVerification；失败／取消只返回实际执行元数据，不能补造成功验收。

现有兼容字段 flow.mode 对新运行统一返回 multi，旧消息保留原值；新增 flow.architecture_version 作为真实架构依据。Flow.steps 新增 orchestrator、verification、repair 等实际阶段；兼容 status 映射为：awaiting_input→awaiting_input、blocked_notice→blocked、limited→restricted、complete 的 knowledge／requirements→answered、其他 complete→completed。运行错误继续 failed／unavailable，取消为 cancelled。

### 15.2 新 SSE 事件

共用现有外壳：`run_id:ID, sequence:int≥1, candidate_id:ID?, type:string, payload:严格事件对象`。新 payload 包含 event_version=1；同一事件不重复生成新序号用于重发。

| type | payload 字段（除 event_version） | 前端行为 |
| --- | --- | --- |
| `orchestrator.decision` | `decision_id, decision_index, current_stage, action, reason_code` | 显示当前固定阶段的交接原因，不携带可任意选择的expert |
| `workflow.stage_changed` | `transition_id, from_stage, to_stage, trigger, repair_round` | 显示固定四阶段的真实交接，拒绝未经授权的跳转 |
| `task.started` | `task_id, expert, purpose, repair_round` | 专家开始 |
| `task.completed` | `task_id, expert, artifact_id, artifact_status` | 只标阶段完成，不将私有草稿写入答复气泡 |
| `artifact.invalidated` | `artifact_ids:ID[], reason_code` | 对旧阶段标 superseded，隐藏旧候选卡 |
| `verification.started` | `review_attempt_id, draft_id, review_mode, attempt_index` | 显示“审查核验中” |
| `verification.completed` | `review_attempt_id, execution_status, verdict?, warning_codes:FindingCode[]` | 模型完成不等于已发布；等待最终裁定 |
| `acceptance.decided` | `acceptance_id, action, reason_codes, repair_round, result_kind` | 展示返工／等待／受限状态 |
| `repair.started` | `repair_ticket_id, repair_round, target_stage, reason_codes` | 显示定向重做，无内部问题正文 |
| `answer.final` | 沿用当前 payload + 上述响应新增字段 | 以最终冻结内容一次确认答复及卡片 |

新增状态字段最终以第3、6、10、11节类型为准；verdict在未完成审核时为null。task事件的expert仅是程序绑定的执行者，不能作为客户端选路参数。现有stage、agent.action、agent.observation、agent.completed保留；metadata-only回放只包含新增事件的枚举、ID、计数和时间，不导出fact quote、package、原始错误、工具参数或候选正文。

如保留旧 review.started／approved／rejected 事件作为适配输出，review.approved 只能由 acceptance.action=release 映射产生；不能从 reviewer.verdict=pass 直接生成。新前端以 acceptance 和 answer.final 为准。

### 15.3 查询接口与页面

- 扩展现有 `GET /api/runs/{run_id}`，返回 architecture_version、workflow_phase、public verification 摘要及预算；返回不含私有包。
- 新增 `GET /api/runs/{run_id}/verification`，仅运行所有者可读，返回 PublicVerification、按尝试排列的元数据、发现代码和状态计数。第一版不提供原始 package 或患者事实调试下载端点。
- 扩展现有 replay 白名单处理新节点／工具／事件；未知版本保留 unknown，不虚构通过。
- 前端去掉模式选择器；增加独立验收阶段、返工原因及次数。刷新、切会话、断线重连后按持久化事件恢复。
- 正文、专家摘要和方剂卡都以最终许可内的冻结内容展示。流式期间只展示阶段元数据；不把未审草稿作为可复制的最终医学内容。原有候选片段如仍保留，只进入内部受保护轨迹。
- `verification` 是发布后附加的程序元数据，不包含新的临床文字；其 ID／时间等不参与 draft hash，避免与许可互相递归。所有临床字段早已进入 FrozenPresentation。

`GET /api/runs/{run_id}/verification` 的明确响应契约：`run_id:ID`、`architecture_version:string?`、`workflow_phase:WorkflowPhase`、`verification:PublicVerification?`、`attempts:ReviewAttemptSummary[]≤4`、`finding_counts:FindingCounts`。`ReviewAttemptSummary={review_attempt_id:ID, attempt_index:int, review_mode:agent|deterministic_template, execution_status:ReviewExecutionStatus, verdict:ReviewVerdict|null, checked_criteria:CriterionCode[], finding_codes:FindingCode[], started_at:Timestamp, finished_at:Timestamp|null}`；`FindingCounts={open_blocking:int≥0, open_nonblocking:int≥0, resolved:int≥0, superseded:int≥0}`。旧版本缺失字段用null／空数组表达，不反推审查结果。归属不匹配按现有资源保护返回404。

## 16. 配置、运行预算和模型上下文

| 配置名 | 建议初值 | 生效范围 |
| --- | --- | --- |
| `QIWEN_ORCHESTRATOR_MAX_STAGE_DISPATCHES` | 12 | 整轮专业和审核Agent的实际阶段派发，正常4次，最多两轮全链返工再加8次；advance不重复计数 |
| `QIWEN_ACCEPTANCE_MAX_REPAIR_ROUNDS` | 2 | 审核结束后允许的白名单返工轮数 |
| `QIWEN_REVIEW_MAX_MODEL_STEPS` | 6 | 每次验收的逻辑模型决策；终报告、格式修正占用步骤 |
| `QIWEN_REVIEW_MAX_TOOL_CALLS` | 12 | 每次验收实际工具调用数，包括失败执行 |
| `QIWEN_MODEL_ORCHESTRATOR` | 继承全局模型 | 新增注册角色，timeout／retries 沿用现有角色机制 |
| `QIWEN_MODEL_REVIEWER` | 沿用当前 reviewer 配置 | 新验收 Agent 使用；不需要第二个 reviewer 角色 |

不新增关闭验收的普通请求参数。预算配置只列名称和默认值，不输出实际环境值。运行期间政策版本和上限快照固定，不因动态配置变化放宽当前运行。

第一版政策硬上限固定为阶段派发12、返工2、每次验收模型决策6／工具12，配置只能收窄，不能扩大；阶段派发配置最小为4，保障正常四阶段路径，不能配置为1来实现仅辨证。返工允许设0表示不返工，审核仍执行；验收模型步骤／工具上限为正整数。非法值在启动时仅报告变量名及无效类型，不输出原值。扩大上限须随policy_version和测试调整。

沿用整轮默认上限300秒、64次实际模型 HTTP 请求、128次工具调用、1000000 token 预算、6次格式修复、2次候选修订。上游 HTTP 重试、native／JSON 协议回退、Orchestrator、synthesis、reviewer 均计入同一账本。实际限制取整轮与局部上限的最小值，不为完成验收临时提高总额。

首轮验收加两轮返工后复核，最多3次 agent 验收；必要时再有一次确定性终末模板验收。程序在进入新的专家任务前检查是否仍有最少一次综合、一次验收及提交检查的预算空间；资源不足则提前停止或交付已确定的合法受限模板，不开始注定无法验收的新候选。输出 token 预留继续由现有调用入口执行，不能把未返回 usage 当作零消耗。

上下文分三种投影：专家只读任务所需事实与证据；Orchestrator 只读结构化产物／问题／剩余额度；reviewer 读取冻结完整交付及必要依据。过大的包不能靠丢弃安全事实或未解决发现通过预算检查。若达到契约数组上限也按输入容量错误停止，禁止静默截断。

## 17. 代码改造清单

```text
backend/app/
  workflow.py                         唯一主图；路由、验收闭环及结束路径
  consultation/
    contracts.py                      本文运行、任务、产物、问题、草稿契约
    graph.py                          沿用multi：辨证→方剂→本草→审核固定主链
    orchestrator.py                   当前阶段任务准备、累积上下文交接及受限返工
    dispatcher.py                     阶段游标、固定后继、白名单回退、去重与预算
    artifacts.py                      产物登记、版本、依赖闭包失效
    synthesis.py                      结构化综合；冻结前形成完整内容
    store.py                          任务、产物、决策与证据持久化
  verification/
    contracts.py                      审查包、发现、裁定、返工、许可契约
    package.py                        输入快照、规范化、hash与上下文投影
    precheck.py                       来源、候选、卡片、规则确定性检查
    agent.py                          独立 reviewer 模型工具循环
    tools.py                          四种只读验收工具
    policy.py                         适用检查、阻断、返工与发布能力计算
    findings.py                       问题登记、关联、解决与复核
    permits.py                        发放／作废／事务消费发布许可
    store.py                          包、尝试、发现及许可落库
  agents/
    bianzheng.py / formula.py / herb.py 从 multi.py 提取专业实现
    runtime.py / tools.py             复用，增加稳定 observation_id
```

现有文件的必要修改：

| 文件 | 实际改动 |
| --- | --- |
| `workflow.py` | 从原multi分支收敛唯一主链，保留三专业Agent及最后审核的顺序；显式接入Orchestrator和阶段游标；旧finish仅做最终检查 |
| `agents/multi.py` | 分步拆解；去除对 workflow._context／_review 的反向依赖，迁完删除生产调用 |
| `model.py` | 注册 orchestrator；以新 ReviewModelOutput 替代新图中的二字段 ReviewResult；旧类型仅用于历史／冻结基线 |
| `context.py`、`context_budget.py` | 增加调度／验收投影，保留统一调用前预算及安全事实 |
| `stage_acceptance.py` | 凭据增加产物版本及依赖；按活跃依赖闭包校验，不按阶段名取最后一个 |
| `prescription.py`、`prescription_reference.py` | 复用核验语义；冻结后只读检查，所有清洗／降级在冻结前生成新版本 |
| `evidence_gate.py` | 保留事务内公开来源与附件核对，扩展结构化方剂、本草、剂量来源指纹 |
| `runs.py` | 区分整份答复候选和计划候选；新阶段／事件；取消作废未消费许可；避免旧 review 事件自动批准新候选 |
| `main.py` | 新接口和最终字段；_save_answer 按许可及 plan_candidate_id 提交，答复／事件／许可消费同事务 |
| `db.py` | 幂等迁移及级联删除，迁移测试使用隔离数据库 |
| `run_replay.py` | 新节点、工具、事件及停止原因白名单，保持元数据投影 |
| 前端 `types.ts / backend-contract.ts / stream.ts / useChat.ts` | 新契约、事件恢复、结果与验收状态映射，保留旧消息适配 |
| 前端聊天与轨迹组件 | 删除模式切换，展示验收和返工，按冻结结果更新正文及卡片 |
| 文档与评测 | 更新 architecture／agent／api／harness／testing／deployment；基线保留版本归属，不重标历史数据 |

## 18. 可执行的分阶段 implementation plan

每阶段形成可独立审查的改动；阶段依赖按序，不能在契约和事务门禁未完成时仅上线“多了一个审查模型”。以下是实施任务及完成标准，非已完成记录。

| 阶段 | 任务 | 交付物 | 完成标准 |
| --- | --- | --- | --- |
| P0 契约与映射 | 按本文定义严格类型、枚举、hash规范；对当前状态和字段逐项建立适配表 | contracts、合成 JSON 夹具、字段迁移说明 | 三专家、调度、审查、裁定及许可夹具全部可解析；未知字段和非法动作被拒绝；确定旧 source_ids 语义 |
| P1 持久化基础 | 幂等加表列；实现 store、归属校验、不可变快照、删除级联 | 数据迁移和存储层 | 空库／旧库／重复升级通过；越权跨run引用被拒；删除后无残留包；历史不补造验收 |
| P2 专家标准化 | 拆 multi.py；适配统一产物、稳定证据观察、阶段凭据及候选双ID | 三专业模块及依赖登记器 | 现有追问、来源、处方和取消回归通过；本草核对不能直接批准整份答复 |
| P3 固定顺序编排 | 复用原multi顺序，接入Orchestrator任务组织、阶段游标、交接和白名单回退 | 顺序四阶段graph | 正常序列严格为辨证→方剂→本草→审核；跳过／交换／并行主链均拒绝；阶段内自主工具调用保留 |
| P4 独立验收 | 冻结完整草稿和包；四个只读工具；ReviewModelOutput、发现与问题复核 | reviewer、precheck、policy | 程序风险不可覆盖；未知引用、未回应旧问题和缺失必查项不能通过；服务故障无pass |
| P5 发布事务 | 实现 permit、最终门禁、答复与卡片hash；替换_save_answer路径 | 唯一可发布链 | 验收后改正文／剂量／卡片／画像／来源均拒绝；取消竞争和重复提交正确；许可单次消费 |
| P6 接口与页面 | 新事件、元数据查询、旧mode兼容、去除模式选择、前端状态恢复 | 单入口问答体验 | 等待、返工、验收、受限和失败不混淆；刷新后展示与最终持久化内容一致；旧历史保持原样 |
| P7 统一切换与评测 | 所有新轮次只走新图；移除旧生产分支；补充真实链路评测与文档 | 可部署统一架构 | 功能矩阵全部通过；真实模型报告明确架构／政策版本、耗时、用量及人工复核范围 |
| P8 部署交付 | 执行项目要求的容器更新与健康检查，检查界面和一次完整流程 | 部署证据和交付说明 | 容器健康、接口可访问、实际响应为新architecture_version；未完成项如实记录 |

建议提交边界与 P0～P8 对齐，验证后创建本地提交；推送仍只按用户明确要求执行。中间阶段保持现有生产链可运行，内部测试可直接调用新图；最终切换后不保留可被请求选择的旧生产路径。阶段性内部接入开关只用于发布，不作为审查失败时的降级路线。

## 19. 测试矩阵与验收证据

### 19.1 必要新增行为测试

| 测试文件建议 | 必测行为 |
| --- | --- |
| `test_consultation_contracts.py` | 枚举、null条件、未知字段拒绝、跨专家payload不匹配、无限／负剂量及非法source引用 |
| `test_orchestrator_dispatch.py` | 固定四阶段顺序；拒绝跳过／交换／并行阶段；无候选仍实际调用方剂／本草；只有审核白名单可回退；12次阶段派发上限 |
| `test_artifact_dependencies.py` | 辨证／候选／文案变化各自正确失效；旧凭据不误阻止完整修复的新链，也不被简单覆盖绕过 |
| `test_verification_agent.py` | 事实否定误读、虚假引文、跨专家矛盾、遗漏警告、模型pass与问题冲突、缺必查项、只读工具越权 |
| `test_acceptance_policy.py` | 确定性风险优先、返工目标选择、追问必要性、reject受限模板、模板收束仅一次、预算不重置 |
| `test_review_findings.py` | 同一问题跨版本保留；未提供解决证据不能关闭；superseded不能冒充resolved |
| `test_release_permits.py` | 全部hash绑定、单次消费、重放、过期版本、模板与agent许可区分 |
| `test_verified_commit.py` | 许可检查、消费、消息、状态和answer.final同事务；任意失败回滚；取消／画像／来源更新竞争 |
| `test_workflow_architecture_migration.py` | 旧mode入参统一、新旧候选ID不混用、旧历史只读、检查点隔离、新表级联 |
| 前端验收与轨迹测试 | 新事件顺序／重复投递／断线恢复；不显示未审草稿；旧消息不补造passed；处方卡与复制内容一致 |

这些是行为边界测试，不逐行复刻实现。继续运行现有 agents、stage_acceptance、run_budget、run_replay、patient_identity、consultation_followup、prescription、attachment_evidence 等相关回归；前端运行现有展示、SSE、恢复与临床处方测试。

### 19.2 真实链路评测

使用公开知识问题及隔离合成病例集，覆盖正常、证据不足、反证矛盾、候选返工、追问和拒绝，不自动导出真实患者数据制作夹具。至少记录：

- `architecture_version / policy_version / dataset_version / model_roles`：可追溯版本，模型名称可记录但不含端点凭据。
- `goal_completion_rate / unsupported_claim_rate / false_release_rate / unnecessary_repair_rate`：由事先标注的评测集和人工核对定义分母，不能用 reviewer 自评代替真值。
- `repair_success_rate / mean_repair_rounds / unnecessary_question_rate`：检查闭环是否解决问题，而非只增加请求次数。
- `latency_mean_ms / latency_p95_ms / model_requests / tool_calls / reported_tokens / unknown_usage_requests`：统计调度与验收带来的开销，usage缺失不作零计费。
- `scope_violation_count / stale_release_count / cancellation_commit_count`：工程负向用例必须为0；只代表所测场景，不宣称普遍临床安全。
- `stage_order_violation_count / skipped_required_stage_count / fabricated_stage_completion_count`：必须为0；正常与知识任务均有三专业阶段和最终审核的真实记录，前置暂停明确标记未完成主链。

### 19.3 部署前检查顺序

1. 后端离线 Mock 回归，前端组件测试、lint和生产构建；真实模型运行单独标记，不把Mock通过当作真实推理质量。
2. 备份业务库和检查点，验证迁移和历史读取，停止／排空活动运行。
3. 必须在项目根目录执行 `docker compose up --build -d`；随后 `docker compose ps` 确认 backend／frontend 均 healthy。
4. 请求 `http://127.0.0.1:23000/api/health` 与 `http://127.0.0.1:23000/chat`，确认健康响应及HTTP 200。
5. 用隔离账号完成一轮知识问答、一轮完整会诊、一次定向返工和一次取消，检查实际 architecture_version、verification 和历史恢复。
6. 交付中列明实际启用版本、运行配置模式、测试范围及未完成检查；不能将代码构建通过等同于容器服务已更新。任何日志输出先脱敏，不展示.env、请求头或凭据。

## 20. 开始编码前锁定的关键决策

本计划已经给出以下默认实现选择，无需在实施中重新引入并列架构：

1. 唯一主Workflow；Orchestrator沿辨证→方剂→本草→审核固定顺序调度四阶段；Workflow只约束总体流程和边界，阶段内保留原multi-agent自主工具能力。
2. 升级已有 reviewer 为新验收 Agent，不重复添加另一层同义模型审批。
3. 先冻结全部正文及卡片，再验收；程序裁定并发放与版本绑定的许可，事务内消费。
4. 模型生成的最终内容必须验收；严格固定模板可走显式程序验收，紧急风险提示不依赖模型可用性。
5. `verdict` 是模型建议；`AcceptanceDecision.action` 才是控制动作；ReleasePermit 才允许进入最终提交检查。
6. 返工保持旧发现和失效链，最多两轮，不能通过重建运行内对象重置预算。
7. 当前 `candidate_id` 的答复候选语义保持接口兼容，新增 plan_candidate_id 明确临床候选，避免混用。
8. 本轮只交付计划和字段说明；实现阶段再执行代码改造、测试和 Docker 更新。

## 附录 A：冻结发布包中的现有处方参考字段

下列字段沿用前端现有类型，由服务端来源和安全生成器产生，验收后不得重新查询并替换。这里补齐字段明细，避免FrozenPresentation留下未约束的展示对象。

| PrescriptionReference 字段 | 类型 | 含义 |
| --- | --- | --- |
| `name` | string≤100 | 真实方名 |
| `source` | string≤1000 | 方剂来源说明 |
| `rationale` | string≤3000 | 当前选方或文献对照解释 |
| `indication` | string≤2000? | 实际来源条目的适应描述 |
| `approved` | 固定false | 参考卡不冒充已批准个人处方 |
| `dose_notice` | string≤1000? | 独立剂量说明 |
| `uncertainties` | string[]，最多20 | 未解决条件 |
| `safety_warnings` | string[]，最多30 | 实际需展示的风险和限制 |
| `herbs` | ReferenceHerb[]，最多40 | 真实来源组成 |

| ReferenceHerb 字段 | 类型 | 含义 |
| --- | --- | --- |
| `herb_id` | SourceID | 实际药材标识 |
| `name` | string≤100 | 名称 |
| `preparation` | string≤500 | 炮制，不能与剂量证据错配 |
| `effect` | string≤1500? | 药物作用解释 |
| `cautions` | string≤1500? | 该味药警示 |
| `verification_status` | `unverified / verified / rejected` | 程序核验结果 |
| `dosage` | Dosage | 当前可显示剂量；未核验范围不得进入这里 |
| `reference_dose` | LiteratureDoseRange? | 独立的文献参考范围，不写回个人候选 |

`LiteratureDoseRange` 全部字段：`min:number>0`、`max:number≥min`、`unit:string≤40`、`kind:literature_range`、`basis:string≤1000`、`preparation:string≤500`、`source:string≤1000`、`url:string≤2000`、`quote:string≤2000`、`checked_at:string≤40`。它由现有资源条目和生成器提供，保留原始单位与时间精度，不自动换算古代剂量。参考出处URL只用于展示来源，不成为验收Agent任意抓取网络的入口。

## 附录 B：新错误到现有运行终止原因的映射

| 新链路情况 | chat_runs.status | 对外stop_reason.code |
| --- | --- | --- |
| 正常通过并提交 | completed | completed |
| 追问模板正常提交 | completed | needs_input |
| 有来源不足的受限分析正常提交 | completed | insufficient_evidence |
| 已知风险受限提示正常提交 | completed | safety_restricted |
| reviewer提供方不可用／超时 | failed | model_unavailable |
| 非法调度或验收JSON，格式修正后仍失败 | failed | invalid_output |
| 调度或验收局部轮数耗尽 | failed | step_limit |
| 整轮预算或时限耗尽 | failed | budget_exhausted |
| 上下文或输入包容量不足 | failed | context_capacity |
| 范围／来源陈旧或必要阶段凭据不一致 | failed | stage_rejected |
| 其他受控服务故障 | failed | service_failure |
| 用户停止／断连／重启 | cancelled | 沿用user_cancelled／client_disconnect／service_restart等实际原因 |

不得因为追加验收Agent而把不可用映射为needs_input，或把候选被拒绝映射为已批准。详细内部发现保留对应FindingCode；公开停止原因继续使用现有受控枚举。
