# SQL 自纠错能力基准：三层指标，不再用「作者预先写好的修复序列」冒充修复率。
#
# 第 1 层 检出（离线）：语义变异集上算召回，正确 SQL 上算误报。
#   语义错误 SQL 合法、不抛异常，「能不能发现」才是能力所在；只看 SQL 文本会漏。
# 第 2 层 定向重写（在线）：把检出器给出的偏差方向喂给模型重写，复查 + 真值双判定。
# 第 3 层 对照（在线）：同一条错 SQL 不给偏差提示（盲改）。差值 = 自检信号的贡献。
#
# 运行：python -m eval.selfcheck_bench            检出 + 修复（需 LLM_API_KEY）
#       python -m eval.selfcheck_bench --offline  只跑检出层，无外部依赖
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from agents import explorer, toolkit, verify
from eval import truths

# 语义变异：与真实线上事故同源，SQL 合法可执行，结果错但不报错
_MUTATIONS = [
    ("截断:日期下界", "看看月度营收趋势", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, SUM(amount) AS revenue FROM orders "
     "WHERE status='completed' AND order_date>='2025-09-01' GROUP BY month"),
    ("截断:LIMIT", "看看月度营收趋势", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, SUM(amount) AS revenue FROM orders "
     "WHERE status='completed' GROUP BY month LIMIT 6"),
    ("口径:漏completed(区域)", "哪个地区贡献营收最高", "region-analysis",
     "SELECT c.region AS region, SUM(o.amount) AS revenue FROM orders o "
     "JOIN customers c USING(customer_id) GROUP BY c.region"),
    ("口径:漏completed(品类)", "各品类销售占比", "category-breakdown",
     "SELECT p.category AS category, SUM(oi.quantity*oi.unit_price) AS revenue "
     "FROM order_items oi JOIN products p USING(product_id) GROUP BY p.category"),
    ("量纲:件数当金额", "各品类销售占比", "category-breakdown",
     "SELECT p.category AS category, SUM(oi.quantity) AS revenue FROM order_items oi "
     "JOIN products p USING(product_id) JOIN orders o USING(order_id) "
     "WHERE o.status='completed' GROUP BY p.category"),
    ("量纲:COUNT当营收", "看看月度营收趋势", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, COUNT(*) AS revenue FROM orders "
     "WHERE status='completed' GROUP BY month"),
    ("重复:JOIN明细", "哪个地区贡献营收最高", "region-analysis",
     "SELECT c.region AS region, SUM(o.amount) AS revenue FROM orders o "
     "JOIN customers c USING(customer_id) JOIN order_items oi USING(order_id) "
     "WHERE o.status='completed' GROUP BY c.region"),
    ("口径:概览含退款", "公司整体经营概况", "overview",
     "SELECT COUNT(*) AS order_count, SUM(amount) AS revenue FROM orders"),
]

# 正确查询：检测器一旦在这里告警，就是误报——误报会触发无意义重试，比漏报更伤可用性
_CONTROLS = [
    ("公司整体经营概况", "overview", explorer._SKILL_SQL["overview"]),
    ("看看月度营收趋势", "revenue-trend", explorer._SKILL_SQL["revenue-trend"]),
    ("各品类销售占比", "category-breakdown", explorer._SKILL_SQL["category-breakdown"]),
    ("哪个地区贡献营收最高", "region-analysis", explorer._SKILL_SQL["region-analysis"]),
]

_SYS = '你是 SQL 修复器。只输出 JSON：{"sql":"..."}，不要任何解释。'


def _ctx() -> dict:
    t = truths.build()
    return {"total_revenue": t["revenue"], "total_count": t["count"],
            "span": explorer._db_span("demo")}


def _run(sql: str):
    r = toolkit.run_sql(sql)
    return bool(r.get("ok")), r.get("rows") or [], r.get("error")


