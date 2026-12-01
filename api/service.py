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


def _counters_snapshot() -> dict:
    """对进程内累计计数器拍快照，用于差分出单次任务的 token/成本，避免多次调用串数。"""
    return {c["name"]: c["value"] for c in otel.dump_metrics()["counters"]}


def analyze(question: str, auto_approve: bool = True, on_event=None) -> dict:
    _bootstrap()
    llm = LLM()
    before = _counters_snapshot()
    result = loop.run(question, llm=llm, auto_approve=auto_approve, verbose=False,
                      on_event=on_event)
    after = _counters_snapshot()
    tokens = int(after.get("llm_tokens_total", 0) - before.get("llm_tokens_total", 0))
    cost = after.get("llm_cost_usd_total", 0) - before.get("llm_cost_usd_total", 0)
    return {
        "question": question,
        "mode": "online" if llm.online else "offline",
        "metrics": result["metrics"],
        "charts": [pathlib.Path(c).name for c in result["charts"]],
        "report_path": result["report_path"],
        "markdown": result["markdown"],
        "spans": otel.span_count(),
        "llm_tokens": tokens,
        "llm_cost_usd": round(cost, 6),
    }
