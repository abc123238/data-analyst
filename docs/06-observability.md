# 可观测性：轨迹与指标

> **本文目标：** 讲清系统如何在**零外部依赖**下采集「一次运行到底发生了什么」（轨迹）和「跑得怎么样」（指标），以及如何按任务精确计量。代码摘要用伪代码 + 注释。

可观测回答两个问题：**这次为什么慢/错？** 和 **整体在往哪漂？** 前者靠轨迹，后者靠指标。

---

## 一、两类可观测，两种用途

| 类型 | 回答 | 产物 | 粒度 |
| --- | --- | --- | --- |
| 轨迹（trace） | 这一次每一步做了什么、多久、成没成 | `telemetry/traces/spans_*.jsonl` | 每个 span 一行 |
| 指标（metrics） | 多次运行聚合趋势：token、成本、延迟分位 | `telemetry/metrics.json` | 计数器 + 直方图 |

轨迹是「逐次、详细、可还原调用树」；指标是「多次、聚合、可做阈值断言」。两者都由 `telemetry/otel.py` 一个模块产出，且**默认不依赖 opentelemetry**。

---

## 二、span：用上下文管理器自动生成调用树

`span` 是一个上下文管理器。进入时压栈、记录父节点；退出时出栈、算耗时、写一行 JSONL、更新直方图。

```python
# telemetry/otel.py（伪代码）
@contextmanager
def span(name, **attrs):
    node = start(name, attrs)        # 记 span_id；parent_id = 栈顶；计时开始
    try:
        yield                        # 执行被包裹的代码（其间可能嵌套更深 span）
    except Exception as e:
        record_error(e)              # 记错误
        raise
    finally:
        end(node)                    # 出栈 → 算 duration_ms → 写一行 JSONL → 更新直方图

def start(name, attrs):
    node = {
        "span_id": uuid()[:12],
        "parent_id": stack[-1].span_id if stack else None,   # 父子链的关键
        "start": perf_counter(),
        ...
    }
    stack.append(node)
    return node

def end(node):
    stack.pop()
    duration = (perf_counter() - node.start) * 1000
    write_jsonl({                      # 每 span 一行
        "trace_id": trace_id, "span_id": node.span_id, "parent_id": node.parent_id,
        "name": node.name, "duration_ms": duration,
        "status": "error" if error else "ok", "attrs": node.attrs,
    })
    observe("span_duration_ms", duration, stage=node.name)
```

因为靠**栈**维护 `parent_id`，所以只要在代码里用 `with span(...)` 嵌套，调用树就自动生成，不用手写埋点。

### 2.1 一个 trace 长什么样

跑一次分析，会得到类似这样的嵌套（按 `parent_id` 可还原）：

```text
pipeline                     ~130ms
├─ planner                    0.09ms
├─ explorer (revenue-trend)   ~1ms
│   └─ tool.run_sql          ~0.5ms
├─ explorer (category)        ...
│   └─ tool.run_sql
├─ explorer (region)          ...
│   └─ tool.run_sql
└─ reporter                   ~124ms     ← 沙箱绘图在这
```

（数字取自 `telemetry/metrics.json` 的一次离线运行：pipeline 约 129ms，reporter 约 124ms，其余阶段都是毫秒级——说明离线时主要耗时在沙箱绘图，而不是 SQL。）

---

## 三、可选的 OTLP：装了就发 Jaeger

`setup()` 在进程启动时探测环境：

```python
# telemetry/otel.py -> setup（伪代码）
def setup():
    ensure_file()                               # 无论是否装 OTel，JSONL 一定落盘
    try:
        from opentelemetry import trace         # 装了才走下面
        prov = TracerProvider()
        if env.OTEL_EXPORTER_OTLP_ENDPOINT:
            prov.add_span_processor(OTLPSpanExporter(endpoint))   # 实时发 Jaeger/Tempo
        elif env.OTEL_CONSOLE == "1":
            prov.add_span_processor(ConsoleSpanExporter())
        ...
    except Exception:
        otel = None                             # 没装 → 只留 JSONL
```

设计原则是**降级无感**：没装 `opentelemetry` 时，JSONL 轨迹与指标照常产出，不影响可复现性；装了并配了 `OTEL_EXPORTER_OTLP_ENDPOINT`，同一批 span 额外实时发到 Jaeger。

> 也就是说，可观测的「下限」是零依赖 JSONL，「上限」才需要 OTel。

