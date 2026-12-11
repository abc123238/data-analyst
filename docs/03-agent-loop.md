# Agent 循环、规划与自纠错

> **本文目标：** 讲清系统里「智能体」到底怎么干活：ReAct 循环如何运转，策略如何与工具解耦，规划器如何拆题，探查子 agent 如何做到上下文隔离，SQL 报错后如何自纠错。代码摘要用伪代码 + 注释。

本章只讲一条主线：**一个子问题，如何被一个隔离的智能体，用「想 → 做 → 看」的循环解决掉。**

---

## 一、ReAct 循环：想一步、做一步、看一步

智能体的基本单元是一个循环。它不要求模型一次性给出最终答案，而是让模型每一步只做一个决定：

1. **想**：根据当前任务与历史，决定下一步做什么；
2. **做**：如果决定调用工具，就执行这个工具；
3. **看**：把工具结果作为一条观察记录下来，进入下一轮；
4. **收**：如果模型判断数据够了，就输出 final，循环结束。

`agents/react.py` 的 `run_react` 就是这个循环的实现，伪代码如下：

```python
# agents/react.py -> run_react（伪代码）
def run_react(task, tools, policy, max_steps=8):
    history = []
    for step in range(1, max_steps + 1):
        try:
            action = policy.next(task, history)          # 想：交给策略决定
        except Exception:
            return {"stopped": "policy_error", ...}       # 策略崩溃 → 降级收尾，不崩整体

        name = action["action"]
        if name == "final":                               # 收：模型认为够了
            return {"final": action["input"], "stopped": "final", ...}

        fn = tools.get(name)                              # 做：查工具注册表
        if fn is None:
            obs = {"ok": False, "error": f"未知工具：{name}"}
        else:
            try:
                obs = fn(**action.get("input", {}))       # 执行工具
            except Exception as e:
                obs = {"ok": False, "error": str(e)}      # 工具报错 → 变成观察，不抛出
        history.append({"step": step, "action": action, "observation": obs})  # 看：回灌历史
    return {"stopped": "max_steps", ...}
```

这段循环有三处容错，值得单独说：

- **策略崩溃**：`policy.next` 抛异常，循环直接返回 `policy_error`，而不是让异常冒泡。
- **未知工具**：模型编了不存在的工具名，变成一条 `ok=False` 的观察，模型下一轮能看到并修正。
- **工具报错**：工具内部抛异常，同样变成观察回灌，循环继续。

> 这三种情况合起来说明一件事：**循环本身的职责是「不崩」，把失败变成可观察的输入，而不是替模型做判断。**

---

## 二、策略解耦：同一套循环，两种大脑

循环不关心「谁来想」。「想」这部分被抽象成一个 `policy` 对象，只要求实现一个 `next(task, history) -> action` 方法。于是同一套循环可以配不同的大脑：

| 策略 | 场景 | 行为 |
| --- | --- | --- |
| `LLMPolicy` | 在线 | 把任务、schema、技能指引、历史打包成对话，让模型输出下一步 JSON |
| `ScriptedPolicy` | 离线 / 降级 | 按技能模板，第一步发一条既定 SQL，之后收尾 |

### 2.1 LLMPolicy：让模型边想边调

```python
# agents/react.py -> LLMPolicy.next（伪代码）
def next(self, task, history):
    msgs = [system_prompt]                    # 规定：只读 SQL、报错要改、够了就 final
    ctx = f"任务：{task}\n表结构：{schema}\n技能指引：{guide}"
    for h in history:                         # 把每一轮的动作与观察拼回对话
        msgs += [assistant(json(h.action)), user("观察：" + json(shrink(h.observation)))]
    msgs += [user("请输出下一步动作的 JSON")]
    text = self.llm.chat_multi(msgs)
    action = extract_json(text) or None       # 容忍模型在 JSON 前后多说废话
    return action if valid(action) else {"action": "final", "input": {"answer": text or ""}}
```

两个细节：

- **观察要瘦身再回灌。** 回灌前会过一层 `_shrink`，把 `rows` 截断到前 20 行并加一句「仅显示前 N 行」；`run_python` 的 `stdout/stderr` 超过 4000 字符同样截断并注明原长。否则一条 500 行的查询结果或十几万行打印日志会直接撑爆上下文。
- **解析要容忍噪声。** `extract_json` 用 `json.JSONDecoder().raw_decode`，从每个 `{`/`[` 起点试解析，抽出第一个完整的 JSON 对象或数组；字符串里出现括号也不会截错，前后多说的话不影响解析。

