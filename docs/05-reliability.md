
# 可靠性与人在回路（HITL）

> **本文目标：** 讲清系统如何做到「任何一环坏了都不至于瘫痪」，以及对外动作如何经过人工确认。代码摘要用伪代码 + 注释。

一个分析系统「能跑通」和「坏了一处还能给出东西」是两种工程能力。本文讲后者。

---

## 一、容错是分层的

容错不是某一处的 try/except，而是每一层各自「守土有责」：

| 层 | 可能坏在 | 兜底方式 |
| --- | --- | --- |
| 模型调用 | 超时、服务抓虾 | 指数退避重试；最终返回 `None` |
| 策略 | LLM 输出畸形、代码异常 | 解析失败→收尾；异常→`policy_error` 降级 |
| 单步工具 | 未知工具、参数错误、执行报错 | 变成 `ok=False` 观察，回灌继续 |
| 子 agent | 转了一圈没拿到数据 | 回退到技能模板 SQL（降级标记） |
| 子问题 | 整体异常 | 编排层 `try/except`，降级为空结论 |
| 对外动作 | 误发布、误操作 | HITL 闸门人工确认 |

逐层往下，越靠近「整个任务」的失败，兜底越保守。

---

## 二、模型调用：超时 + 指数退避

`llm/client.py` 的 `_call` 负责重试：

```python
# llm/client.py -> _call（伪代码）
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}   # 只有这些值得重试

def _call(payload):
    attempts = max_retries + 1
    with span("llm.chat"):
        for i in range(attempts):
            try:
                data = urlopen(request, timeout=self.timeout)   # 超时可配，默认 60s
                record_llm(..., latency_ms)                     # 记 token/成本/延迟
                return data
            except HTTPError as e:
                if e.code not in RETRYABLE_STATUS or i >= attempts - 1:
                    raise                                       # 鉴权/参数错误：重试无意义
                incr("llm_retries_total")                       # 指标：重试次数
                sleep(_backoff(i, e.headers.get("Retry-After")))
            except (URLError, TimeoutError, ConnectionError):
                if i >= attempts - 1:
                    raise
                incr("llm_retries_total")
                sleep(_backoff(i))
```

而 `chat()` 把异常吞掉，返回 `None`：

```python
def chat(system, user, temperature=0.2):
    if not self.online: return None                  # 离线直接返回 None
    try:
        return self._call({...})["choices"][0]["message"]["content"]
    except Exception:
        return None                                  # 最终失败不抛给上层
```

**为什么最终失败返回 `None` 而不是抛异常？** 因为「模型不可用」是一个**预期内**的状态，不是程序错误。把它变成一个普通的空值，调用方就只需写一句 `if text is None: 走降级`，而不必层层 try/except。

退避用 `min(0.5 * 2**i, 4)`：第一次 0.5s、第二次 1s、第三次 2s、第四次 4s 封顶，避免雪崩式重试同时打在一个正在恢复的服务上；服务端给了 `Retry-After` 就按它等（上限 30s）。**4xx（鉴权、参数格式）不重试**——重试只会让同一份错误请求多打几次，白白拖长失败时间。

---

## 三、循环层：把失败变成观察

`agents/react.py` 的循环对三类异常各有一手（详见 [Agent 循环](./03-agent-loop.md)）：

- **策略崩溃**：`policy.next` 抛异常 → 循环返回 `stopped="policy_error"`，不崩整体；
- **未知工具**：`tools.get(name) is None` → `{ok:False, error:"未知工具"}` 回灌；
- **工具报错 / 参数错误**：执行抛 `TypeError` 或其它异常 → 都变成 `ok=False` 观察回灌。

> 核心思想一句话：**循环不替模型做判断，只保证「不管发生什么，都变成一条模型能看见的观察」。**

---

## 四、子 agent 层：模型失效也要有数据

`agents/explorer.py` 的降级是「双保险」：

```python
# agents/explorer.py -> investigate（伪代码）
if online and skill != "overview":
    res, rows, ... = run(LLMPolicy)          # 先让模型自由发挥
    if not rows:                             # 模型没拿到有效数据
        degraded = True
        res, rows, ... = run(ScriptedPolicy(TEMPLATE_SQL[skill]))  # 回退模板
```

触发降级的入口有三个：在线模型失败返回 `None`（`extract_json` 拿不到动作 → 收尾、无数据）、模型折腾几轮也没跑出 SQL、或模型拿到了行但**列别名不固定**导致摘要函数 `KeyError`。前两种直接回退技能模板 SQL；第三种不丢已取到的行——先回退模板重跑，再退回 `_safe_summary`（只报行数与字段名）。

