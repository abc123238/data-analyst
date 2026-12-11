# 技术文档

一套面向**面试准备与理解项目**的手册，覆盖「企业数据分析 Multi-Agent（自动数据分析师 / BI Copilot）」的架构、核心机制、评测与生产化。

**原则：只写仓库里真实存在的行为。** 评测数字以 [评测体系](./07-evaluation.md) 与 `python -m eval.run_eval` 的实测为准。

## 文档约定

重点机制固定三块，避免「只讲概念不落地」：

| 块 | 作用 |
|---|---|
| **要点** | 先给结论，面试可直接复述 |
| **代码摘要** | 用伪代码 + 中文注释呈现机制，并标注真实文件路径 |
| **取舍 / 反例** | 为什么这样、不这样会怎样，边界在哪 |

完整实现以源文件为准；摘要只截关键分支。

## 怎么读

| 你想… | 去 | 关键文件 |
|---|---|---|
| 三分钟了解项目 | [项目速览](./01-项目总览/01-项目速览.md) | `README.md` |
| 完整口播一遍 | [三分钟自述](./01-项目总览/02-三分钟自述.md) | `runtime/loop.py` |
| 改简历 / 核对数字 | [简历写法](./01-项目总览/03-简历写法.md) | `eval/` |
| 分层与请求流 | [架构与请求流](./02-architecture.md) | `runtime/loop.py`、`agents/` |
| ReAct 循环 / 策略 / 自纠错 | [Agent 循环](./03-agent-loop.md) | `agents/react.py`、`agents/explorer.py` |
| 只读 SQL / 沙箱 / 安全 | [工具与沙箱](./04-tools-and-sandbox.md) | `tools/`、`sandbox/executor.py` |
| 容错 / HITL | [可靠性](./05-reliability.md) | `llm/client.py`、`hitl/gate.py` |
| 轨迹 / 指标 / p95 | [可观测性](./06-observability.md) | `telemetry/otel.py` |
| 金标准 / 消融 / 门禁 | [评测体系](./07-evaluation.md) | `eval/` |
| HTTP / 异步 / 队列 / CI | [生产化](./08-production.md) | `api/`、`workers/` |
| CSV 接入 / 前端 | [数据接入与前端](./09-data-and-frontend.md) | `api/datasets.py`、`web/index.html` |
| 边界与升级方向 | [限制](./10-limitations.md) | — |
| 拷打式追问 | [项目拷打 29 问](./project-deep-dive.md) | 对照 `agents/`、`eval/` |

## 章节

1. [项目速览](./01-项目总览/01-项目速览.md) / [三分钟自述](./01-项目总览/02-三分钟自述.md) / [简历写法](./01-项目总览/03-简历写法.md)
2. [系统架构与请求流](./02-architecture.md)
3. [Agent 循环、规划与自纠错](./03-agent-loop.md)
4. [工具层与可插拔沙箱](./04-tools-and-sandbox.md)
5. [可靠性与 HITL](./05-reliability.md)
6. [可观测性：轨迹与指标](./06-observability.md)
7. [评测体系与 CI 门禁](./07-evaluation.md)
8. [生产化：HTTP、异步与队列](./08-production.md)
9. [数据接入与可视化前端](./09-data-and-frontend.md)
10. [限制与边界](./10-limitations.md)

## 项目面试书

叙述三章（沿一次请求的生命周期展开）：

- [Chapter 1 · 从一句提问到一份报告](./interview/chapter1.md)
- [Chapter 2 · 让每个子 agent 独立算对](./interview/chapter2.md)
- [Chapter 3 · 当系统开始执行与上线](./interview/chapter3.md)

追问库：[逐题追问](./interview/04-qbank.md) ｜ 拷打：[项目拷打 29 问](./project-deep-dive.md) ｜ 目录：[面试书](./interview/README.md)。

## 请求路径（记住这一条就能画架构图）

```text
CLI / HTTP
  → runtime.loop.run
      → planner.plan                 拆子问题（LLM / 关键词兜底）
      → explorer.investigate × N     每问题一个隔离的 ReAct 循环
            policy → tool → observation（报错即自纠错）
      → hitl.require_approval        发布前人工闸门
      → reporter.compose             汇总 + 沙箱绘图 + 落盘
  → 报告(.md) + 图表(.svg) + 轨迹(.jsonl) + 指标(metrics.json)
```

异步链路：`POST /analyze/async → jobs.submit(202) → _execute → service.analyze → loop.run`，事件落 SQLite(WAL)，SSE 回放+跟随。

## 仓库地图