### 2.2 ScriptedPolicy：离线可复现

```python
# agents/react.py -> ScriptedPolicy.next（伪代码）
def next(self, task, history):
    if not history:                            # 第一步：执行技能自带的模板 SQL
        return {"action": "run_sql", "input": {"sql": self.sql}}
    return {"action": "final", "input": {"answer": "ok"}}   # 拿到数据就收
```

离线没有大模型，但循环、工具、观察、指标这些**都应该照常跑**——因为评测要复现，CI 要跑。`ScriptedPolicy` 让「没有模型」和「有模型」走的是同一套循环骨架，区别只在「谁来做决定」。

这种设计还有一个直接收益：**评测里的对照组也复用同一个循环**。自纠错消融里的「单步」和「自纠错」，用的是同一个 `run_react`，只是喂了不同的策略、给了不同的 `max_steps`。

### 2.3 NativeToolPolicy：同一循环换「动作协议」

JSON 文本动作有一个天然弱点：模型要在自由文本里手写 `{"action":"run_sql","input":{...}}`，动作合法性靠提示词与解析器兜底。原生 function calling 把这件事交给模型服务：请求带 `tools` 规范，模型返回结构化的 `tool_calls`，循环再把工具结果以 `role=tool` 回灌。`NativeToolPolicy` 就是这条路径，**循环与工具执行完全复用**，只换「模型怎么表达动作」：

```python
# agents/react.py -> NativeToolPolicy.next（伪代码）
TOOLS_SPEC = [run_sql, run_python, list_schema, final_answer]   # JSON Schema 定义
msg = llm.chat_tools(msgs, TOOLS_SPEC)        # 返回 assistant message（可能含 tool_calls）
if not msg.tool_calls:                        # 纯文本 → 视为收尾
    return final(msg.content)
tc = msg.tool_calls[0]                        # 只执行/回灌第一个调用，保持协议完整
if tc.name == "final_answer":                 # 工具化的收尾动作
    return final(tc.arguments.answer)
msgs += [assistant(tool_calls=[tc]), tool(tool_call_id=tc.id, content=observation)]
return action(tc.name, tc.arguments)
```

三个细节：

- **`final_answer` 是收尾工具。** 不收尾的 function calling 没有「停止」信号；把 final 做成工具，循环的终止条件与 JSON 协议保持一致。
- **观察回灌仍要瘦身与脱敏。** 与 LLMPolicy 共用 `_shrink` 和 `redact_obj`，换协议不换上下文工程。
- **只处理第一个调用。** 一次返回多个 `tool_calls` 时只执行并回灌第一条，避免 assistant 消息与实际回灌不匹配造成协议破坏。

两种协议跑的是**同一个 ReAct 循环、同一套租户工具、同一任务集**，A/B 只改动作表达方式；对比口径与结果见 [评测体系](./07-evaluation.md) 第八节。

---

## 三、规划：把一句话拆成有序子问题

规划器在 `agents/planner.py`。它要输出一个列表：每个元素是 `{skill, sub_question}`，并保证第一个是「整体概览」。

### 3.1 在线：让模型出计划

```python
# agents/planner.py -> plan（伪代码）
def plan(question, schema, llm):
    if llm.online:
        txt = llm.chat(PLAN_SYSTEM, f"问题：{question}\n表结构：{schema}")  # 让它输出 JSON 数组
        subs = normalize(extract_json(txt))        # 校验 + 补 overview + 去重
        if subs:
            return subs
    return keyword_plan(question)                  # 失败/离线 → 确定性关键词规划
```

### 3.2 离线：关键词规划兜底

```python
# agents/planner.py -> keyword_plan（伪代码）
def keyword_plan(question):
    plan = [overview]                              # 永远先来一个整体概览
    if any(k in question for k in ["趋势","营收","月",...]): plan.append(revenue_trend)
    if any(k in question for k in ["品类","占比","结构",...]): plan.append(category_breakdown)
    if any(k in question for k in ["区域","地区","分布",...]): plan.append(region_analysis)
    if len(plan) == 1: plan.append(revenue_trend)  # 至少两个，避免只有一个泛泛概览
    return plan
```