`agents/selftest_fault.py` 里有专门的自测：喂一个「永远返回 `None`」的假模型，断言 `investigate` 仍然 `degraded=True` 且 `rows` 非空；另有一个返回别名 SQL 的假模型，断言不丢数据——这就是「LLM 失败/别名不同→降级仍产出数据」。

---

## 五、编排层：单点失败隔离

回到 `runtime/loop.py`，每个子问题的调用被包在 `try/except` 里：失败就填一个空的 finding，标注 `degraded=True`，同时 `incr("explorer_failures_total")` 计数，然后**继续下一个子问题**。

```text
for 子问题:
    try:    finding = explorer.investigate(...)
    except: finding = {rows:[], summary:"探查失败：...", degraded:True}
    继续
```

效果：报告不会因为某一维度失败而整份作废，只会在那一节写「本维度未取得数据」。

---

## 六、HITL：对外动作的人工闸门

`hitl/gate.py` 的 `require_approval` 在「生成并发布报告」之前被调用：

```python
# hitl/gate.py -> require_approval（伪代码）
class ApprovalDenied(PermissionError): ...

def require_approval(action, detail, auto):
    if auto or env.HITL == "auto":      return True     # 显式 auto
    if not stdin.isatty():
        raise ApprovalDenied(f"非交互环境未授权：{action}")   # 默认拒绝（fail-closed）
    ans = input("是否批准？[y/N]")                        # 交互环境：人工确认
    if ans not in ("y", "yes"):
        raise ApprovalDenied(f"用户未批准：{action}")
```

三档行为对应三种场景：

- **CLI 交互**：真的停下来问，要求 `y/yes`，否则抛 `ApprovalDenied`；
- **CI / 服务**：`stdin` 不是终端，默认**拒绝**（fail-closed），避免「没人看就自动发布」；自动化流水线要显式 `--yes`，或注入 `HITL=auto`；
- **`--yes` / `HITL=auto`**：显式跳过。

> 闸门的价值不在「多按一次回车」，而在**把「对外发布」和「内部计算」区分开**：算错了重算即可，发布错了是对外承诺。HITL 让后者必须经过一道显式确认。

### 6.1 HITL 的边界（诚实说明）

当前 HITL 只覆盖「发布报告」这一个对外动作层；非交互环境默认拒绝，需要显式 `--yes`/`HITL=auto` 才放行。它不是一个完整的「写操作审批系统」——本系统本身不做退款、下单这类业务写操作。若扩展到写操作，HITL 需要升级为「待确认动作 + 令牌 + 幂等」的形态，这是延伸方向，不是已完成的能力。

---

## 七、容错自测：把「不崩」变成断言

`python -m agents.selftest_fault` 用五个用例覆盖上述兜底：

| 用例 | 断言 |
| --- | --- |
| 策略崩溃 | `stopped == "policy_error"` |
| 工具报错 | 第一步观察 `ok=False` 且最终 `stopped=="final"` |
| 未知工具 | 第一步观察 `ok=False` 且最终 `stopped=="final"` |
| LLM 失败 | `degraded=True` 且 `rows` 非空 |
| 在线 SQL 列别名不同 | `degraded=True`、摘要非空且 `rows` 非空（回退模板不丢数据） |

这五项都进 CI。它的意义是：**容错是可以被回归测试锁定的**，不是「我们大概写了点 try」。

---

## 八、反例与练习

**反例。** 假设 `chat()` 在失败时直接抛异常，且编排层没有 per-subagent 的 `try/except`。那么在线模式下，只要某次模型调用超时，整次分析就崩掉——可实际上其它子问题完全能跑。现在的设计让「一次超时」最多影响它自己那个维度。

**练习一：跑容错自测。** `python -m agents.selftest_fault`，逐行对照第七节的四个断言。

**练习二：故意收紧超时。** 把 `LLM_TIMEOUT` 设成极小值并配一个假 Key，观察重试日志与最终降级行为（注意不要用真实 Key 反复打真实服务）。

> **指标回指。** 重试次数计入 `llm_retries_total`，子 agent 降级计入 `explorer_failures_total`；这些指标在 [可观测性](./06-observability.md) 里汇总，在 [评测体系](./07-evaluation.md) 的 CI 门禁中与工具成功率一并被关注。

---

**本篇涉及的源码：** `llm/client.py`、`agents/react.py`、`agents/explorer.py`、`runtime/loop.py`、`hitl/gate.py`、`agents/selftest_fault.py`。
