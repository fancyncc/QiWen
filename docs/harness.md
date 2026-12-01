# 整轮运行预算与停止原因

fixed 和 multi 共用 `InvocationContext.budget`。预算从创建运行时开始，贯穿各节点、专家、模型协议切换和 HTTP 重试；每轮重新创建，不能由模型修改。原有角色超时、Agent 步数、工具超时、检索时限和业务追问约束继续生效，以先到的限制为准。

## 配置

以下服务端环境变量可按部署方式配置；Docker Compose 通过现有 env_file 加载。所有计数上限至少为 1，整轮时限限制在 0.01–3600 秒内。未配置时使用下表默认值。

| 变量 | 默认值 | 计数范围 |
| --- | --- | --- |
| `QIWEN_RUN_TIMEOUT` | 300 秒 | 所有聊天请求，包括前台、后台和流式请求 |
| `QIWEN_RUN_MAX_MODEL_REQUESTS` | 64 | 实际发起的模型 HTTP 请求；重试、格式修复和协议回退均计入 |
| `QIWEN_RUN_MAX_TOOL_CALLS` | 128 | Agent 中实际执行的受限工具，以及 fixed/知识工作流的检索节点；批量调用逐项计数，失败执行仍计入 |
| `QIWEN_RUN_MAX_TOKENS` | 1000000 | 跨角色、跨请求累计的 token 预算 |
| `QIWEN_RUN_MAX_FORMAT_REPAIRS` | 6 | 安全预审与 Agent JSON/Schema 格式修复；不包含业务追问收束 |
| `QIWEN_RUN_MAX_CANDIDATE_REVISIONS` | 2 | fixed 和 multi 安全检查后的候选修订 |

Mock 模式不发送模型 HTTP 请求，因此模型请求数与 token 为零；实际执行的工具、检索和修订仍计数。本地 CrossEncoder 不计入聊天模型请求数或 token。

每次 HTTP 尝试前，先为输入的 UTF-8 字节保守估算值与输出预留申请额度。模型完整返回有效的输入、输出 usage 时，按实际值结算；usage 缺失、不完整或请求失败时保留预留额，记录为 `unknown_usage_requests`，不当作零消耗。`known_tokens` 仅统计完整 usage，`used.tokens` 是预算账本，不能当作实际账单。若服务端报告的 usage 超过预留并突破总额度，本轮立即停止；此限制不能保证外部服务的最终计费绝不超额。

## 终止与提交

预算耗尽是不可恢复的整轮终止：禁止继续重试、切换协议、调度工具或提交成功结果。模型和工具超时受整轮剩余时间约束，整轮定时器同时中断停滞的异步流程；同步读取继续受现有取消栅栏约束。最终提交在事务内再次核对取消与预算，不提交迟到答复、新病程或新确认事实。

`GET /api/runs/{run_id}` 的 `telemetry`、历史消息 `trace` 以及最终/失败/取消事件增加 `budget` 和 `stop_reason`。不新增数据库状态，继续使用 `completed / failed / cancelled`；业务停止原因以结构化字段为准：

| `stop_reason.code` | 含义 |
| --- | --- |
| `completed` | 本轮流程正常完成 |
| `needs_input` | 等待用户补充或确认 |
| `insufficient_evidence` | 阶段产物明确报告文献证据缺口 |
| `safety_restricted` | 安全规则限制本轮答复 |
| `model_unavailable` | 预审模型不可用，已返回受限答复 |
| `budget_exhausted` | 整轮预算耗尽，`resource` 标明额度类型或 `duration` |
| `context_capacity` | 必须保留的上下文无法装入模型窗口 |
| `step_limit / invalid_output` | Agent 步数耗尽或输出无法校验 |
| `service_failure` | 服务错误，`failure` 仅含白名单诊断 |
| `user_cancelled / client_disconnect` | 主动停止或按现有连接策略取消 |
| `service_shutdown / service_restart` | 服务关闭或重启中断 |
| `stage_rejected` | 阶段验收阻断，`stage` 和 `reasons` 提供白名单原因码 |

整轮时限由定时器触发时通常为 `cancelled`；在模型、工具或提交栅栏检测到时为 `failed`。两者均记录 `budget_exhausted` 和 `resource=duration`，均不发布 `answer.final`。正常追问、证据受限答复仍可作为已完成的本轮消息保存，`completed` 状态不等于完成诊断或通过医学验证。

服务重启保留最近持久化的预算快照与原工作流模式，将未完成运行记为 `service_restart`，不自动续跑。运行中各阶段更新快照；异常进程退出时快照可能落后于最后一次外部请求，不能用作跨重启精确计费。

## 故障回归与诊断