---

## 四、指标：计数器 + 直方图

`otel.py` 维护两类指标：

```python
# telemetry/otel.py（伪代码）
def incr(name, value=1, **labels):      # 计数器：token、成本、工具调用、运行数...
    counters[key(name, labels)].value += value

def observe(name, value, **labels):     # 直方图：延迟、span 耗时...
    histos[key(name, labels)].values.append(value)

def record_llm(model, prompt_tok, completion_tok, latency_ms):
    pin, pout = price()                                  # 从环境变量读单价（美元/1K）
    cost = prompt_tok/1000*pin + completion_tok/1000*pout
    incr("llm_tokens_total", prompt_tok, kind="prompt", model=model)
    incr("llm_tokens_total", completion_tok, kind="completion", model=model)
    incr("llm_cost_usd_total", cost, model=model)
    incr("llm_calls_total", 1, model=model)
    observe("llm_latency_ms", latency_ms, model=model)
```

`dump_metrics()` 把直方图压成摘要，含 `count/sum/mean/min/max/p50/p95`。p50/p95 用排序后取分位点计算，够用且无需依赖。

### 4.1 成本是「估算」不是「账单」

成本按 `LLM_PRICE_IN_PER_1K / LLM_PRICE_OUT_PER_1K` 估算，默认 0。它依赖真实 LLM 返回的 `usage`（prompt/completion tokens）。所以**离线时成本必然为 0**——这不是 bug，而是「没有真实调用就没有真实成本」的如实反映，也是 CI 门禁里成本项离线 SKIP 的依据。

---

## 五、按任务精确计量：作用域累加

一个常被忽略的问题：计数器是进程级累计的，如果多个任务共用一个进程，怎么知道「这一个任务」花了多少 token？

早期实现是「任务前后各拍一次快照、相减」。但多个任务**并发**时，快照会把彼此的量都算进去（A 开始后 B 也在花 token，A 结束时读到的差值包含 B 的消耗）。现在改成**任务作用域**：

```python
# api/service.py -> analyze（伪代码）
def analyze(question, ...):
    with otel.run_scope() as acc:              # 每个任务一个独立账本
        result = loop.run(question, ...)       # 期间所有 record_llm / incr 都累加到 acc
    return {..., "llm_tokens": acc["tokens"], "llm_cost_usd": acc["cost_usd"],
            "spans": acc["spans"]}
```

三处配套改动保证并发正确：

- **span 栈线程私有**（`threading.local`）：并行探查时 A 的 `tool.run_sql` 不会挂到 B 的 `explorer` 下面；
- **计数器加锁**（`RLock`）：多线程同时 `incr` 不丢更新；
- **上下文变量**（`ContextVar`）：`run_scope` 设置当前作用域，`contextvars.copy_context()` 让子线程继承同一 trace_id 与同一个账本。

没有这一步，异步任务里每个任务读到的都是「进程累计总量」，多个任务会串数。

---

## 六、取舍与练习

### 6.1 为什么不用 Prometheus 客户端

Prometheus 需要额外依赖、要起 exporter、要处理指标生命周期与多进程聚合。本项目面向「开箱即跑 + 可复现」，选择把指标落到一个 JSON 文件，够评测和门禁读取，也省掉一堆运维假设。**如果真上生产**，再把它换成 Prometheus / OTLP metrics 是自然的升级路径。

### 6.2 反例

假设没有 `parent_id`，只有扁平的 span 列表。排查「哪一步最慢」时就只能看单个耗时，无法知道 `reporter` 是整个 `pipeline` 的子节点、也无法看出某次慢是慢在绘图还是慢在 SQL。调用树让「定位」变成可能。

**练习一：还原调用树。** 取一份 `spans_*.jsonl`，用脚本按 `parent_id` 建树，打印缩进后的树和每步耗时。

**练习二：算 p95。** 用 `metrics.json` 里 `llm_latency_ms` 的 `values`（若有）或 `span_duration_ms` 的摘要，验证 `p95` 的定义与实现一致。

> **指标回指。** `llm_latency_ms` 的 p95 与 `llm_cost_usd_total` 正是 [评测体系](./07-evaluation.md) 中 CI 门禁的两项断言对象；离线时它们如实 SKIP。

---

**本篇涉及的源码：** `telemetry/otel.py`、`api/service.py`、`telemetry/selftest.py`。
