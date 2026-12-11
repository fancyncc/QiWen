# 统一工作流实现与验收记录

实现日期：2026-12-11。对应架构 `workflow_sequential_agents_v1`，策略 `sequential_review_v1`。

## 复核入口

- [实际执行图、职责和状态边界](agent.md)
- [四幅审核图与字段字典](workflow_review_packet.md)
- [实际类型、必填项、枚举、数量和长度约束](unified_workflow_contracts.schema.json)
- [详细实施计划与模块映射](unified_workflow_implementation_plan.md)

## 已实现行为

生产只运行 Query → 辨证 → 方剂 → 本草 → 审核。Orchestrator 在当前阶段准备任务、交接全部前序产物并执行审核批准的后缀返工；代码维护固定后继。三个专业 Agent 保留自主模型/工具循环，审核 Agent 独立读取冻结的产物和证据。空候选与知识问答均实际经过四阶段。

正文、参考卡片与专家说明在审核前生成并冻结。程序门禁和独立审核共同决定发布；草稿、候选、范围、来源或版本变化后旧许可失效。发布许可在最终答复、会话状态和最终事件的同一事务中单次消费，终态运行不能再次签发。暂停和受限模板明确不算完成主链，不公开未审核的临床产物。

存储采用增量幂等迁移；历史消息及 legacy 候选保留。实际模块划分：调度及产物适配在 `consultation/orchestrator.py`，冻结在 `verification/package.py`，裁定/返工在 `verification/engine.py`，审核工具在 `verification/agent.py`，许可复核/消费在 `verification/permits.py`，持久化统一在 `consultation/store.py`。三个专业子图继续使用 `agents/multi.py`。

## 验证

后端采用全量批次、失败用例复测及最终专项组合验证：全量批次 705 项中 704 项通过，唯一失败是仍断言旧架构行为版本的测试；更新为新架构版本后，该用例已单独复测通过。最终顺序工作流专项 24/24 通过，包含随后补入的终态许可及必查项不可标为“不适用”等 5 项边界。当前收集到的后端用例总数为 710，均已有通过记录；上述统计区分完整批次与补充复测，不将原批次描述为零失败。

已通过前端 20 个测试文件、114 项测试；TypeScript 检查与 ESLint 零警告检查已通过。新增展示回归验证已审核的 JSON 示例不会被旧解析器删除或转换成额外处方。完整契约及四个审核工具参数的 JSON Schema 已导出并通过一致性检查；跨字段与阶段条件仍由 `contracts.py` 的校验器和 `verification/engine.py` 执行。

已执行 `docker compose up --build -d`，容器内前后端源代码与工作区逐文件指纹一致。前后端健康，`http://127.0.0.1:23000/api/health` 与 `/chat` 返回 200。实际 Docker 业务卷更新前已离线备份两份 SQLite 数据库并通过完整性检查；备份在本机 `.data/backups/unified-workflow-before/`，不纳入 Git。

部署镜像内使用独立临时数据完成临床问答及同会话知识插问，均实际执行四阶段且各消费一次许可。此项和普通测试使用 Mock；两种真实协议测试使用本地 MockTransport，不代表已完成真实提供商的语义或临床质量评估。
