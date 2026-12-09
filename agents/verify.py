# 结果不变量校验：只判断「查询结果是否自洽」，不看 SQL 怎么写。
#
# 为什么不能看 SQL：语义级错误（漏 status 过滤、JOIN 一对多放大、把件数当金额、
# 时间窗被截断）SQL 完全合法、不抛异常，只能靠结果与总量/跨度的一致性发现。
# 文本匹配看似便宜，但模型换个 JOIN 写法就绕过（\borders\b 匹配不到 order_items）。
#
# 四个不变量：
#   1. conservation  分维度合计必须回到总量（本数据实测四维 Δ=0，可精确校验）
#   2. magnitude     合计与总量的比值同时管住「量纲错」和「口径超集」
#   3. coverage      趋势行数必须覆盖问题提到的时间范围与数据跨度的交集
#   4. count         概览的单数必须等于总量单数
#
# 输出里的 hint 是「定向重写」的输入：告诉修复者偏差的方向与量级，
# 而不是把报错原文丢回去让它猜。

TOL = 0.005                              # 合计相对容差（实测 Δ=0，留浮点/四舍五入余量）
_DIM_SKILLS = {"category-breakdown", "region-analysis", "revenue-trend"}
_YEAR = __import__("re").compile(r"(20\d{2})")


def check(skill: str, rows: list, ctx: dict, question: str = "") -> list:
    """返回问题列表 [{code, detail, hint}]；空列表表示通过。

    ctx 由调用方从库里取一次真值快照传入：
      {"total_revenue": 3476085.0, "total_count": 434, "span": (24, "2024-01", "2025-12")}
    """
    if not rows:
        return [{"code": "empty", "detail": "结果为空",
                 "hint": "过滤条件可能过严，或表/列名写错"}]

    out = []
    total = float(ctx.get("total_revenue") or 0)

    if total > 0 and skill in _DIM_SKILLS:
        col, missing = _revenue_col(rows)
        if missing:
            out.append({"code": "no_revenue_col",
                        "detail": f"结果缺少金额列（现有列：{_cols(rows)}）",
                        "hint": "金额列应命名为 revenue，值为 SUM(金额字段)"})
        elif col:
            sub = sum(_num(r.get(col)) for r in rows)
            ratio = sub / total
            if abs(ratio - 1) > TOL:
                out.append(_deviation(ratio, sub, total))

    if skill == "overview" and total > 0:
        row = rows[0]
        ratio = _num(row.get("revenue")) / total
        if abs(ratio - 1) > TOL:
            out.append(_deviation(ratio, _num(row.get("revenue")), total))
        want = ctx.get("total_count")
        got = row.get("order_count")
        if want and got is not None and int(_num(got)) != int(want):
            out.append({"code": "count_mismatch",
                        "detail": f"订单数 {int(_num(got))}，应为 {int(want)}",
                        "hint": "订单数偏大通常是没排除退款/取消单（status='completed'）"})

    if skill == "revenue-trend":
        months = (ctx.get("span") or (0, "", ""))[0]
        if coverage_short(question, rows, ctx.get("span")):
            out.append({"code": "coverage_short",
                        "detail": f"仅 {len(rows)} 个月，数据覆盖 {months} 个月",
                        "hint": "不要额外加日期下界或 LIMIT，按全量月份聚合"})

    return out


def _deviation(ratio: float, sub: float, total: float) -> dict:
    """按偏差方向给出不同诊断——方向决定修复动作，混在一起就等于没提示。"""
    pct = ratio * 100
    if ratio > 1 + TOL:
        return {"code": "sum_exceeds",
                "detail": f"合计 {sub:,.0f}，为总量的 {pct:.0f}%",
                "hint": "合计超出总量：多半是漏了 status='completed'，或 JOIN 明细表造成一对多放大"}
    if ratio < 0.1:
        return {"code": "scale_error",
                "detail": f"合计 {sub:,.0f}，仅为总量的 {pct:.1f}%",
                "hint": "量级差两个数量级以上：可能把件数/行数当成了金额，应 SUM(金额×数量)"}
    return {"code": "sum_short",
            "detail": f"合计 {sub:,.0f}，为总量的 {pct:.0f}%",
            "hint": "合计偏低：口径被收窄，检查是否多加了过滤条件"}


def coverage_short(question: str, rows: list, span) -> bool:
    """趋势行数是否少于「问题时间范围 ∩ 数据跨度」应有的月份数。

    纯函数，不依赖 SQL 写法——模型换个日期过滤写法也绕不过去。
    """
    if not span:
        return False
    months, lo, hi = span
    if not months or not rows:
        return False
    years = sorted({int(y) for y in _YEAR.findall(question or "")})
    if years and lo and hi:
        start, end = max(years[0], int(lo[:4])), min(years[-1], int(hi[:4]))
        if end < start:
            return False                   # 问的年份不在数据范围内，不该拿全量去顶
        expected = min(months, (end - start + 1) * 12)
    else:
        expected = months
    return len(rows) < expected


def _revenue_col(rows: list):
    """找到金额列；返回 (列名, 是否缺少)。列名不固定时判为缺少，交由 hint 提示改名。"""
    for cand in ("revenue", "amount", "total", "sales", "gmv"):
        for k in rows[0]:
            if str(k).lower() == cand:
                return k, False
    return None, True


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _cols(rows: list) -> str:
    return "、".join(str(k) for k in rows[0])
