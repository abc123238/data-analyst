# 评测体系与 CI 门禁

> **本文目标：** 讲清项目如何证明「它确实在按预期工作」，以及如何防止性能与成本悄悄回退。这是把「Demo」和「可答辩的工程」区分开的关键一章。

评测分成两层：**离线评测**回答「做得对不对」，**CI 门禁**回答「有没有变差」。

---

## 一、全景：三件套 + 一道门禁

`python -m eval.run_eval` 一次跑三件事，`python -m eval.gate` 是单独的性能/成本门禁：

| 组件 | 问题 | 文件 |
| --- | --- | --- |
| ① 金标准回归 | 结果对不对 | `eval/run_eval.py`、`eval/golden.json` |
| ② 自纠错消融 | 自纠错到底带来多少提升 | `eval/repair_bench.py` |
| ③ 报告质量评审 | 报告好不好 | `eval/judge.py` |
| ④ CI 量化门禁 | 有没有变慢/变贵/变不稳 | `eval/gate.py` |

---

## 二、金标准回归：和真值对齐

### 2.1 真值从哪来

评测不信任报告里的数字，而是先用**直连 SQL** 算一份真值：

```python
# eval/run_eval.py -> _truth（伪代码）
def truth():
    return db.query("SELECT COUNT(*) AS n, ROUND(SUM(amount),2) AS revenue "
                    "FROM orders WHERE status='completed'").rows[0]
```

### 2.2 逐条比对

金标准问题集 `golden.json` 有 12 条，每条带 `expect_keywords`。对每条跑一次完整流水线，做三项断言：

```python
# eval/run_eval.py -> _run_golden（伪代码）
truth = truth()
for item in golden:                                  # 12 条
    res = loop.run(item.q, auto_approve=True)
    ok_revenue = abs(res.metrics.total_revenue - truth.revenue) < 1.0   # 营收一致
    ok_orders  = res.metrics.order_count == truth.n                     # 订单数一致
    ok_kw      = all(k in res.markdown for k in item.expect_keywords)   # 关键词出现
    passed += (ok_revenue and ok_orders and ok_kw)
```

三项合起来，既检查了「数字对不对」，也检查了「报告有没有讲到关键内容」。

**实测：12/12。**

---

## 三、自纠错消融：量化「读错重试」的价值

这是本项目最能体现工程量的数字。它要回答：**自纠错到底值多少个百分点？**

### 3.1 故障注入用例

`eval/repair_bench.py` 构造 16 个用例，每个用例给出「按顺序尝试的若干条 SQL」——前面故意写错，最后一条正确：

```python
_CASES = [
    {"name": "列名写错",   "attempts": ["SELECT no_col FROM orders", "...正确的..."]},
    {"name": "表名写错",   "attempts": ["SELECT ... FROM orderz",   "...正确的..."]},
    {"name": "危险写操作", "attempts": ["DELETE FROM orders",        "...正确的..."]},
    {"name": "聚合函数拼错","attempts": ["SELECT SUMM(amount) ...",  "...正确的..."]},
    {"name": "一次即对",   "attempts": ["SELECT COUNT(*) FROM orders"]},          # 对照
    {"name": "多步修正",   "attempts": ["错", "还是错", "...正确的..."]},
    {"name": "始终错误",   "attempts": ["SELECT x FROM nope1", "SELECT y FROM nope2"]},  # 测终止
    {"name": "缺 JOIN",    "attempts": ["缺 JOIN 的 SQL", "...补上 JOIN..." ]},
    {"name": "引号未闭合", "attempts": ["...status='completed", "...status='completed'"]},
    {"name": "列不存在",   "attempts": ["SELECT no_such_col ...", "...正确的..."]},
    {"name": "函数缺参",   "attempts": ["SELECT substr() ...", "...补全参数..."]},
    {"name": "括号不匹配", "attempts": ["SELECT SUM(amount FROM orders", "...补括号..."]},
    {"name": "表别名错",   "attempts": ["SELECT o.amount FROM order o", "...order_s"]},
    {"name": "GROUP BY 失败","attempts": ["... GROUP BY", "... GROUP BY category"]},
    {"name": "子查询列错", "attempts": ["SELECT * FROM (SELECT badcol ...)", "...正确的..."]},
    {"name": "多步四步修正","attempts": ["错", "错", "错", "...正确的..."]},
]
```

### 3.2 对照实验只差一个 `max_steps`

关键的公平性在于：两种策略用**同一个循环、同一份策略**（`_AttemptsPolicy` 按顺序吐 attempts），唯一的差别是给了几多步：

```python
# eval/repair_bench.py -> run_bench（伪代码）
for case in cases:
    # 基线：只允许 1 步 —— 等同「一次生成、不重试」
    b = run_react(case, tools, AttemptsPolicy(case.attempts), max_steps=1)
    # 自纠错：允许读到错误继续 —— 步数放够
    r = run_react(case, tools, AttemptsPolicy(case.attempts), max_steps=len(case.attempts)+1)

    ok = last_run_sql(obs).ok and row_count > 0      # 判定：最后一次 run_sql 成功且有数据
```

### 3.3 结果与口径

| 策略 | 成功率 | 含义 |
| --- | --- | --- |
| 单步不重试 | **6.2%**（1/16） | 只有「一次即对」那条能过 |
| 自纠错 | **93.8%**（15/16） | 除「始终错误」外全部修复 |
| 提升 | **+87.5pt** | 平均 **2.1 步**修复 |

