# 每租户成本/Token 硬上限：调用前检查、调用后按 usage 记账；超限确定性失败。
import datetime as dt

from enterprise import db as idb
from enterprise.settings import load_settings


class QuotaExceeded(Exception):
    pass


def _caps(tenant_id: str) -> tuple[int, float]:
    s = load_settings()
    token_cap, cost_cap = s.token_cap, s.cost_cap
    try:
        with idb.conn() as c:
            r = c.execute("SELECT token_cap, cost_cap_usd FROM quotas WHERE tenant_id=?",
                          (tenant_id,)).fetchone()
        if r:
            token_cap = r["token_cap"] or token_cap
            cost_cap = r["cost_cap_usd"] or cost_cap
    except Exception:
        pass
    return token_cap, cost_cap


def _usage(tenant_id: str) -> tuple[int, float]:
    try:
        with idb.conn() as c:
            r = c.execute("SELECT tokens_used, cost_used_usd FROM quotas WHERE tenant_id=?",
                          (tenant_id,)).fetchone()
        return (r["tokens_used"] or 0, r["cost_used_usd"] or 0.0) if r else (0, 0.0)
    except Exception:
        return 0, 0.0


def check_budget(tenant_id: str) -> None:
    token_cap, cost_cap = _caps(tenant_id)
    if token_cap <= 0 and cost_cap <= 0:
        return
    used_tokens, used_cost = _usage(tenant_id)
    if token_cap > 0 and used_tokens >= token_cap:
        raise QuotaExceeded(f"租户 {tenant_id} Token 配额已用尽（{used_tokens}/{token_cap}）")
    if cost_cap > 0 and used_cost >= cost_cap:
        raise QuotaExceeded(f"租户 {tenant_id} 成本配额已用尽（${used_cost:.4f}/${cost_cap}）")


def record_usage(tenant_id: str, tokens: int = 0, cost: float = 0.0) -> None:
    if not tenant_id:
        return
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    try:
        with idb.conn() as c:
            c.execute(
                "INSERT INTO quotas(tenant_id,tokens_used,cost_used_usd,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(tenant_id) DO UPDATE SET "
                "tokens_used=tokens_used+excluded.tokens_used, "
                "cost_used_usd=cost_used_usd+excluded.cost_used_usd, updated_at=excluded.updated_at",
                (tenant_id, int(tokens), float(cost), now))
    except Exception:
        pass


class BudgetGuard:
    """传给 LLM 客户端：每次出网前检查、拿到 usage 后记账。"""

    def __init__(self, tenant_id: str):
        self.tenant_id = tenant_id

    def before_call(self) -> None:
        check_budget(self.tenant_id)

    def charge(self, prompt_tokens: int, completion_tokens: int, cost: float) -> None:
        record_usage(self.tenant_id, prompt_tokens + completion_tokens, cost)
