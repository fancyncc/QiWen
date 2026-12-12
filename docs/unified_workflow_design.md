# 当前架构：Workflow 直接调度

本轮十五章决策、流程及字段审核见[目标架构审核稿](workflow_next_review.md)、[目标字段契约](workflow_next_fields.md)和[分阶段实施计划](workflow_next_implementation_plan.md)。实际实现、迁移限制和本轮工程验收见[交付记录](workflow_next_delivery.md)，能力范围以该记录为准。

Query → 辨证 Agent → 方剂 Agent → 本草 Agent → 审核 Agent，由 Workflow 代码管理执行边界。Orchestrator Agent 已删除，各专业自主工具循环和独立审核保留。

完整流程图、职责、状态、返工及迁移见 [v2 实施方案](unified_workflow_implementation_plan.md)，全部字段见 [字段索引](workflow_fields.md) 和 [代码导出 Schema](unified_workflow_contracts.schema.json)。

旧 v1 设计见 [历史档案](archive/v1_unified_workflow_design.md)，不代表当前架构。
