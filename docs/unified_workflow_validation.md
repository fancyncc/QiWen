# Workflow v2 实现与验收记录

日期：2026-12-11。新架构 workflow_sequential_agents_v2，定义 qiwen_sequential_consultation_v2，策略 sequential_review_v1。

## 已实现行为

生产主链为 Query→辨证→方剂→本草→审核，Workflow 代码直接派发并管理边界；Orchestrator 模块、角色和模型请求已移除。保留自主工具循环、冻结审查包、独立审核、程序阻断、有限后缀返工、单次许可和原子发布。历史 v1 消息、包、哈希及派发事件不重写，前端同时识别 v1/v2。

代码拆为 consultation/graph.py、state.py、tasks.py、artifacts.py。派发审计 kind=workflow_dispatch、origin=workflow；内部状态改为 workflow_state，专业输入改为 stage_task。旧模型角色配置不能重新启用调度；新阶段预算配置优先，旧名称仅作弃用别名。

## 当前验证进度

- 首轮后端定向回归：50 passed。
- 新增边界及原生/JSON协议专项：34 passed。
- 前端最终全量：20个文件、116项测试通过；TypeScript和ESLint通过。
- JSON Schema及完整字段索引已导出并通过 --check。
- 最终完整后端回归：718 passed，1090.87秒（18分10秒）；完整批次零失败。运行使用Mock、BM25、无重排、HF离线、临时业务数据库和无pytest缓存；未调用付费模型。
- 实际运行 Docker 数据库已通过 SQLite online backup 备份到本机 .data/backups/workflow-v2-before/；两份数据库均 integrity_check=ok，不纳入Git。主库和检查点分别取得一致快照，未暂停生产服务；它们不是跨库原子快照。
- Docker前后端镜像已构建通过；镜像内后端77个、前端65个源文件与工作区逐文件指纹一致。
- 新镜像隔离Mock冒烟通过：临床问题及同会话知识问题都实际经过辨证→方剂→本草→审核并返回v2；使用临时数据库，不写入生产数据。
- 已执行 docker compose up --build -d；实际前后端容器均 healthy，http://127.0.0.1:23000/api/health 与 /chat 均返回200。运行容器内后端77个、前端65个源文件与工作区逐文件指纹一致。

流程、字段和迁移细节见 [实施方案](unified_workflow_implementation_plan.md)、[字段索引](workflow_fields.md) 和 [Schema](unified_workflow_contracts.schema.json)。历史v1验证结果见 [档案](archive/v1_unified_workflow_validation.md)。

运行中后端容器内的隔离Mock冒烟再次通过：临床问题与同会话知识问题均完成四阶段；使用临时数据库，生产数据未被测试写入。提交前配置敏感值扫描无命中，差异检查通过。本轮仅创建本地Git提交，不推送远程。
