# 系统架构与请求流

> **本文目标：** 讲清系统的分层、一次请求的完整路径，以及为什么这样分层。代码摘要用伪代码 + 注释呈现，真实实现以文件路径为准。

---

## 一、一句话架构

系统采用 **harness 分层**（类似 strix 的 harness 范式）：把「编排」「智能体」「工具」「执行隔离」拆成不同层，每一层只依赖下一层，横切关注点（可观测、模型、配置）独立成模块。

```text
main.py                    CLI 入口
  └─ runtime/loop.py       运行时主循环：编排 规划 → 探查 → HITL → 汇总
       ├─ agents/          智能体层（无状态函数）
       │    ├─ planner.py      规划：问题 → 有序子问题 + 技能
       │    ├─ explorer.py     探查子 agent：每个子问题一个 tool-calling 循环
       │    ├─ reporter.py     汇总：聚合摘要 + 沙箱绘图 + 出报告
       │    ├─ react.py        通用 ReAct 循环 + 策略
       │    └─ toolkit.py      工具注册表
       ├─ tools/           工具层（纯函数，返回 {ok,...}）
       │    ├─ db.py           只读 SQL + 危险语句拦截
       │    ├─ pyexec.py       沙箱执行 Python
       │    └─ mcp_servers.py  把工具暴露为 MCP server（可选）
       └─ sandbox/         执行隔离层
            └─ executor.py      process / docker / e2b 可插拔后端

横切：config.py（路径）、llm/client.py（模型）、telemetry/otel.py（可观测）
技能：skills/loader.py + 各技能的 SKILL.md（渐进加载）
语义：semantics/metrics.json + loader.py（指标口径唯一真值源）
```

请求路径可以记成一条线：

```text
CLI / HTTP
  → runtime.loop.run
      → semantics.truth_context        取口径基准（总量 / 跨度）
      → planner.plan                 拆子问题（注入口径块）
      → for 每个子问题: explorer.investigate
              → react.run_react       loop( policy → tool → observation )
              → verify.check         结果断言失败 → 定向重写 → 复查 → 模板兜底
      → hitl.require_approval        发布前确认
      → reporter.compose             汇总 + 沙箱绘图 + 落盘
  → 报告(.md) + 图表(.svg) + 轨迹(.jsonl) + 指标(metrics.json)
```

---

## 二、分层如何对应到文件

| 层 | 职责 | 代表文件 | 关键约束 |
| --- | --- | --- | --- |
| 入口 | 解析参数、装配依赖 | `main.py` | 不做业务逻辑 |
| 编排 | 串起一次分析的生命周期 | `runtime/loop.py` | 只编排，不含具体算法 |
| 语义 | 指标口径、维度、join 规则、枚举值 | `semantics/` | 生成与校验共用同一份定义 |
| 智能体 | 规划 / 探查 / 汇总 | `agents/` | 无状态函数，便于单测 |
| 工具 | 实际「做事」：查库、跑代码 | `tools/` | 统一返回 `{ok,...}` |
| 隔离 | 执行不可信代码 | `sandbox/` | 可插拔；demo 自动降级，企业模式 fail-closed |
| 横切 | 模型、配置、可观测 | `llm/`、`config.py`、`telemetry/` | 不反向依赖业务层 |

### 为什么单独有「语义层」

自然语言问「营收」，模型可以理解成含税/不含税、含退款/不含退款、本月/全量。这些歧义不解决，模型写得再通顺也是错的——**准确率的主要来源是把自由度收窄，而不是让模型更聪明**。

`semantics/metrics.json` 把三件事写死：

1. **指标定义**：`营收 = SUM(orders.amount) WHERE status='completed'`，同义词、单位、是否可加
2. **维度与 join**：品类必须走 `orders → order_items → products` 且用明细金额，否则一对多会按行数翻倍
3. **时间窗**：默认全量，明确禁止自行加日期下界或 LIMIT 截断

同一份定义有两个消费者：`prompt_block()` 注入提示词约束生成，`truth_context()` 提供总量与跨度供结果断言使用。**生成与校验不共用一份定义，就一定会漂移。**

企业落地时这一层通常由数据团队用 YAML/LookML 维护，本项目用 JSON 保持零依赖。

---

## 三、一次请求的完整路径

主循环在 `runtime/loop.py`，伪代码如下：

```python
# runtime/loop.py（伪代码）
def run(question, llm, auto_approve, on_event, tenant_id="demo"):
    with span("pipeline", question=question, tenant_id=tenant_id):  # 顶层 span，父子链的根
        schema = dataset_store.schema_summary(tenant_id)           # 按租户可见的精简表结构

        with span("planner"):
            plan = planner.plan(question, schema, llm)  # LLM 出计划；失败回退关键词
        emit({"type": "planned", ...})                  # 进度事件（供 SSE 用）

        def investigate(p):                             # 每个子问题一个独立上下文
            with span("explorer", skill=p.skill):
                skill = loader.load(p.skill)            # 渐进加载：用到才读正文
                try:
                    return explorer.investigate(p, schema, skill, llm, tenant_id=tenant_id)
                except Exception as e:
                    return degraded_empty(p, e)         # 单点失败隔离：降级为空结论

        workers = min(4, len(plan))                     # 默认 4 路；EXPLORER_CONCURRENCY=1 退化串行
        ctxs = [contextvars.copy_context() for _ in plan]   # 每任务一份上下文：trace 一致、span 栈隔离
        with ThreadPoolExecutor(max_workers=workers) as ex:
            findings = [f.result() for f in
                        [ex.submit(c.run, investigate, p) for c, p in zip(ctxs, plan)]]

        require_approval("发布分析报告", auto=auto_approve)   # HITL 闸门：拒绝即中断
        with span("reporter"):
            result = reporter.compose(question, findings, llm)  # 汇总 + 绘图 + 落盘
        return result
```