### 3.3 normalize：模型的计划也要过关

模型输出不一定规矩，`normalize` 做三件校验：

1. **白名单**：`skill` 必须是 `overview / revenue-trend / category-breakdown / region-analysis` 之一，否则丢弃；
2. **补概览**：如果计划里没有 overview，就插到最前面；
3. **去重**：同一 skill 只保留第一个（避免同一维度算两遍）。

> 这一步是「**把模型当不可信输入**」的典型：模型给的东西再好，也要过一遍确定性的校验与规整。

> **量化结论**：规划层的 44 题配对评测见 [评测体系 §七](./07-evaluation.md)：两套现网规划器零漏规划，失误全在「多规划」；LLM 相对关键词 exact +6.8pt，但 McNemar p=0.55 未达显著。

---

## 四、探查子 agent：上下文隔离在做什么

`agents/explorer.py` 的 `investigate` 负责把「一个子问题」解出来。它是本项目**上下文隔离**的落点。

```python
# agents/explorer.py -> investigate（伪代码）
def investigate(sub, schema, skill, llm):
    guide = skill.body if skill else ""            # 只有这个技能自己的正文
    if sub.skill != "overview" and llm.online:
        res, rows, cols, sql, err = run(sub, schema, guide, LLMPolicy(...))
        if not rows:                                # LLM 没产出有效结果 → 降级模板
            res, rows, ... = run(sub, schema, guide, ScriptedPolicy(TEMPLATE_SQL[sub.skill]))
            degraded = True
    else:
        res, rows, ... = run(sub, schema, guide, ScriptedPolicy(TEMPLATE_SQL[sub.skill]))
    return {"sub_question":..., "rows": rows, "columns": cols,
            "summary": summarize(sub.skill, rows),  # 只回摘要
            "steps": res.step_count, "stopped": res.stopped, "degraded": degraded}
```

隔离体现在三件事上：

- **只拿自己的输入**：子 agent 拿到的是「自己的子问题 + schema + 自己技能的正文」，**拿不到**别的子问题、别人的中间结果。
- **只回摘要**：它返回给主流程的是一个 `summary` 字符串（加上少量结构化字段），不是几百行 `rows`。`rows` 虽然也带回来了，但那是为了汇总时画图和出表格，并不参与主流程的推理。
- **技能正文按需加载**：主循环里 `loader.load(p.skill)` 只在真正要跑这个子问题时才读全文。
- **租户在入口绑定**：`investigate` 用 `_bound_tools(tenant_id)` 把工具包一层，模型只能传 SQL/代码，**改不了 `tenant_id`**；跨租户取数在工具层就被挡住，不依赖模型自觉。

### 4.1 为什么隔离能成立：技能就是「口径」

子 agent 之所以能独立干活，是因为每个技能（SKILL.md）已经写好了**口径约定 + 标准 SQL + 解读要点**。技能相当于把「这一摊怎么算」的知识打包给了子 agent，所以它不需要知道别的维度，也能算对。

`skills/loader.py` 的渐进加载就是围绕这一点：

```python
# skills/loader.py（伪代码）
def list_skills():        # 只读 frontmatter 的 name/description，省上下文
    return [{"name": d.name, "description": parse(f)["description"]} for ...]

def load(name):           # 真正用到时才读全文正文
    meta, body = parse(read(f"{name}/SKILL.md"))
    return {"meta": meta, "body": body}
```

规划阶段只需要「有哪些技能、各自干什么」（索引），执行阶段才需要「这个技能怎么算」（正文）。这就是渐进披露。

### 4.2 降级：LLM 不可信时，模板兜底

注意到 `investigate` 里有一条 `if not rows: 回退模板`。它的含义是：**在线模式也不是全押模型**。如果模型转了一圈没拿到有效数据，系统就用技能里预置的模板 SQL 再跑一次，保证这一维度不空。

还有一条更隐蔽的降级：在线模型产出的 SQL 列别名不固定（例如把月份叫 `ym`、营收叫 `total`），而内置的摘要函数按固定列名索引。一旦摘要抛 `KeyError`，系统**不会丢弃已经取到的行**——先尝试用技能模板 SQL 重跑，再退回 `_safe_summary`（只报行数与字段名），保证有数据就不丢。

