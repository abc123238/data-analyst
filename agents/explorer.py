# 探查子智能体：每个子问题跑一个独立的 tool-calling 循环（上下文隔离）。
# 容错：在线 LLM 未产出有效数据时，自动降级到确定性模板策略，保证报告不空。
# 修复闭环：结果断言发现语义错 → 带偏差定位定向重写 → 复查 → 仍不自洽才按模板兜底。
#   「重写」与「兜底」分开记账（repair_mode），否则模板会把自纠错率伪装成 100%。

from agents import react, toolkit, verify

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
    """兼容入口：趋势覆盖判定已收敛到 verify.coverage_short，避免两套实现漂移。"""
    return verify.coverage_short(question, rows, span)


_REWRITE_SYS = '你是 SQL 修复器。只输出 JSON：{"sql":"..."}，不要任何解释。'


def _check(skill: str, rows: list, ctx: dict, question: str) -> list:
    """结果断言；校验器自身异常不得影响主流程，按「无问题」处理。"""
    try:
        return verify.check(skill, rows, ctx, question)
    except Exception:
        return []


def _rewrite(sub: dict, schema: str, guide: str, tools: dict, llm,
             prev_sql: str | None, rows: list, issues: list):
    """带偏差定位让模型重写一次；返回 (res, rows, cols, sql, err) 或 None。

    只做一次、只给偏差方向——研究结论是模型能修但诊断不了，
    所以诊断由 verify 负责，模型只负责照定位改。
    """
    chat = getattr(llm, "chat", None)
    if chat is None or not prev_sql:
        return None                      # 假模型/无上一版 SQL 时跳过，走模板兜底
    hints = "；".join(i["hint"] for i in issues)
    user = f"问题：{sub['sub_question']}\n\n表结构：\n{schema}\n\n"
    if guide:
        user += f"口径要求：\n{guide}\n\n"
    user += (f"上一版 SQL：\n{prev_sql}\n\n实际返回（前 2 行）：{rows[:2]}\n\n"
             f"自检不通过：{hints}\n\n请改写为能正确回答该问题的只读 SQL。")
    try:
        text = chat(_REWRITE_SYS, user, temperature=0.0)
    except Exception:
        return None
    obj = react.extract_json(text or "") or {}
    sql = str(obj.get("sql") or "").strip() if isinstance(obj, dict) else ""
    if not sql:
        return None
    obs = tools["run_sql"](sql)
    if not obs.get("ok"):
        return None
    res = {"steps": [], "final": {"answer": "rewritten"},
           "stopped": "rewritten", "step_count": 1}
    return res, obs.get("rows") or [], obs.get("columns") or [], sql, None


def _truth(tenant_id: str) -> dict:
    """断言基准：只有内置零售库才有业务真值，其它库返回零值（跳过守恒校验）。

    走统一分流入口，避免未显式传 ctx 的调用方（自测、回放）在外部库上
    仍然拿到「总营收」这类零售口径，把不相干的断言塞进结果校验。
    """
    try:
        import config
        from semantics import context as sem_context
        return sem_context.truth_context(tenant_id, config.analytics_path())
    except Exception:
        return {"total_revenue": 0.0, "total_count": 0, "span": (0, "", "")}


def _needs_more(issues: list) -> bool:
    """覆盖不足时需要「更多行」的模板，而不是任意模板。"""
    return any(i.get("code") == "coverage_short" for i in issues)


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
                tenant_id: str = "demo", sem: str = "", ctx: dict | None = None,
                protocol: str = "json") -> dict:
    """sem 为语义层口径块（与本技能正文一起注入），ctx 为断言用的基准快照。

    protocol="json" 为默认文本动作协议；"native" 走原生 function calling（A/B 用）。
    """
    name = sub["skill"]
    guide = "\n\n".join(x for x in (sem, skill["body"] if skill else "") if x)
    online = llm is not None and getattr(llm, "online", False)
    degraded = False
    coverage_fixed = False
    repair_mode = "none"
    tools = _bound_tools(tenant_id)
    ctx = ctx if ctx is not None else _truth(tenant_id)

    if name == "free-query" and not online:
        # 外部数据集没有任何预置 SQL 模板，离线时不能凭空猜一条查询。
        # 明确降级，好过把 None 丢给 run_sql 制造一条看不懂的报错。
        return {"sub_question": sub["sub_question"], "skill": name, "sql": None,
                "columns": [], "rows": [],
                "summary": "外部数据集需在线模型按表结构与列口径生成 SQL（离线无预置模板）",
                "steps": 0, "stopped": "offline_external", "degraded": True,
                "coverage_fixed": False, "repair_mode": "none"}

    if name != "overview" and online:
        policy = (react.NativeToolPolicy if protocol == "native" else react.LLMPolicy)(
            llm, schema=schema, guide=guide)
        res, rows, cols, used_sql, err = _run(sub, schema, guide, tools, policy, verbose)
        if not rows:
            # LLM 失败/无结果 → 降级到确定性模板
            if verbose:
                print("  [降级] LLM 未产出有效结果，回退模板策略")
            degraded = True
            res, rows, cols, used_sql, err = _run(sub, schema, guide, tools,
                                                  react.ScriptedPolicy(_SKILL_SQL.get(name) or ""), verbose)

        # free-query 走的是外部库：没有总量/跨度真值，也没有模板可兜底，
        # 断言里只剩「结果为空」一条，触发重写闭环没有收益，直接采用结果。
        issues = ([] if name == "free-query"
                  else _check(name, rows, ctx, sub["sub_question"]))
        if issues:
            if verbose:
                print("  [断言] " + "；".join(i["detail"] for i in issues))
            # 先让模型照偏差定位改一次；改好且复查通过才算「修复」
            got = _rewrite(sub, schema, guide, tools, llm, used_sql, rows, issues)
            if got and not _check(name, got[1], ctx, sub["sub_question"]):
                res, rows, cols, used_sql, err = got
                degraded, repair_mode, coverage_fixed = True, "repaired", True
                if verbose:
                    print(f"  [定向重写] 已修正，{len(rows)} 行")
            else:
                # 重写失败或仍不自洽 → 按技能模板兜底（记 fellback，不算模型修复）
                fixed = _rerun_template(sub, name, schema, guide, tools,
                                        min_rows=len(rows) + 1 if _needs_more(issues) else 0)
                if fixed:
                    res, rows, cols, used_sql, err = fixed
                    degraded, repair_mode, coverage_fixed = True, "fellback", True
                    if verbose:
                        print(f"  [模板兜底] {issues[0]['code']} → 按技能口径重查 {len(rows)} 行")
    else:
        res, rows, cols, used_sql, err = _run(sub, schema, guide, tools,
                                              react.ScriptedPolicy(_SKILL_SQL.get(name) or ""), verbose)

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
        "coverage_fixed": coverage_fixed, "repair_mode": repair_mode,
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
    # free-query：列名由模型自定，无法套固定口径；给通用可读摘要，不把 dict 原样丢进报告
    first = rows[0]
    head = "，".join(f"{k}={v}" for k, v in list(first.items())[:6])
    return f"共 {len(rows)} 行；首行 {head}"


def _safe_summary(skill: str, rows: list, cols: list) -> str:
    try:
        return _summarize(skill, rows)
    except (KeyError, TypeError, ValueError):
        keys = "、".join(str(c) for c in (cols or list(rows[0]))[:8])
        return f"已取得 {len(rows)} 行数据（字段：{keys}）"
