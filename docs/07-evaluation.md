# 评测体系与 CI 门禁

> **本文目标：** 讲清项目如何证明「它确实在按预期工作」，以及如何防止性能与成本悄悄回退。这是把「Demo」和「可答辩的工程」区分开的关键一章。

评测分成两层：**离线评测**回答「做得对不对」，**CI 门禁**回答「有没有变差」。

---

## 一、全景：三件套 + 一道门禁

`python -m eval.run_eval` 一次跑三件事，`python -m eval.gate` 是单独的性能/成本门禁：

| 组件 | 问题 | 文件 |
| --- | --- | --- |
| ① 金标准回归 | 结果对不对 | `eval/run_eval.py`、`eval/truths.py`、`eval/golden.json`、`scripts/record_golden.py` |
| ② 自纠错消融 | 自纠错到底带来多少提升 | `eval/repair_bench.py` |
| ③ 报告质量评审 | 报告好不好 | `eval/judge.py` |
| ④ CI 量化门禁 | 有没有变慢/变贵/变不稳 | `eval/gate.py` |

---

## 二、金标准回归：和真值对齐

### 2.1 真值从哪来：每题独立 + 双路交叉校验

v1 的坑：36 题共用一条「母 SQL」，只校验总营收/订单数/关键词——出题的 SQL 和判卷的 SQL 同源，品类/趋势题其实没被逐值核对。v2 改成**按问题声明的 dims 逐维度独立算真值**（`eval/truths.py`）：

```python
# eval/truths.py（伪代码）
# 每个维度用「SQL 聚合」和「Python 明细重聚合」两路各算一遍，不一致直接抛错
months_sql = query("SELECT strftime('%Y-%m', order_date) m, SUM(amount) ... GROUP BY m")
months_py  = group_by_month(raw_rows)                 # 独立实现
assert months_sql == months_py                        # 双路交叉校验
# 交叉维度再对一次账：品类合计 == 区域合计 == 概览营收
```

一句话：真值不只独立于被测系统，也独立于「出题的那条 SQL」。

### 2.2 逐条比对：按 dims 核对

`golden.json` v2 给每条问题声明 dims（如 `["overview","revenue-trend","category-breakdown"]`），评测按维度断言：

```python
# eval/run_eval.py -> check_item（伪代码）
for dim in item.dims:
    overview          → metrics 的营收 / 订单数 / 客单价 与真值一致
    revenue-trend     → 24 个月集合相等、逐月金额一致、峰值月一致、合计 = 总营收
    category-breakdown→ 品类集合相等、逐品类金额一致、首位品类一致
    region-analysis   → 区域集合相等、逐区域金额一致、首位区域一致
expect_keywords 仍保留（检查报告措辞与结构）
```

失败归因精确到「维度:原因」（如 `revenue-trend:峰值月份不一致`）。**v2 首次运行只过 20/36**：一处是我的峰值取行 bug，一处是口语「哪个地方卖得好」没映射到区域维度（`planner` 关键词缺「地方」）——修复后 **36/36（dev 30/30，holdout 6/6）**。这正是 v1 漏掉的：v1 的断言根本不检查区域维度。

### 2.3 真实模型录制回放

`scripts/record_golden.py --llm` 用真实模型跑 36 题，把计划、结论、SQL、报告落盘到 `eval/recordings/llm.json`；`python -m eval.run_eval --replay` 只回放录制结果、不再执行流水线。离线 CI 用 `scripted.json`（离线策略录制）保证可复现；**对外数字必须来自 `llm.json`**。没有 Key 时录制脚本显式报错，不伪造模型结果。

---

## 三、自纠错消融：量化「读错重试」的价值

这是本项目最能体现工程量的数字。它要回答：**自纠错到底值多少个百分点？**

### 3.1 故障注入用例

`eval/repair_bench.py` 构造 37 个用例，每个用例给出「按顺序尝试的若干条 SQL」——前面故意写错，最后一条正确。用例按 8 类故障组织：列（5）、表（3）、语法（12）、语义（3）、安全拦截（5）、一次即对对照（3）、多步修正（3）、不可修复终止（3）：