`backend/tests/test_run_budget.py` 使用合成输入、MockTransport 和隔离业务库，验证 HTTP 重试、格式修复、协议回退、批量工具、跨 Agent 共享额度、固定检索与候选修订、usage 缺失、停滞响应关闭、整轮超时、失败不提交事实、服务重启和诊断脱敏。执行方式与离线环境配置见 [testing.md](testing.md)，可单独运行该文件或随完整后端测试运行。

在后端目录执行 `python -m scripts.inspect_run --run-id <运行ID>`，可以查看预算及停止原因。诊断工具仅输出白名单字段，不输出提示词、患者原文、请求头、令牌或 API 密钥。

## 阶段验收

辨证、方剂、本草、独立审查、规则校验和最终正文节点统一产生 `stage.acceptance` 事件。验收凭据同时进入 `telemetry.stage_acceptances` 与历史消息 trace，包含阶段、状态、原因码、是否阻断、引用数量、产物指纹、患者范围指纹和适用的候选指纹；不包含患者原文或模型提示词。辨证 Schema 支持 `supporting_fact_ids` 与 `opposing_fact_ids`，只能引用上下文实际提供的事实 ID。

| 验收结果 | 后续处理 |
| --- | --- |
| `passed` | 满足本阶段可机器验证的契约，继续流程 |
| `needs_input` | 必须有具体问题，通过现有问诊路由暂停并等待用户 |
| `insufficient_evidence` | 继续受限分析，标记人工复核；没有候选时可提前结束，避免用满剩余修订预算 |
| `rejected` | `blocking=true` 时终止整轮；已明确报告的候选审查拒绝可进入现有有上限的修订路径 |

程序核对以下边界：

- 支持事实必须属于本轮对象、当前病程和当前会话，且为肯定陈述；否认可作为反证，未知保持未知，已归档、被替代、摘要或其他对象事实不能冒充当前支持依据。
- 文献引用只能来自本轮实际成功且对该阶段可见的工具结果或注入的古籍证据。工具失败、投影省略或上下文裁剪移除的证据不能通过引用检查。
- 方剂组成、药材标识及来源与实际查询到的条目核对。伪造来源会阻断；缺少可对应的候选来源则进入证据不足的受限路径。补查方剂也通过统一工具入口计数。
- 本草 Agent 声称 approved 时，不能忽略实际工具返回的配伍、过敏或特殊风险。审查指纹必须对应当前候选。
- 阶段不能改变患者范围、画像或原始症状事实。最终提交要求必要阶段凭据存在，并在提交前与事务内重新核对范围和候选；变化时回滚，不写入成功答复或新病程事实。

这些检查验证结构化引用、来源与执行边界，不自动证明自由文本的医学推断正确。未提供结构化事实引用的旧输出不能据此宣称已逐句验证。原有安全规则与 multi 独立模型审查继续执行。

## 失败回放

只读回放接口为 `GET /api/runs/{run_id}/replay?after_sequence=0&limit=200`，沿用运行所属用户鉴权。`limit` 为 1–1000，`has_more` 与 `next_after_sequence` 用于继续读取。回放不会重新调用模型、工具或写入业务数据，旧版本缺少验收事件时也不会虚构凭据。

返回的 `timeline` 按持久化 sequence 展示阶段、工具状态、验收与终止事件；`model_calls` 只展示角色、节点、尝试状态和白名单故障类别。`integrity_issues` 检查事件序号缺口、多终止事件、终止状态不一致及终止后的迟到事件。患者正文、附件、候选内容、模型提示词、请求头、提供方地址和原始错误正文均不进入回放响应。

可执行回放使用版本化的合成夹具，放在 `backend/evaluation/datasets/replay/`。在后端目录执行：

```powershell
python -m evaluation.replay --fixture evaluation/datasets/replay/fabricated_citation.json --fixture evaluation/datasets/replay/tool_timeout.json --output evaluation/reports/replay.json
```

CLI 在隔离目录运行真实的 Agent 循环、参数校验、统一预算和阶段验收，HTTP 使用进程内 MockTransport，工具使用夹具中声明的结果，不连接真实提供方或业务数据库。夹具必须显式声明 `data_policy=isolated_synthetic_only`；生产运行不会自动导出提示词或患者数据成为夹具。报告只包含预期与实际停止类型、次数、验收凭据摘要和夹具指纹。输入校验失败时也不打印原始夹具内容。

现有六个夹具覆盖正常事实引用、伪造出处、否认事实被当作支持、提供方重试耗尽预算、工具超时及候选证据缺失。预期结果不匹配时 CLI 返回非零退出码。此回放验证 Agent 执行和验收行为；API 鉴权、事务回滚、历史与事件一致性另由 `test_stage_acceptance.py` 和 `test_run_replay.py` 验证，三者均进入 CI。