这段编排有三个刻意的设计，逐条说明。

### 3.1 为什么「编排」单独成层

如果让 `explorer` 自己在结束时直接写报告，或让 `planner` 直接调用 `reporter`，那么「谁负责推进流程」就会散落在多个智能体里，改一处流程要动多处。

把编排集中到 `loop.run` 后，流程变成一条可读的主线：**规划 → 并行探查 → 确认 → 汇总**。每个智能体只回答「我这一步产出什么」，不关心上下游是谁。

### 3.2 为什么每个子问题单独 `try/except`

```python
try:
    f = explorer.investigate(p, schema, skill, llm)
except Exception as e:
    f = {"rows": [], "summary": f"探查失败：{e}", "degraded": True, ...}
```

一个子问题失败（比如模型超时、SQL 彻底跑不通），不应该让整份报告作废。降级为空结论后，其它维度照常出结果，报告里这一节标注「本维度未取得数据」。这是**故障隔离**在编排层的体现。

### 3.3 为什么进度事件用回调而不是直接推

`run(..., on_event=None)` 接收一个回调，默认是 no-op。CLI 不需要它，异步任务系统则传入「把事件写进 SQLite」的回调。这样同一套流水线，既能跑 CLI（不产生事件开销），又能被 SSE 订阅（每个阶段推一条事件），**流水线本身不需要知道自己在被谁观察**。

---

## 四、横切关注点

### 4.1 可观测

每个阶段用 `with span(name)` 包裹，`span` 是 `telemetry/otel.py` 提供的上下文管理器：进入时压入线程私有栈记录父节点（并行探查时互不串链），退出时算出耗时、写一行 JSONL，并顺带更新指标直方图。所以**调用树是自动出来的**，不需要在每个函数里手写埋点。

### 4.2 模型

`llm/client.py` 是一个只依赖 `urllib` 的轻量客户端，兼容任何 OpenAI 协议网关（DeepSeek / Qwen / OpenAI）。它的关键取舍是**失败不抛异常给上层**：只对限流/5xx/网络错误退避重试，鉴权与参数类 4xx 直接失败；`chat()` 把最终异常收成 `None`，由调用方决定降级（配额超限 `QuotaExceeded` 例外，向上抛）。

### 4.3 配置

`config.py` 只放三类东西：数据库路径、报告目录、任务库路径，外加一个「演示库不存在则本地生成」的 `ensure_db()`。刻意保持极小，避免配置散落。

---

## 五、数据从哪来、结果去哪

| 产物 | 位置 | 现状说明 |
| --- | --- | --- |
| 演示数据库 | `data/analytics.db` | 标准库生成，固定种子，可复现 |
| 分析报告 | `reports/report_*.md` | Markdown，含表格与图表引用 |
| 图表 | `reports/report_*_*.svg` | 沙箱内用标准库拼 SVG，不依赖 matplotlib |
| 轨迹 | `telemetry/traces/spans_*.jsonl` | 每 span 一行，含 `parent_id` 可还原调用树 |
| 指标 | `telemetry/metrics.json` | 计数器 + 直方图（含 p50/p95） |
| 任务与事件 | `data/jobs.db` | SQLite(WAL)，异步任务的运行历史；企业模式切 Postgres |
| 租户/身份/审计 | `data/app.db` | 用户、Token、审计、配额；企业模式同库或外置 |
| 对象存储 | 本地 `reports/` | demo 落本地；企业模式走 S3 适配器 |

---

## 六、取舍：为什么不用一个「大函数」

一个自然的反问是：这套流程用一个函数从头写到尾不行吗？

可以跑通，但会失去三样东西：

- **可单测**：现在 `planner.plan`、`react.run_react`、`explorer.investigate` 都是纯函数，输入确定则输出确定，CI 里能逐个自测。
- **可替换**：策略（LLM / 脚本化）与工具执行解耦，离线能跑同一套循环，这是「离线可复现」的前提。
- **可观测**：阶段边界就是 span 边界，调用树天然分层。

代价是文件变多、调用链变长。本项目的取舍是：**为「可测试、可替换、可观测」接受这点结构成本**，因为它服务的是「工程化 + 可答辩」，而不是「最快跑通」。

---

## 七、与其它章节的关系

- 智能体内部的循环与自纠错，见 [Agent 循环与策略](./03-agent-loop.md)。
- 工具与沙箱的细节，见 [工具与沙箱](./04-tools-and-sandbox.md)。
- 容错与 HITL，见 [可靠性](./05-reliability.md)。
- 异步任务与队列，见 [生产化](./08-production.md)。

**源码入口：** `main.py` → `runtime/loop.py` → `agents/`、`tools/`、`sandbox/`。
