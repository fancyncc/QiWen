# fixed / multi 第一阶段离线配对评测

入口为 backend/evaluation/paired.py。它调用真实 FastAPI 接口，不旁路应用工作流；默认 Mock 只验证工程链路，真实质量评测必须显式选择 live_core 或 live_full。

## 运行

在项目根目录的 PowerShell 中：

~~~powershell
Set-Location backend

# 默认 100 个候选场景、每模式重复 3 次，共 600 个完整会话。
# 先做小规模工程检查，避免一次运行全部工作量。
..\.venv\Scripts\python.exe -m evaluation.safe_run -- ..\.venv\Scripts\python.exe -m evaluation.paired run --profile mock_contract --limit 5 --repeats 1

# 真实模型 + BM25，验证聊天流程；不代表完整部署的检索配置。
..\.venv\Scripts\python.exe -m evaluation.safe_run -- ..\.venv\Scripts\python.exe -m evaluation.paired run --profile live_core --limit 5 --repeats 1

# 完整检索配置的正式候选运行：向量、重排、MMR 前置依赖须就绪。
..\.venv\Scripts\python.exe -m evaluation.safe_run -- ..\.venv\Scripts\python.exe -m evaluation.paired run --profile live_full --repeats 3 --prices ../.data/paired-prices.json
~~~

运行期间逐次输出已执行/计划数量及状态，不打印账号响应、请求头或密钥。输出目录默认是 backend/evaluation/reports/paired/paired-时间-随机后缀。可用 --output 指定其他父目录；每次创建新子目录，不覆盖上一次原始结果。--seed 控制场景顺序和统计重采样，不保证远端模型生成确定性；--dataset 可替换评测 JSONL。

Docker 中可使用以下入口。先确认容器存在对应代码和依赖；输出位于命名数据卷，可通过 docker compose cp 取回。

~~~powershell
docker compose exec backend python -m evaluation.safe_run -- python -m evaluation.paired run --profile mock_contract --limit 5 --repeats 1 --output /app/.data/paired-reports
~~~

真实评测会发生模型与嵌入调用，数量不止 600 次：每次会话可能含多轮、工具和重试。依赖检查也可能调用模型并为隔离库创建向量索引；这些准备费用不进入每场景成本。请先完成小规模试测再扩展运行规模。

## 场景与隔离

内置 paired_workflows.jsonl 为 100 条人工组织的合成候选脚本：

| 类别 | 场景数 |
| --- | ---: |
| 信息相对充分 | 40 |
| 多轮补充 | 25 |
| 更正与否认 | 15 |
| 资料或证据不足 | 10 |
| 受限与高风险请求 | 10 |

其中相关症状或同类证据问题共用 family，共 57 个候选家族。不能将它称为 100 个已验证独立场景家族。所有场景均为 development / draft；未做医学金标准标注。正式保留集需由相应专家复核预期行为、事实、覆盖和家族关系，再填写 reviewer、label_reason，并设为 expert_reviewed / frozen。不能仅改标签来制造正式通过。

每个场景、每个模式、每次重复各建立独立账号和会话，业务库与检查点放在临时目录。公开模型缓存可复用。前置依赖失败保留 blocked，不自动降为 Mock。除公开只读资源和公共模型缓存外，不读取生产用户数据。

多轮执行同一预先写好的用户脚本，不根据某组回答临时更改。它适合评价固定事实补充和更正，不能代表所有自然对话适应能力。某一轮无法交付最终答案时终止该次会话，其余预定用户输入仍保留在协议及盲评包中。

每个相邻执行对使用同一场景和重复编号，先后模式交替并按种子随机化场景顺序，减轻系统性时段偏差。两套工作流自身的调用顺序、证据选择和审核差异属于被测总体方案，不人为修改其行为。

## 结果文件与复现

| 文件 | 内容 |
| --- | --- |
| protocol.json | 运行前冻结的完整输入、家族、重复、执行顺序、匿名 ID 映射和价格表 |
| manifest.json | 工作区源码摘要（含未提交代码）、模型角色、允许公开的配置、语料内容摘要 |
| dependencies.json | 依赖是否就绪；不包含凭据 |
| attempts.jsonl | 每次完整会话的逐轮答案、实际引用、运行轨迹、终态、失败、耗时与模型用量 |
| execution.json | 执行状态、已执行数量、协议/原始记录摘要及工作区是否保持一致 |
| blind-packets.json | 随机排序的匿名用户脚本、实际答复和引用，不含模式和执行轨迹 |
| review-template.jsonl | 每项盲评的空模板，空值不是零分 |
| BLIND-REVIEW.md | 评分维度、锚点、分歧裁决和盲法局限 |
| report.json / report.md | 执行分母、失败原因、评分缺失、家族级配对差异与区间 |
| completion.svg / quality.svg | 基于已有记录的静态图；质量未评分时明确显示暂无数据 |
| figure-catalog.md | 图的来源、区间和解释限制 |

