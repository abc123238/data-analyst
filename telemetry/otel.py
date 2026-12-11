# 可观测性：零依赖的 span/metrics 采集。
# - 轨迹：每个 span 落 JSONL（含 parent_id 父子链、耗时、状态），可离线查看；
# - 装了 opentelemetry 且配置 OTLP 时，轨迹额外实时导出到 Jaeger/Tempo；
# - 指标：counters + histograms（token/成本/延迟/工具调用/成功率）汇总到 metrics.json。
# 并发模型：span 栈按线程隔离，计量与 trace_id 按任务作用域（contextvars）隔离，
# 因此多个任务并行执行时不会出现「父链串线」或「token 记账串数」。
import contextlib
import contextvars
import datetime as dt
import json
import os
import pathlib
import threading
import time
import uuid

_DIR = pathlib.Path(__file__).resolve().parent
_TRACES = _DIR / "traces"
_cfg = {"trace_file": None, "trace_id": None, "otel": False}
_otel_tracer = None
_local = threading.local()    # 每线程独立的 span 栈
_lock = threading.RLock()     # 保护计数器/直方图/文件写入
_count = [0]
_trace_ctx = contextvars.ContextVar("otel_trace_id", default=None)
_account_ctx = contextvars.ContextVar("otel_account", default=None)

_counters: dict[str, dict] = {}       # "name|labels" -> {name, labels, value}
_histos: dict[str, dict] = {}         # "name|labels" -> {name, labels, values[]}


def _stack() -> list:
    s = getattr(_local, "stack", None)
    if s is None:
        s = _local.stack = []
    return s


@contextlib.contextmanager
def run_scope():
    """为单次分析任务建立独立的计量与 trace 作用域。

    用法：`with run_scope() as acc: ...`，结束时从 acc 读 tokens/cost_usd/spans，
    不再靠「全局计数器差分」，并发任务自然不会串数。
    """
    acc = {"tokens": 0, "cost_usd": 0.0, "calls": 0, "spans": 0, "lock": threading.Lock()}
    tok_acc = _account_ctx.set(acc)
    tok_trace = _trace_ctx.set(uuid.uuid4().hex[:16])
    try:
        yield acc
    finally:
        _account_ctx.reset(tok_acc)
        _trace_ctx.reset(tok_trace)


def _price():
    return (float(os.environ.get("LLM_PRICE_IN_PER_1K", "0")),
            float(os.environ.get("LLM_PRICE_OUT_PER_1K", "0")))


def _ensure_file():
    with _lock:
        if _cfg["trace_file"] is None:
            _TRACES.mkdir(parents=True, exist_ok=True)
            ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            _cfg["trace_file"] = _TRACES / f"spans_{ts}.jsonl"
            _cfg["trace_id"] = uuid.uuid4().hex[:16]
        return _cfg["trace_file"]


def setup() -> dict:
    """配置可选 OTel 导出（OTLP→Jaeger / Console），返回运行模式摘要。"""
    global _otel_tracer
    _ensure_file()
    mode = "jsonl"
    try:
        from opentelemetry import trace
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        prov = TracerProvider()
        endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
        if endpoint:
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
            prov.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
            mode = "otlp:" + endpoint
        elif os.environ.get("OTEL_CONSOLE") == "1":
            from opentelemetry.sdk.trace.export import ConsoleSpanExporter
            prov.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
            mode = "console"
        trace.set_tracer_provider(prov)
        _otel_tracer = trace.get_tracer("data-analyst-agent")
        _cfg["otel"] = True
    except Exception:
        _otel_tracer = None
    return {"otel": _cfg["otel"], "exporter": mode, "trace_file": str(_cfg["trace_file"])}


@contextlib.contextmanager
def span(name, **attrs):
    _ensure_file()
    node = _start(name, attrs)
    otel_cm = os_span = error = None
    try:
        if _otel_tracer is not None:
            otel_cm = _otel_tracer.start_as_current_span(name)
            os_span = otel_cm.__enter__()
            for k, v in attrs.items():
                try:
                    os_span.set_attribute(k, str(v))
                except Exception:
                    pass
        yield os_span
    except Exception as e:
        error = str(e)
        if os_span is not None:
            try:
                os_span.record_exception(e)
            except Exception:
                pass
        raise
    finally:
        _end(node, error)
        if otel_cm is not None:
            try:
                otel_cm.__exit__(None, None, None)
            except Exception:
                pass


def _start(name, attrs):
    with _lock:
        _count[0] += 1
        stack = _stack()
        node = {
            "name": name,
            "span_id": uuid.uuid4().hex[:12],
            "parent_id": stack[-1]["span_id"] if stack else None,
            "start": time.perf_counter(),
            "ts": dt.datetime.now().isoformat(timespec="milliseconds"),
            "attrs": attrs,
        }
        stack.append(node)
        acc = _account_ctx.get()
        if acc is not None:
            acc["spans"] += 1
    return node


