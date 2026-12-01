# 探查子智能体：每个子问题跑一个独立的 tool-calling 循环（上下文隔离），
# 只把摘要/结果集回流，原始过程留在子 agent 内部。overview 恒用确定性模板以保证指标稳定。
from agents import toolkit, react

# 技能 → 兜底 SQL 模板（离线运行与在线失败回退时使用）
_SKILL_SQL = {
    "overview": ("SELECT COUNT(*) AS order_count, ROUND(SUM(amount),2) AS revenue, "
                 "ROUND(AVG(amount),2) AS aov FROM orders WHERE status='completed'"),
    "revenue-trend": ("SELECT substr(order_date,1,7) AS month, ROUND(SUM(amount),2) AS revenue "
                      "FROM orders WHERE status='completed' GROUP BY month ORDER BY month"),
    "category-breakdown": ("SELECT p.category AS category, ROUND(SUM(oi.quantity*oi.unit_price),2) AS revenue "
                           "FROM order_items oi JOIN products p USING(product_id) "
                           "JOIN orders o USING(order_id) WHERE o.status='completed' "
                           "GROUP BY p.category ORDER BY revenue DESC"),
    "region-analysis": ("SELECT c.region AS region, ROUND(SUM(o.amount),2) AS revenue "
                        "FROM orders o JOIN customers c USING(customer_id) "
                        "WHERE o.status='completed' GROUP BY c.region ORDER BY revenue DESC"),
}

_TOOLS = {
    "run_sql": toolkit.run_sql,
    "run_python": toolkit.run_python,
    "list_schema": toolkit.list_schema,
}


def investigate(sub: dict, schema: str, skill: dict | None, llm=None, verbose: bool = True) -> dict:
    name = sub["skill"]
    guide = skill["body"] if skill else ""

    # 选策略：overview 恒确定性；其余在线走 LLM 工具循环，离线走模板脚本策略
    if name != "overview" and llm is not None and getattr(llm, "online", False):
        policy = react.LLMPolicy(llm, schema=schema, guide=guide)
    else:
        policy = react.ScriptedPolicy(_SKILL_SQL.get(name))

    res = react.run_react(sub["sub_question"], _TOOLS, policy, max_steps=8, verbose=verbose)

    # 取「最后一条成功的 run_sql 观察」作为数据，兼容多步/自纠错过程
    rows, cols, used_sql, err = [], [], None, None
    for h in res["steps"]:
        act = h["action"]
        if act.get("action") == "run_sql":
            used_sql = (act.get("input") or {}).get("sql")
            obs = h["observation"]
            if obs.get("ok"):
                rows, cols, err = obs.get("rows", []), obs.get("columns", []), None
            else:
                err = obs.get("error")

    final = res.get("final", {})
    if rows:
        summary = _summarize(name, rows)
    else:
        summary = f"未取得数据（{err}）" if err else (final.get("answer") or "无数据")

    return {
        "sub_question": sub["sub_question"], "skill": name, "sql": used_sql,
        "columns": cols, "rows": rows, "summary": summary,
        "steps": res["step_count"], "stopped": res["stopped"],
    }


def _summarize(skill: str, rows: list) -> str:
    if not rows:
        return "无数据"
    if skill == "revenue-trend":
        first, last = rows[0]["revenue"], rows[-1]["revenue"]
        peak = max(r["revenue"] for r in rows)
        growth = (last - first) / first * 100 if first else 0
        return (f"{rows[0]['month']} 至 {rows[-1]['month']} 营收由 ¥{first:,.0f} 变为 ¥{last:,.0f}，"
                f"累计变化 {growth:.1f}%，峰值月 ¥{peak:,.0f}")
    if skill == "category-breakdown":
        tot = sum(r["revenue"] for r in rows) or 1
        top = rows[0]
        return (f"共 {len(rows)} 个品类，{top['category']} 占比最高 "
                f"{top['revenue'] / tot * 100:.1f}%（¥{top['revenue']:,.0f}）")
    if skill == "region-analysis":
        tot = sum(r["revenue"] for r in rows) or 1
        top = rows[0]
        return (f"{top['region']} 营收最高 ¥{top['revenue']:,.0f}，"
                f"占比 {top['revenue'] / tot * 100:.1f}%")
    return str(rows[0])
