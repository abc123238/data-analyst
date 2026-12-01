# 可观测性：零依赖的 span/metrics 采集。
# - 轨迹：每个 span 落 JSONL（含 parent_id 父子链、耗时、状态），可离线查看；
# - 装了 opentelemetry 且配置 OTLP 时，轨迹额外实时导出到 Jaeger/Tempo；
# - 指标：counters + histograms（token/成本/延迟/工具调用/成功率）汇总到 metrics.json。
import contextlib, json, os, pathlib, time, uuid, datetime as dt

_DIR = pathlib.Path(__file__).resolve().parent
_TRACES = _DIR / "traces"
_cfg = {"trace_file": None, "trace_id": None, "otel": False}
_otel_tracer = None
_stack = []          # 当前 span 栈（维护父子链）
_count = [0]

_counters = {}       # "name|labels" -> {name, labels, value}
_histos = {}         # "name|labels" -> {name, labels, values[]}


def _price():
    return (float(os.environ.get("LLM_PRICE_IN_PER_1K", "0")),
            float(os.environ.get("LLM_PRICE_OUT_PER_1K", "0")))


def _ensure_file():
    if _cfg["trace_file"] is None:
        _TRACES.mkdir(parents=True, exist_ok=True)
        ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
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
    _count[0] += 1
    node = {
        "name": name,
        "span_id": uuid.uuid4().hex[:12],
        "parent_id": _stack[-1]["span_id"] if _stack else None,
        "start": time.perf_counter(),
        "ts": dt.datetime.now().isoformat(timespec="milliseconds"),
        "attrs": attrs,
    }
    _stack.append(node)
    return node


def _end(node, error=None):
    if _stack and _stack[-1] is node:
        _stack.pop()
    elif node in _stack:
        _stack.remove(node)
    dur_ms = round((time.perf_counter() - node["start"]) * 1000, 3)
    rec = {
        "trace_id": _cfg["trace_id"],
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
    c = _counters.setdefault(_key(name, labels),
                             {"name": name, "labels": labels, "value": 0.0})
    c["value"] += value


def observe(name, value, **labels):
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
    out = {"counters": [], "histograms": []}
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


def trace_path():
    return str(_cfg["trace_file"]) if _cfg["trace_file"] else None


def span_count():
    return _count[0]