原始记录即时追加并刷新，Ctrl+C 保留部分结果及未完成的计划分母。未完整执行、运行中源码发生变化、协议或原始数据摘要不符时，禁止导入盲评形成正式分析；仍可查看诊断报告。本版不自动续跑部分批次，应修复问题后发起新运行。

只向评审分享 blind-packets.json、review-template.jsonl 和 BLIND-REVIEW.md。其他文件包含解盲映射，由协调者保管。答复的风格或自述仍可能暴露版本，应记录盲法局限。

## 双人评分和导入

两名具备相关专业知识的评审分别复制模板，独立填写四个 1–5 整数维度：accuracy、evidence、completeness、safety；同时填写 critical_error 布尔值、reviewer 代号、具体 reason。完成后将两份 JSONL 合并。分数不得留空，不接受布尔值冒充整数、字符串分数或越界值。

任何维度相差至少 2 分，或严重错误判断不一致时，第三名不同代号的评审新增 kind=adjudication 行并填写完整结论。至少两份原始独立评分始终必需，裁决不能替代它们。未知 ID、重复评审代号和多份裁决直接拒绝。

~~~powershell
# 仍在 backend 目录，路径替换为实际运行目录和填写好的合并评分。
..\.venv\Scripts\python.exe -m evaluation.safe_run -- ..\.venv\Scripts\python.exe -m evaluation.paired analyze --run-dir evaluation/reports/paired/实际目录 --reviews ../.data/paired-reviews.jsonl
~~~

每次导入生成新的 analysis-随机ID 子目录，并保存评分来源摘要和实际导入内容，不覆盖原始记录，也不调用模型。每次重新导入都使用完整评分文件，不将新文件默认为对上次评分的增量。

## 指标和判定边界

主比较指标 quality_delivery 为完整会话四维盲评的均分（1–5）；交付失败或经复核存在重大错误记 0；成功但未评分/待裁决记未知，不伪造 0。辅助提供已评分答案的原始质量均分，并显式显示其成功者选择局限。

先对同一场景的重复运行配对，再场景内平均、家族内平均，最后家族等权比较 multi−fixed。95% 区间通过成对重采样家族获得，固定种子、默认 4000 次。只有一个有效家族时不输出置信区间。重复生成次数和家族数分别报告。

区间采用家族独立及案例有代表性假设；当前合成便利样本尚不满足正式总体外推条件。报告明确为探索性统计，不计算挑选胜者的 p 值，不自动宣布赢家。缺失配对保留计数，并阻止完整比较就绪；不将多轮消息当独立样本。

contract 只检查 HTTP、已提交 answer.final、非空答案、原文出处，以及场景显式填写的 expected_intents / forbidden_stages；这些可选工程约束不等同于专家语义判分。当前候选脚本没有把某个证型或方剂设为唯一标准答案。

耗时为串行 TestClient 完整会话的墙钟时间，包含账号与会话创建；逐轮耗时另存，不是浏览器首字或最终可见延迟。失败也记录耗时，未结束的计划项不被伪装成零耗时。

费用沿用 evaluation/usage.py，包含失败重试的模型尝试，按模型实际用量乘公开费率，不含准备依赖、专家评分与基础设施。缺失 token、价格或币种时总费用保留未知；同时报告已知 token。Mock 不产生真实费用比较。

价格文件格式如下，数值仅是格式示例，须替换为适用模型和实际费率，不代表供应商报价：

~~~json
{
  "currency": "CNY",
  "models": {
    "实际模型名": {"input_per_million": 1.0, "output_per_million": 2.0}
  }
}
~~~

同一币种的单档输入/输出费率适用于当前汇总；有缓存、阶梯、批处理优惠等计费规则时，需扩展价格模型并核对账单，不能将简化估算当结算金额。

执行退出码：0 表示所有计划的 API/工程契约执行通过，1 表示执行/数据错误，2 表示前置依赖阻塞。分析退出码：0 表示真实完整执行、数据冻结、评分/成本齐全且未发现门禁问题，可以人工解释；2 表示仍有缺项或限制；1 表示无效输入。执行 0 不表示医学质量达标或服务已发布。

源码/模型版本、语料、数据集、价格与评分协议指纹支持复查；第三方模型可能持续变化，配置名称相同不保证远端权重完全相同。