def _end(node, error=None):
    with _lock:
        stack = _stack()
        if stack and stack[-1] is node:
            stack.pop()
        elif node in stack:
            stack.remove(node)
        dur_ms = round((time.perf_counter() - node["start"]) * 1000, 3)
        rec = {
            "trace_id": _trace_ctx.get() or _cfg["trace_id"],
            "span_id": node["span_id"],
            "parent_id": node["parent_id"],
            "name": node["name"],
            "ts": node["ts"],
            "duration_ms": dur_ms,
            "status": "error" if error else "ok",
            "attrs": {k: (v if isinstance(v, (int, float, bool)) else str(v))
                      for k, v in node["attrs"].items()},
        }
        if error:
            rec["error"] = error
        try:
            with _ensure_file().open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass
    observe("span_duration_ms", dur_ms, stage=node["name"])
    if error:
        incr("span_errors_total", 1, stage=node["name"])


def _key(name, labels):
    return name + "|" + ",".join(f"{k}={labels[k]}" for k in sorted(labels))


def incr(name, value=1.0, **labels):
    with _lock:
        c = _counters.setdefault(_key(name, labels),
                                 {"name": name, "labels": labels, "value": 0.0})
        c["value"] += value


def observe(name, value, **labels):
    with _lock:
        h = _histos.setdefault(_key(name, labels),
                               {"name": name, "labels": labels, "values": []})
        if len(h["values"]) < 100000:
            h["values"].append(float(value))


def record_llm(model, prompt_tokens, completion_tokens, latency_ms):
    pin, pout = _price()
    cost = prompt_tokens / 1000 * pin + completion_tokens / 1000 * pout
    model = model or "unknown"
    incr("llm_tokens_total", prompt_tokens, kind="prompt", model=model)
    incr("llm_tokens_total", completion_tokens, kind="completion", model=model)
    incr("llm_cost_usd_total", cost, model=model)
    incr("llm_calls_total", 1, model=model)
    observe("llm_latency_ms", latency_ms, model=model)
    acc = _account_ctx.get()
    if acc is not None:                       # 任务内计量：只累加本任务消耗
        with acc["lock"]:
            acc["tokens"] += prompt_tokens + completion_tokens
            acc["cost_usd"] += cost
            acc["calls"] += 1


def _histo_summary(values):
    if not values:
        return {}
    vs = sorted(values)
    n = len(vs)

    def pct(p):
        return round(vs[min(n - 1, int(round(p / 100 * (n - 1))))], 3)

    return {"count": n, "sum": round(sum(vs), 3), "mean": round(sum(vs) / n, 3),
            "min": round(vs[0], 3), "max": round(vs[-1], 3), "p50": pct(50), "p95": pct(95)}


def dump_metrics(path=None) -> dict:
    """汇总当前进程全部指标；只读快照请用 snapshot()，避免顺带写文件。"""
    out: dict = {"counters": [], "histograms": []}
    with _lock:
        for c in _counters.values():
            out["counters"].append({"name": c["name"], "labels": c["labels"],
                                    "value": round(c["value"], 8)})
        for h in _histos.values():
            s = _histo_summary(h["values"])
            if s:
                out["histograms"].append({"name": h["name"], "labels": h["labels"], **s})
    p = pathlib.Path(path) if path else (_DIR / "metrics.json")
    try:
        p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return out


def snapshot() -> dict:
    """只读快照：不落盘，供服务层/测试读取聚合值。"""
    out: dict = {"counters": [], "histograms": []}
    with _lock:
        for c in _counters.values():
            out["counters"].append({"name": c["name"], "labels": c["labels"],
                                    "value": round(c["value"], 8)})
        for h in _histos.values():
            s = _histo_summary(h["values"])
            if s:
                out["histograms"].append({"name": h["name"], "labels": h["labels"], **s})
    return out


def usage_summary() -> dict:
    """LLM 用量汇总：调用次数、token、成本与延迟分位；单价未配置时成本如实为 0。"""
    snap = snapshot()
    calls = sum(c["value"] for c in snap["counters"] if c["name"] == "llm_calls_total")
    tokens = {"prompt": 0.0, "completion": 0.0}
    for c in snap["counters"]:
        if c["name"] == "llm_tokens_total":
            tokens[c["labels"].get("kind", "other")] = c["value"]
    cost = sum(c["value"] for c in snap["counters"] if c["name"] == "llm_cost_usd_total")
    lat: dict = next((h for h in snap["histograms"] if h["name"] == "llm_latency_ms"), {})
    return {"llm_calls": int(calls),
            "prompt_tokens": int(tokens.get("prompt", 0)),
            "completion_tokens": int(tokens.get("completion", 0)),
            "cost_usd": round(cost, 6),
            "latency_ms": {k: lat.get(k) for k in ("p50", "p95") if lat.get(k) is not None}}


def current_account() -> dict | None:
    """返回当前任务作用域的计量表（无作用域时返回 None）。"""
    return _account_ctx.get()


def trace_path():
    return str(_cfg["trace_file"]) if _cfg["trace_file"] else None


def span_count():
    return _count[0]