```text
main.py              CLI 入口
config.py            路径与运行时配置
data/seed.py         标准库生成演示库（固定种子可复现）
runtime/loop.py      编排：规划→探查→HITL→汇总，每步打 span
agents/
  react.py           通用 tool-calling 循环 + LLMPolicy/NativeToolPolicy/ScriptedPolicy
  toolkit.py         工具注册表：list_schema / run_sql / run_python
  planner.py         规划智能体：LLM 出计划，回退关键词
  explorer.py        探查子 agent：上下文隔离 + 降级模板
  reporter.py        汇总：聚合摘要 + 沙箱绘图 + 出报告
skills/loader.py     SKILL.md 渐进加载（overview/trend/category/region 四技能）
tools/
  db.py              只读 SQL + 危险语句拦截
  pyexec.py          沙箱执行 Python
  mcp_servers.py     工具暴露为标准 MCP server（可选）
sandbox/executor.py  可插拔沙箱 process/docker/e2b；demo 自动降级，企业模式强制强隔离
telemetry/otel.py    轨迹(JSONL)+指标(counters/histograms)，可选 OTLP→Jaeger
hitl/gate.py         人在回路闸门
llm/client.py        标准库 urllib，兼容 OpenAI 协议网关（含 tools/tool_calls）
eval/                金标准回归 + 语义错检出与定向重写 + 报告质量评审 + BIRD 外部基准/配对 McNemar + 规划层评测 + 工具协议 A/B + CI 门禁
tests/               pytest 离线单测（67 项）；pyproject.toml 配 ruff/mypy/pytest/coverage
semantics/           指标口径唯一真值源：metrics.json + loader（生成与校验共用）
api/                 FastAPI：同步/异步/SSE/任务/数据接入/前端托管
  deps.py            鉴权依赖：Bearer/API_KEY → Principal，RBAC + SSE ticket + 限流
enterprise/          企业化：settings（双模式 fail-closed）/auth/rbac/audit/redact/quota/ratelimit/retention/cli
storage/             外部化存储：interfaces/factory + SQLite/Postgres、本地/S3 适配器
workers/runner.py    队列 worker（SQLite/Postgres）：原子领取 + 心跳回收 + 横向扩展
web/index.html       零构建前端：SSE 进度 + 指标卡 + 图表 + 报告
```

## 核心数据速览

| 环节 | 指标 | 结果 | 口径 |
| --- | --- | --- | --- |
| 金标准回归 | 通过率 | **36 / 36** | 6 类 × 6，含 6 条留出，按 dims 逐维度比对独立真值（双路校验） |
| 语义错检出 | 24 条变异召回 / 12 条正确查询误报 | **24/24（Wilson 下界 86.2%）、0/12（上界 24.3%）** | 结果不变量判定，与 SQL 写法无关 |
| 定向重写 | 带偏差改对 / 盲改对照 | **19/24 / 6/24** | 诊断交外部，模型只做照定位改；首组 8 条 8/8 vs 3/8 |
| 报告质量 | 规则 rubric（按维度核对） | **均值 5.00 / 5** | 36 份逐份评审，≥4 分 36/36 |
| BIRD 外部基准 | 单轮 / 组合 EX | **41.4% → 51.8%** | 500 题 × 11 真实库；组合 vs 单轮 McNemar p<0.0001，验证器 vs 同批投票 p=0.0054 |
| 语义块显著性 | 配对 McNemar | **p=0.146（未达显著）** | 同模板对照 42.0% → 45.0%，500 题逐题配对 |
| 真实数据案例 | Chinook 端到端复核 | **3/3** | 11 表 / 412 发票；独立参考 SQL + `same_result`；free-query 路径 |
| 规划层评测 | 技能集合 exact（关键词 / LLM / 最小化提示） | **33 / 36 / 40（共 44）** | 金标准 dims + 8 压力题；配对 McNemar 均未达显著（p=0.09–0.55） |
| 工具协议 A/B | 最终数据正确（JSON vs 原生 FC） | **39/40 vs 36/40（p=0.25）** | 40 个非 overview 子任务逐题配对；原生协议合法 226/226，但成本 +74%（$0.0518 → $0.0902），未上线 |
| 工程化门禁 | ruff / mypy / pytest | **0 error / 48 模块 0 error / 67 项、覆盖率 23.38%** | 离线秒级；CI 独立 quality job；omit 包内自测脚本 |
| CI 门禁 | 工具成功率 | ≥ 0.99 | 固定 3 问题负载 |
| CI 门禁 | 单次耗时 p95 | ≤ 20000ms | 墙钟 |
| CI 门禁 | LLM 延迟 / 成本 | ≤ 30s / ≤ $0.10 | 在线实判，离线如实 SKIP |

> 所有数字的完整口径与复现方式见 [评测体系](./07-evaluation.md)。数字来自 `python -m eval.run_eval`、`python -m eval.selfcheck_bench` 与 `python -m eval.gate`，离线可复现（重写层需真实模型，无 Key 时跳过）。
