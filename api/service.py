# 服务层纯逻辑（不依赖 FastAPI）：便于单测与服务解耦。
import pathlib
import config
from runtime import loop
from telemetry import otel
from llm.client import LLM

_boot = [False]


def _bootstrap():
    """进程内只初始化一次 DB 与 OTel，避免每请求重复配置。"""
    if not _boot[0]:
        config.ensure_db()
        otel.setup()
        _boot[0] = True


def analyze(question: str, auto_approve: bool = True) -> dict:
    _bootstrap()
    llm = LLM()
    result = loop.run(question, llm=llm, auto_approve=auto_approve, verbose=False)
    m = otel.dump_metrics()
    tokens = sum(c["value"] for c in m["counters"] if c["name"] == "llm_tokens_total")
    cost = sum(c["value"] for c in m["counters"] if c["name"] == "llm_cost_usd_total")
    return {
        "question": question,
        "mode": "online" if llm.online else "offline",
        "metrics": result["metrics"],
        "charts": [pathlib.Path(c).name for c in result["charts"]],
        "report_path": result["report_path"],
        "markdown": result["markdown"],
        "spans": otel.span_count(),
        "llm_tokens": int(tokens),
        "llm_cost_usd": round(cost, 6),
    }