```python
_CASES = [
    {"name": "列名写错", "kind": "column",
     "attempts": ["SELECT no_col FROM orders", "...正确的..."]},
    {"name": "表名写错", "kind": "table",
     "attempts": ["SELECT ... FROM orderz", "...正确的..."]},
    {"name": "引号未闭合", "kind": "syntax",
     "attempts": ["...status='completed", "...status='completed'"]},
    {"name": "缺 JOIN", "kind": "semantics",
     "attempts": ["缺 JOIN 的 SQL", "...补上 JOIN..."]},
    {"name": "危险写操作", "kind": "safety",
     "attempts": ["DELETE FROM orders", "...只读查询..."]},
    {"name": "一次即对", "kind": "control",
     "attempts": ["SELECT COUNT(*) FROM orders"]},
    {"name": "多步四步修正", "kind": "multi",
     "attempts": ["错", "错", "错", "...正确的..."]},
    {"name": "始终错误", "kind": "termination",
     "attempts": ["SELECT x FROM nope1", "SELECT y FROM nope2"]},
    # ……其余 29 个用例同理，按类型分布见输出
]
```

输出会按 `kind` 汇总每类的单步/自纠错通过数，方便定位哪类错误最依赖重试。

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
| 单步不重试 | **8.1%**（3/37） | 只有 3 个对照用例（一次即对）通过 |
| 自纠错 | **91.9%**（34/37） | 除 3 个「始终错误」外全部修复 |
| 提升 | **+83.8pt** | 平均 **2.0 步**修复 |

「平均 2.0 步」是所有**成功修复**用例的平均步数（3 个对照 1 步、3 个多步修正 3/4/3 步、其余 28 个 2 步），不是所有用例。

> **口径务必带上**：这是「37 个故障注入用例」上的任务完成率，对比「单步不重试」，不是线上成功率，也不是准确率。

---

## 四、报告质量评审：LLM 裁判 + 规则兜底

`eval/judge.py` 的 `judge_report` 在**在线时**用 LLM-as-judge，**离线时**用规则兜底。

### 4.1 在线：三维打分

裁判 prompt 要求模型从三个维度给 1–5 分：`faithfulness`（有无数据支撑、不杜撰）、`completeness`（是否覆盖问题维度）、`clarity`（结构清晰度），并输出 JSON。

`eval/run_eval.py` 在在线模式把 `llm` **逐份**传给 `judge_report`，输出里「LLM 评审」单独成榜；`--replay` 离线回放则强制规则 rubric，不把录制结果与实时裁判混为一个口径。`eval/selftest_suite.py` 用打桩验证了「在线传入 LLM / 回放传入 None」以及两个分榜的隔离。

### 4.2 离线：规则 rubric，分数是扣出来的

```python
# eval/judge.py -> _rule_judge（伪代码）
for dim in item.dims:                     # 逐维度核对，不再只看总营收
    fidelity += 该维度数据与独立真值一致
raw = 1 + 4*(0.55*fidelity + 0.30*coverage + 0.15*structure)
score = clamp(round(raw), 1, 5)
score = min(score, 4) if fidelity < 1 else score   # 任一维度数据不符 → 最高 4
score = min(score, 3) if coverage  < 1 else score   # 缺维度 → 最高 3
```

全对才给 5 分；少维度最多 3 分。`eval/selftest_suite.py` 用三组合成报告验证了单调性（全对 5 / 数据错 ≤4 / 缺维度 ≤3），分数不再是模板必送的。

裁判上下文只放**问题涉及的维度**真值（`_truth_line`）：问品类的报告不会因为「没写区域」被判不完整——否则单维度问题会被系统性压低。

### 4.3 在线实测：两个口径的差距是真实的

同一套 36 条金标准，两种模式跑出来的分数差很多，这本身就是结论：

| 口径 | 均值 | ≥4 分 | 说明 |
| --- | --- | --- | --- |
| 离线规则 rubric（`--replay`） | **5.00/5** | 36/36 | 按维度核对真值，全对即 5 分，机制性满分 |
| 在线 LLM-as-judge（DeepSeek） | **4.42~4.44/5** | 36/36 | 逐份评审，会挑「没算同比环比」「峰值月没点名」这类软质量问题 |

**首次实测（未修口径前）只有 3.47/5、≥4 分 19/36**，差距不是裁判苛刻，而是暴露了三个真 bug：