> 这是「可用性优先」：模型是增强项，不是单点依赖。

---

## 五、自纠错：把错误当成输入

自纠错没有独立的「纠错模块」，它就是 ReAct 循环的自然结果——因为工具报错会变成 observation 回灌，模型看到错误后改写再试。

`agents/explorer.py` 里取「最终数据」的方式也体现了这一点：

```python
# agents/explorer.py -> _extract（伪代码）
def _extract(res):
    rows, cols, sql, err = [], [], None, None
    for h in res.steps:                       # 遍历每一步
        if h.action == "run_sql":
            sql = h.input["sql"]              # 记录最近一次 SQL
            if h.observation.ok:
                rows, cols, err = obs.rows, obs.columns, None   # 成功就更新
            else:
                err = obs.error               # 失败：记录错误，继续看下一步
    return rows, cols, sql, err               # 取「最后一次成功的 run_sql」
```

关键在「遍历全部步、取最后一次成功」。这样无论中间错了几次，只要最终跑通了，拿到的就是那份正确的数据；如果全部失败，`err` 会保留最后一次的错误，用于在摘要里说明。

### 5.1 一个具体的自纠错轨迹

以「列名写错」为例，循环里会是这样：

```text
step 1: run_sql("SELECT no_col FROM orders")     → {ok: false, error: no such column: no_col}
step 2: 模型读错误，改写                          → run_sql("SELECT COUNT(*) ... FROM orders")
step 2: 执行成功                                   → {ok: true, rows: [[...]]}
step 3: final(数据够了)
```

在修复循环基准里，同样这条用例，「单步不重试」只给它 step 1 就停，于是失败；「读错重试」允许它进到 step 2，于是成功。但要注意：`repair_bench` 的 attempts 是**预先写好的 SQL 序列**，这组数字只证明循环能重试、能按 `max_steps` 终止，不证明模型会修——真实能力看[评测体系](./07-evaluation.md)第 3 节的语义变异集。

---

## 六、上下文工程：两处「截断」

本系统有两处主动的上下文控制，都在为「别撑爆、别跑偏」服务：

1. **观察瘦身**：`_shrink` 在回灌前把 `rows` 截到前 20 行，附注「仅显示前 N 行」；`stdout/stderr` 超 4000 字符也一并截断并注明原长。模型据此判断「够不够」，但不会被几百行淹没。
2. **摘要落地**：子 agent 返回的是 `summary`，主流程汇总时用的是摘要 + 有限的表格行（report 里每张表最多 12 行），不是全量数据。

> 上下文不是越多越好。把「原样大结果」换成「压缩后的摘要」，是让多子问题能并存的根本。

---

## 七、反例与练习

**反例。** 假设不做策略解耦，把「调模型」硬写进 `run_react`。那么一旦没有 API Key，循环根本没法跑，评测和 CI 也就无法离线复现；而自纠错消融需要「同一循环、不同步数」的对照，也做不出来。**解耦不是为了好看，是为了可测与可对照。**

**练习一：读一段轨迹。** 打开一个 `telemetry/traces/spans_*.jsonl`，按 `parent_id` 还原调用树，观察 `pipeline → planner/explorer → tool.run_sql` 的嵌套关系，以及 `explorer` 里出现了几步。

**练习二：改一个错误。** 把某条模板 SQL 的列名改错，跑 `python -m agents.selftest_repair` 观察「错误 → 修正 → 成功」；再对照 `repair_bench` 看它如何量化这件事。

> **指标回指。** 本篇对应 [评测体系](./07-evaluation.md) 的「修复循环基准」：`repair_bench` 只验证重试与终止条件，其成功率为构造值；自纠错**能力**见同章第 3 节「语义错检出与定向重写」——检出 **24/24**（Wilson 95% 下界 86.2%）、正确查询误报 **0/12**，定向重写 **19/24** vs 盲改 **6/24**（首组 8 条 8/8 vs 3/8）。

---

**本篇涉及的源码：** `agents/react.py`、`agents/planner.py`、`agents/explorer.py`、`skills/loader.py`、`skills/*/SKILL.md`。
