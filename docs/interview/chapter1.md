# Chapter 1 · 从一句提问到一份报告

> **从一个问题开始：** 用户只说了「近两年营收趋势和各品类占比怎么样」。系统凭什么相信，最后拿到的是一份「真算过」的报告，而不是模型编的一段话？

这一章沿着一次请求的完整生命周期走一遍：规划、探查、汇总，以及贯穿全程的可观测。读完你应该能画出执行图，并说清每一层的取舍。

---

## 1. 入口：为什么先有「编排层」

很多人第一反应是：把问题丢给模型，让它调用工具、写完报告。但这个「让它自己干」的方案，会把「推进流程」这件事藏进模型的自由发挥里——它可能跳过某个维度、可能把中间结果直接当结论、可能永远不喊停。

本项目把「推进流程」抽成一个明确的编排层 `runtime/loop.py` 的 `run`：

```text
run(question):
    schema = 读 live schema                      # 运行时，schema 总是最新的
    plan   = planner.plan(question, schema)      # ① 规划
    for 子问题 in plan:                            # ② 逐个探查
        finding = explorer.investigate(...)
    require_approval("发布报告")                  # ③ 人工闸门
    report = reporter.compose(question, findings) # ④ 汇总
    return report
```

这条主线的价值是**可读、可测、可插拔**：谁负责哪一步一目了然；每个智能体是纯函数，能单测；`on_event` 回调让 CLI 和异步服务复用同一条流水线。

**取舍**：文件多、调用链长。但换来的是「可测试、可替换、可观测」，这对一个要答辩、要回归的项目是值得的。

---

## 2. 规划：把一句话拆成有口径的子问题

`planner.plan` 要产出一个列表：每个元素 `{skill, sub_question}`，且第一个总是「整体概览」。

在线时让模型出 JSON 计划；离线或失败时用关键词规划兜底。但无论哪种来源，**都要过 `normalize`**：

```text
normalize(模型的计划):
    skill 必须在 {overview, revenue-trend, category-breakdown, region-analysis} 内
    没有 overview → 插到最前
    同一 skill 去重
```

为什么不让模型的计划直通？因为模型是不可信的输入源。它可能编一个不存在的 skill、可能漏掉概览、可能把同一维度写两遍。`normalize` 是一道确定性的规整，保证「无论模型多离谱，交给下游的计划都是合法的」。

这里藏着一个设计观：**规划产出的是「有序、可执行、有口径」的子任务**，不是「模型觉得应该分析的东西」。每个子任务都绑定一个技能，而技能里写好了口径与标准 SQL——所以「拆得对」不只靠语言理解，也靠技能把边界钉死。

---

## 3. 探查：一个子问题，一个隔离的循环

每个子问题交给 `explorer.investigate`。它做的第一件事是加载「这个技能」的正文，然后跑一个 ReAct 循环：

```text
investigate(子问题, schema, 技能):
    guide = 技能正文（只有这个技能的）
    if 在线且不是概览:
        res = run_react(LLMPolicy)          # 模型边想边调工具
        if 没拿到有效数据:                    # 模型不行 → 模板兜底
            res = run_react(ScriptedPolicy(模板SQL)); degraded = True
    else:
        res = run_react(ScriptedPolicy(模板SQL))
    return {summary, rows, columns, steps, stopped, degraded}
```

`run_react` 的循环极简：`policy.next → 执行工具 → 观察入 history`，直到 `final` 或 `max_steps=8`。而循环的容错由三个「降级」接管：策略崩溃→`policy_error`、未知工具→错误观察、工具报错→错误观察。

> 一句话：**循环只负责「不崩、把一切都变成观察」，判断交给策略。**

这里值得强调 **探查是隔离的**：子 agent 只拿到自己的子问题 + schema + 自己的技能正文，拿不到别的子问题或别人的中间结果。它返回给主流程的是 `summary`，原始大结果不进入主流程的推理。第 2 章会展开为什么这套隔离能成立。

---

## 4. 汇总：从几条摘要到一份报告

`reporter.compose` 拿到的 `findings` 是「几条摘要 + 有限的表格数据」。它做三件事：

1. **整体概览**：从 overview 的 finding 里取营收、订单数、客单价，做成报告开头；
2. **逐维度**：每个子问题一节，写结论 + 表格（最多 12 行）；
3. **画图**：把数据丢进**沙箱**跑一段标准库 SVG 绘图代码，读 `input.json`、写 `chart.svg`，再收集产物。

为什么画图要走沙箱？因为绘图本质是「执行代码」。把它统一收敛到沙箱这一个出口，主进程就不执行任何不可信代码；顺带用标准库拼 SVG，免掉 matplotlib 依赖，保证开箱即跑。

---

## 5. 贯穿全程：可观测不是事后补的

上面每一步都被 `with span(...)` 包裹。`span` 进入压栈记父节点、退出算耗时写 JSONL——所以**调用树是自动出来的**：

```text
pipeline
├─ planner
├─ explorer (revenue-trend) → tool.run_sql
├─ explorer (category)      → tool.run_sql
├─ explorer (region)        → tool.run_sql
└─ reporter
```

这份轨迹回答「这次为什么慢、错在哪一步」；指标（token/成本/延迟 p95）回答「整体在往哪漂」。第 3 章会讲它们如何零依赖落地，以及如何变成 CI 门禁。

---

## 6. 把这一章串起来

回到开头那个问题：系统凭什么相信报告是「真算过」的？

- **规划**把模糊提问变成有口径的子任务；
- **探查**在隔离上下文里用只读 SQL 真查数据，报错还能自纠错；
- **汇总**只用摘要与有限表格拼报告，绘图进沙箱；
- **可观测**让每一步都留下可还原的轨迹。

这四者叠起来，才是「一份报告」而不是「一段话」。下一章深入其中最容易被追问的一环：**多个子 agent 怎么做到互不干扰、又各自能改错**。

---

**本章涉及的源码：** `runtime/loop.py`、`agents/planner.py`、`agents/explorer.py`、`agents/react.py`、`agents/reporter.py`。
