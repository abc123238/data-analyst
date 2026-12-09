# 探查子智能体：每个子问题跑一个独立的 tool-calling 循环（上下文隔离）。
# 容错：在线 LLM 未产出有效数据时，自动降级到确定性模板策略，保证报告不空。
# 另有「覆盖率校验」：趋势类结果被模型擅自加日期过滤收窄时，补查全量月份。
import re

from agents import toolkit, react

_YEAR = re.compile(r"(20\d{2})")
_COMPLETED = re.compile(r"status\s*=\s*'?completed'?", re.I)
_ORDERS_TBL = re.compile(r"\borders\b", re.I)

# 技能 → 兜底 SQL 模板（离线运行与在线失败回退时使用）
_SKILL_SQL = {
    "overview": ("SELECT COUNT(*) AS order_count, ROUND(SUM(amount),2) AS revenue, "
                 "ROUND(AVG(amount),2) AS aov FROM orders WHERE status='completed'"),
    "revenue-trend": ("SELECT substr(order_date,1,7) AS month, ROUND(SUM(amount),2) AS revenue, "
                      "ROUND((SUM(amount) - LAG(SUM(amount)) OVER (ORDER BY substr(order_date,1,7))) "
                      "* 100.0 / LAG(SUM(amount)) OVER (ORDER BY substr(order_date,1,7)), 1) AS mom_pct "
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


def _bound_tools(tenant_id: str) -> dict:
    """按租户绑定工具：模型无法通过参数改写 tenant_id（wrapper 不接受该参数）。"""
    def run_sql(sql, limit=500):
        return toolkit.run_sql(sql, limit=limit, tenant_id=tenant_id)

    def list_schema():
        return toolkit.list_schema(tenant_id=tenant_id)

    def run_python(code):
        return toolkit.run_python(code)

    return {"run_sql": run_sql, "run_python": run_python, "list_schema": list_schema}


def trend_truncated(question: str, rows: list, span: tuple[int, str, str]) -> bool:
    """纯函数：趋势结果是否短于「问题里那个时间范围」应有的月份数。

    预期行数由问题提到的年份与数据实际覆盖年份取交集算出，不依赖模型怎么写 SQL：
    「2025 年的趋势」预期 12 行，「近两年」预期全量，「2024 年以来」至少覆盖 2024 全年。
    """
    months, lo, hi = span
    if not rows or months <= 0:
        return False
    years = sorted({int(y) for y in _YEAR.findall(question or "")})
    if years:
        start = max(years[0], int(lo[:4]))
        end = min(years[-1], int(hi[:4]))
        if end < start:
            return False                  # 问的年份不在数据范围内，不该拿全量去顶
        expected = min(months, (end - start + 1) * 12)
    else:
        expected = months
    return len(rows) < expected


def missing_completed_filter(sql: str | None) -> bool:
    """纯函数：查了订单表却没加 `status='completed'`，口径必定被退款/取消单污染。"""
    if not sql or not _ORDERS_TBL.search(sql):
        return False
    return not _COMPLETED.search(sql)


def _rerun_template(sub, name, schema, guide, tools, min_rows: int = 0):
    """按技能模板重查一次；行数不达标或无模板时返回 None。"""
    tpl = _SKILL_SQL.get(name)
    if not tpl:
        return None
    res, rows, cols, sql, err = _run(sub, schema, guide, tools,
                                     react.ScriptedPolicy(tpl), False)
    return (res, rows, cols, sql, err) if len(rows) >= min_rows and rows else None


def _db_span(tenant_id: str) -> tuple[int, str, str]:
    """库内完成订单的 (月份数, 最早月, 最晚月)，作为趋势覆盖率的基准。"""
    try:
        r = toolkit.run_sql(
            "SELECT COUNT(DISTINCT substr(order_date,1,7)) AS n, "
            "MIN(substr(order_date,1,7)) AS lo, MAX(substr(order_date,1,7)) AS hi "
            "FROM orders WHERE status='completed'", tenant_id=tenant_id)
        row = (r.get("rows") or [{}])[0]
        return int(row.get("n") or 0), str(row.get("lo") or ""), str(row.get("hi") or "")
    except Exception:
        return 0, "", ""


def investigate(sub: dict, schema: str, skill: dict | None, llm=None, verbose: bool = True,
                tenant_id: str = "demo", sem: str = "", ctx: dict | None = None) -> dict:
    """sem 为语义层口径块（与本技能正文一起注入），ctx 为断言用的基准快照。"""
    name = sub["skill"]
    guide = "\n\n".join(x for x in (sem, skill["body"] if skill else "") if x)
    online = llm is not None and getattr(llm, "online", False)
    degraded = False
    coverage_fixed = False
    tools = _bound_tools(tenant_id)

    if name != "overview" and online:
        res, rows, cols, used_sql, err = _run(sub, schema, guide, tools,
                                              react.LLMPolicy(llm, schema=schema, guide=guide), verbose)
        if not rows:
            # LLM 失败/无结果 → 降级到确定性模板
            if verbose:
                print("  [降级] LLM 未产出有效结果，回退模板策略")
            degraded = True
            res, rows, cols, used_sql, err = _run(sub, schema, guide, tools,
                                                  react.ScriptedPolicy(_SKILL_SQL.get(name)), verbose)
        reason, need_longer = None, False
        if name == "revenue-trend" and trend_truncated(
                sub["sub_question"], rows, _db_span(tenant_id)):
            reason, need_longer = f"趋势仅 {len(rows)} 个月，序列被截断", True
        elif missing_completed_filter(used_sql):
            reason = "SQL 缺少 status='completed' 口径"
        if reason:
            # 用技能模板重查一次：口径与覆盖都以技能约定为准，不让下游拿错数下结论
            fixed = _rerun_template(sub, name, schema, guide, tools, min_rows=len(rows) + 1 if need_longer else 0)
            if fixed:
                if verbose:
                    print(f"  [口径/覆盖修正] {reason} → 按技能模板重查 {len(fixed[1])} 行")
                res, rows, cols, used_sql, err = fixed
                degraded = True
                coverage_fixed = True
    else:
        res, rows, cols, used_sql, err = _run(sub, schema, guide, tools,
                                              react.ScriptedPolicy(_SKILL_SQL.get(name)), verbose)

    final = res.get("final", {})
    if rows:
        try:
            summary = _summarize(name, rows)
        except (KeyError, TypeError, ValueError):
            # 在线 SQL 的列别名不固定；摘要失败时回退技能模板，避免丢掉已取到的行
            tpl = _SKILL_SQL.get(name)
            if tpl:
                res2, rows2, cols2, sql2, err2 = _run(
                    sub, schema, guide, tools, react.ScriptedPolicy(tpl), False)
                if rows2:
                    res, rows, cols, used_sql, err = res2, rows2, cols2, sql2, err2
                    degraded = True
            summary = _safe_summary(name, rows, cols)
        from enterprise.redact import mask_rows
        rows = mask_rows(rows, cols)          # 敏感列对下游（报告/前端）掩码
    else:
        summary = f"未取得数据（{err}）" if err else (final.get("answer") or "无数据")

    return {
        "sub_question": sub["sub_question"], "skill": name, "sql": used_sql,
        "columns": cols, "rows": rows, "summary": summary,
        "steps": res["step_count"], "stopped": res["stopped"], "degraded": degraded,
        "coverage_fixed": coverage_fixed,
    }


def _run(sub, schema, guide, tools, policy, verbose):
    res = react.run_react(sub["sub_question"], tools, policy, max_steps=8, verbose=verbose)
    rows, cols, used_sql, err = _extract(res)
    return res, rows, cols, used_sql, err


def _extract(res):
    """取「最后一条成功的 run_sql 观察」作为数据，兼容多步/自纠错过程。"""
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
    return rows, cols, used_sql, err


def _summarize(skill: str, rows: list) -> str:
    if not rows:
        return "无数据"
    if skill == "revenue-trend":
        first, last = rows[0]["revenue"], rows[-1]["revenue"]
        peak = max(rows, key=lambda r: r["revenue"])
        growth = (last - first) / first * 100 if first else 0
        txt = (f"{rows[0]['month']} 至 {rows[-1]['month']} 营收由 ¥{first:,.0f} 变为 ¥{last:,.0f}，"
               f"累计变化 {growth:.1f}%，峰值月 {peak['month']}（¥{peak['revenue']:,.0f}）")
        # 同环比是高频追问点：能算就直接给数，别让报告只停留在累计变化
        mom = rows[-1].get("mom_pct")
        if isinstance(mom, (int, float)):
            txt += f"，最新月环比 {mom:+.1f}%"
        if len(rows) >= 13 and rows[-13]["revenue"]:
            yoy = (last - rows[-13]["revenue"]) / rows[-13]["revenue"] * 100
            txt += f"，同比 {yoy:+.1f}%"
        return txt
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


def _safe_summary(skill: str, rows: list, cols: list) -> str:
    try:
        return _summarize(skill, rows)
    except (KeyError, TypeError, ValueError):
        keys = "、".join(str(c) for c in (cols or list(rows[0]))[:8])
        return f"已取得 {len(rows)} 行数据（字段：{keys}）"