1. 趋势 SQL 被模型擅自加 `order_date >= '2025-09-01'`，24 个月查成 4 个月 → `agents/explorer.py` 加了覆盖率校验（按问题年份区间算预期月份数，不看 SQL 写法）；
2. 区域 SQL 漏 `status='completed'`，把退款单算进营收（106.8 万 vs 真值 88.5 万）→ 加了口径校验，缺过滤就用技能模板重查；
3. 报告表格硬截断 `rows[:12]`，结论写到 2025-12 而表格停在 2024-12 → 裁判判为「无数据支撑的杜撰」，忠实度 5 降到 3。

修完后金标准从 28/36 回到 36/36，裁判分 3.47 → 4.44。**这就是在线评测的价值：离线 rubric 全绿的时候，真实模型仍然在犯可复现的错。**

可复现性：`LLM_TEMPERATURE=0` 下连续两跑金标准均为 36/36，裁判分 4.44 / 4.42（裁判自身有 ±0.1 抖动）。不设温度时同一份代码跑出过 34/36、36/36 两种结果，所以**评测必须固定温度**。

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

### 5.3 在线实测（2026-12-04，DeepSeek）

同一套代码接真实模型后，四项门禁全部转为实判。以下是本机单次运行结果，口径写在数字旁边：

| 项目 | 实测 | 口径 |
| --- | --- | --- |
| LLM 延迟抽样 | 均值 660ms / 中位 599ms / p95 864ms | `latency_bench`，50 次真实调用，端到端墙钟含重试 |
| 工具成功率 | 1.000 | `gate`，3 问题固定负载，16 次工具调用（14 SQL + 2 Python） |
| 整条链路 p95 | 12.8s（均值 8.3s） | `gate`，3 个问题的 pipeline 墙钟 |
| LLM 延迟 p95 | 3.5s | `gate`，19 次调用 |
| 成本 | 记 0（未配单价） | 实测 15.8k 输入 / 4.0k 输出 token；配 `LLM_PRICE_*` 后按 token 换算 |

> 诚实边界：延迟受本机网络与模型服务波动影响；门禁负载只有 3 个问题，用途是**防回退**而非压测。成本记 0 不是「免费」，而是**单价未配置就不编单价**——token 用量已如实记录，可按实际单价换算。

---

## 六、数字速查表

| 指标 | 数值 | 口径 | 来源 |
| --- | --- | --- | --- |
| 金标准回归 | 36/36 | 36 条金标准，按 dims 逐维度比对独立真值（双路交叉校验） | `run_eval` |
| 自纠错消融 | 8.1% → 91.9% | 37 个故障注入用例，单步 vs 重试 | `repair_bench` |
| 平均修复步数 | 2.0 步 | 成功修复用例平均步数 | `repair_bench` |
| 报告质量 | 均值 5.00/5 | 36 份报告离线规则 rubric（按维度核对），≥4 分 36/36 | `judge` |
| 工具成功率门禁 | ≥ 0.99 | 固定 3 问题负载 | `gate` |
| 单次耗时 p95 | ≤ 20000ms | 墙钟 | `gate` |
| LLM 延迟 p95 | ≤ 30000ms | 仅在线实判，离线 SKIP | `gate` |
| 总成本 | ≤ $0.10 | 仅在线实判，离线 SKIP | `gate` |

> **贯穿全文的诚实**：评测集规模仍然有限（36 条金标准含 6 条留出、37 个故障用例、3 个门禁负载）。它们的用途是**回归与对照**，不是宣称线上大盘。凡是被追问，都先报口径，再报数字。

---

## 七、反例与练习

**反例。** 假设门禁在离线时「拿 0ms 的 LLM 延迟当达标」。看起来永远绿，但一旦接上真实模型、延迟飙升，门禁根本发现不了——因为这个断言从来没真正测过东西。如实 SKIP 反而暴露了「这一项没被验证」的事实，促使你在有 Key 的 CI 里补上实判。

**练习一：收紧阈值看失败。** `GATE_RUN_P95_MS=1; python -m eval.gate`，确认它以退出码 1 失败——这正是 CI 会拦下回退的方式。

**练习二：解释消融数字。** 不看本章，自己用 `repair_bench` 的 37 个用例推一遍：为什么基线是 3/37，为什么修复是 34/37，为什么平均是 2.0 步。

---

**本篇涉及的源码：** `eval/run_eval.py`、`eval/repair_bench.py`、`eval/judge.py`、`eval/gate.py`、`eval/golden.json`、`eval/selftest_gate.py`、`eval/selftest_suite.py`、`eval/latency_bench.py`。
