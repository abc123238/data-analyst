# 服务层纯逻辑（不依赖 FastAPI）：便于单测与服务解耦。
import pathlib

import config
from llm.client import LLM
from runtime import loop
from telemetry import otel

_boot = [False]


def _bootstrap():
    """进程内只初始化一次 DB 与 OTel，避免每请求重复配置。"""
    if not _boot[0]:
        config.ensure_db()
        otel.setup()
        _boot[0] = True


def analyze(question: str, auto_approve: bool = True, on_event=None,
            tenant_id: str = "demo", owner_id: str | None = None) -> dict:
    _bootstrap()
    from enterprise import quota
    quota.check_budget(tenant_id)                 # 超限 → QuotaExceeded（确定性失败）
    llm = LLM(budget=quota.BudgetGuard(tenant_id))
    # 每次任务独占一个计量作用域：并发任务各记各的，不再对全局计数器做差分
    with otel.run_scope() as acc:
        result = loop.run(question, llm=llm, auto_approve=auto_approve, verbose=False,
                          on_event=on_event, tenant_id=tenant_id, owner_id=owner_id)
    return {
        "question": question,
        "mode": "online" if llm.online else "offline",
        "metrics": result["metrics"],
        "charts": [pathlib.Path(c).name for c in result["charts"]],
        "report_path": result["report_path"],
        "markdown": result["markdown"],
        "spans": acc["spans"],
        "llm_tokens": int(acc["tokens"]),
        "llm_cost_usd": round(acc["cost_usd"], 6),
    }