def _truth_ok(skill: str, rows: list, t: dict) -> bool:
    """与真值逐项比对：自洽不等于正确，必须双判定。"""
    def close(got, want):
        return len(got) == len(want) and all(abs(got.get(k, -1e12) - v) < 1.0
                                             for k, v in want.items())
    if not rows:
        return False
    if skill == "revenue-trend":
        return close({r["month"]: r["revenue"] for r in rows}, t["months"])
    if skill == "category-breakdown":
        return close({r["category"]: r["revenue"] for r in rows}, t["cats"])
    if skill == "region-analysis":
        return close({r["region"]: r["revenue"] for r in rows}, t["regions"])
    r = rows[0]
    return (abs(float(r.get("revenue") or -1) - t["revenue"]) < 1
            and int(r.get("order_count") or -1) == t["count"])


def detect(ctx: dict) -> dict:
    """第 1 层：只用结果不变量，不看 SQL 写法。"""
    tp = fn = 0
    detail = []
    for name, q, skill, sql in _MUTATIONS:
        ok, rows, _ = _run(sql)
        issues = verify.check(skill, rows, ctx, q)
        tp += bool(issues)
        detail.append((name, [i["code"] for i in issues], ok))
    fp = 0
    for q, skill, sql in _CONTROLS:
        ok, rows, _ = _run(sql)
        fp += bool(verify.check(skill, rows, ctx, q))
    return {"recall": tp, "n": len(_MUTATIONS), "fp": fp, "ctrl": len(_CONTROLS),
            "detail": detail}


def repair(ctx: dict, t: dict, llm, use_hint: bool) -> int:
    """第 2/3 层：模型重写一次；use_hint=False 为盲改对照。"""
    from agents import react
    schema = toolkit.list_schema()["schema"]
    ok_n = 0
    for name, q, skill, sql in _MUTATIONS:
        _, rows, _ = _run(sql)
        issues = verify.check(skill, rows, ctx, q)
        user = (f"表结构：\n{schema}\n\nSQL：\n{sql}\n\n实际返回（前 2 行）：{rows[:2]}\n")
        if use_hint:
            user += "\n自检不通过：" + "；".join(i["hint"] for i in issues) + "\n"
        user += "\n请改写为能正确回答该口径的只读 SQL。"
        j = react.extract_json(llm.chat(_SYS, user, temperature=0.0) or "") or {}
        new = str(j.get("sql") or "").strip() if isinstance(j, dict) else ""
        good, rows2, _ = _run(new) if new else (False, [], None)
        passed = bool(good and not verify.check(skill, rows2, ctx, q)
                      and _truth_ok(skill, rows2, t))
        ok_n += passed
        print(f"    {'改对' if passed else '未过'} {name}")
    return ok_n


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    ctx, t = _ctx(), truths.build()
    d = detect(ctx)
    print(f"① 检出层：召回 {d['recall']}/{d['n']}，误报 {d['fp']}/{d['ctrl']}")
    for name, codes, exec_ok in d["detail"]:
        print(f"    {'HIT ' if codes else 'MISS'} {name:<24} {','.join(codes) or '-'}")

    if "--offline" in argv:
        print("\n（--offline：跳过在线修复层）")
        return 0 if d["recall"] == d["n"] and d["fp"] == 0 else 1

    from llm.client import LLM
    llm = LLM()
    if not llm.online:
        print("\n未配置 LLM_API_KEY，跳过修复层。")
        return 0 if d["recall"] == d["n"] and d["fp"] == 0 else 1

    print("\n② 定向重写（检出器给偏差方向）")
    hint_ok = repair(ctx, t, llm, use_hint=True)
    print("\n③ 盲改对照（不给偏差）")
    blind_ok = repair(ctx, t, llm, use_hint=False)
    n = len(_MUTATIONS)
    print(f"\n检出→重写改对：{hint_ok}/{n} = {hint_ok/n*100:.0f}%")
    print(f"盲改对照：      {blind_ok}/{n} = {blind_ok/n*100:.0f}%")
    print(f"自检信号增益：  +{(hint_ok-blind_ok)/n*100:.0f}pt")
    return 0 if hint_ok == n and d["fp"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