「平均 2.1 步」是所有**成功修复**用例的平均步数（含「一次即对」1 步、「多步修正」3 步、「多步四步修正」4 步，其余 2 步），不是所有用例。

> **口径务必带上**：这是「16 个故障注入用例」上的任务完成率，对比「单步不重试」，不是线上成功率，也不是准确率。

---

## 四、报告质量评审：LLM 裁判 + 规则兜底

`eval/judge.py` 的 `judge_report` 在**在线时**用 LLM-as-judge，**离线时**用规则兜底。

### 4.1 在线：三维打分

裁判 prompt 要求模型从三个维度给 1–5 分：`faithfulness`（有无数据支撑、不杜撰）、`completeness`（是否覆盖问题维度）、`clarity`（结构清晰度），并输出 JSON。

### 4.2 离线：规则把结构信号映射成分数

```python
# eval/judge.py -> _rule_judge（伪代码）
score = 0
if metrics.total_revenue and metrics.order_count:  score += 2   # 含核心指标
if charts:                                          score += 1   # 含图表
if "整体概览" in md and "结论" in md:               score += 1   # 有结构
if abs(total_revenue - truth) < 1.0:                score += 1   # 营收与真值一致
return clamp(score, 1, 5)
```

满分 5，来自「核心指标 +2、图表 +1、结构 +1、与真值一致 +1」。

**实测：5/5（rule 模式）。** 写简历时必须注明是规则兜底，不能写成「LLM 裁判 5/5」。

---

## 五、CI 量化门禁：防回退

`eval/gate.py` 跑一组**固定工作负载**（3 个典型问题），对四项指标按阈值断言，任一超标就**非零退出**，CI 直接变红。

```python
# eval/gate.py（伪代码）
THRESHOLDS = {
    "tool_min": 0.99,      # 工具成功率 ≥ 0.99
    "run_p95": 20000,      # 单次耗时 p95 ≤ 20000ms
    "llm_p95": 30000,      # LLM 延迟 p95 ≤ 30000ms
    "cost_max": 0.10,      # 总成本 ≤ $0.10
}   # 均可用环境变量覆盖

def evaluate(metrics, th):                  # 纯函数，便于单测
    checks = []
    add("工具成功率", ...)                    # 照常判定
    add("单次耗时 p95", ...)                  # 照常判定（墙钟）
    if metrics.llm_calls > 0:               # 有真实 LLM 调用才判
        add("LLM 延迟 p95", ...); add("总成本", ...)
    else:                                    # 离线没有真实调用 → 如实 SKIP
        skip("LLM 延迟 p95", "离线模式，无真实 LLM 调用")
        skip("总成本", "离线模式，成本为 0")
    return checks
```

### 5.1 最重要的一条：离线如实 SKIP

离线模式没有真实 LLM 调用，所以延迟和成本无从测量。系统**如实标 SKIP，绝不伪造一个好看的数**。工具成功率与墙钟耗时在任何模式下都能确定性判定，照常门禁。

> 「测不到就说测不到」，比「编一个达标数字」更工程。这也是这套门禁可信的前提。

### 5.2 门禁逻辑本身也被测试

`evaluate()` 抽成纯函数，`eval/selftest_gate.py` 用合成指标覆盖五类分支：离线全健康、工具成功率低、耗时超阈、在线高延迟/高成本、在线全达标。**门禁不是黑盒，它的每个分支都有单测。**

---

## 六、数字速查表

| 指标 | 数值 | 口径 | 来源 |
| --- | --- | --- | --- |
| 金标准回归 | 12/12 | 12 条金标准，比对营收/订单数/关键词 | `run_eval` |
| 自纠错消融 | 6.2% → 93.8% | 16 个故障注入用例，单步 vs 重试 | `repair_bench` |
| 平均修复步数 | 2.1 步 | 成功修复用例平均步数 | `repair_bench` |
| 报告质量 | 5/5 | 离线规则兜底评分 | `judge` |
| 工具成功率门禁 | ≥ 0.99 | 固定 3 问题负载 | `gate` |
| 单次耗时 p95 | ≤ 20000ms | 墙钟 | `gate` |
| LLM 延迟 p95 | ≤ 30000ms | 仅在线实判，离线 SKIP | `gate` |
| 总成本 | ≤ $0.10 | 仅在线实判，离线 SKIP | `gate` |

> **贯穿全文的诚实**：所有评测集规模都很小（12 条、16 个、3 个问题）。它们的用途是**回归与对照**，不是宣称线上大盘。凡是被追问，都先报口径，再报数字。

---

## 七、反例与练习

**反例。** 假设门禁在离线时「拿 0ms 的 LLM 延迟当达标」。看起来永远绿，但一旦接上真实模型、延迟飙升，门禁根本发现不了——因为这个断言从来没真正测过东西。如实 SKIP 反而暴露了「这一项没被验证」的事实，促使你在有 Key 的 CI 里补上实判。

**练习一：收紧阈值看失败。** `GATE_RUN_P95_MS=1; python -m eval.gate`，确认它以退出码 1 失败——这正是 CI 会拦下回退的方式。

**练习二：解释消融数字。** 不看本章，自己用 `repair_bench` 的 16 个用例推一遍：为什么基线是 1/16，为什么修复是 15/16，为什么平均是 2.1 步。

---

**本篇涉及的源码：** `eval/run_eval.py`、`eval/repair_bench.py`、`eval/judge.py`、`eval/gate.py`、`eval/golden.json`、`eval/selftest_gate.py`。
