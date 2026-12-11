# SQL 自纠错能力基准：三层指标，不再用「作者预先写好的修复序列」冒充修复率。
#
# 第 1 层 检出（离线）：24 条语义变异上算召回，12 条正确 SQL 上算误报；
#   比例附 Wilson 95% 置信区间——小样本下 24/24 的下界也只有约 86%，不能写成 100%。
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

_FAMILY = {"trunc": "截断", "scope": "口径", "scale": "量纲", "dup": "重复",
           "contract": "契约", "count": "计数", "empty": "空结果"}

# 语义变异：与真实线上事故同源，SQL 合法可执行，结果错但不报错。
# (错误族, 名称, 问题, 技能, SQL)；错误族用于混淆矩阵。
_MUTATIONS = [
    ("trunc", "截断:日期下界", "看看月度营收趋势", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, SUM(amount) AS revenue FROM orders "
     "WHERE status='completed' AND order_date>='2025-09-01' GROUP BY month"),
    ("trunc", "截断:LIMIT", "看看月度营收趋势", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, SUM(amount) AS revenue FROM orders "
     "WHERE status='completed' GROUP BY month LIMIT 6"),
    ("scope", "口径:漏completed(区域)", "哪个地区贡献营收最高", "region-analysis",
     "SELECT c.region AS region, SUM(o.amount) AS revenue FROM orders o "
     "JOIN customers c USING(customer_id) GROUP BY c.region"),
    ("scope", "口径:漏completed(品类)", "各品类销售占比", "category-breakdown",
     "SELECT p.category AS category, SUM(oi.quantity*oi.unit_price) AS revenue "
     "FROM order_items oi JOIN products p USING(product_id) GROUP BY p.category"),
    ("scale", "量纲:件数当金额", "各品类销售占比", "category-breakdown",
     "SELECT p.category AS category, SUM(oi.quantity) AS revenue FROM order_items oi "
     "JOIN products p USING(product_id) JOIN orders o USING(order_id) "
     "WHERE o.status='completed' GROUP BY p.category"),
    ("scale", "量纲:COUNT当营收", "看看月度营收趋势", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, COUNT(*) AS revenue FROM orders "
     "WHERE status='completed' GROUP BY month"),
    ("dup", "重复:JOIN明细", "哪个地区贡献营收最高", "region-analysis",
     "SELECT c.region AS region, SUM(o.amount) AS revenue FROM orders o "
     "JOIN customers c USING(customer_id) JOIN order_items oi USING(order_id) "
     "WHERE o.status='completed' GROUP BY c.region"),
    ("scope", "口径:概览含退款", "公司整体经营概况", "overview",
     "SELECT COUNT(*) AS order_count, SUM(amount) AS revenue FROM orders"),
    ("trunc", "截断:日期上界", "看看月度营收趋势", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, SUM(amount) AS revenue FROM orders "
     "WHERE status='completed' AND order_date<='2024-06-30' GROUP BY month"),
    ("trunc", "截断:仅2025", "看看月度营收趋势", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, SUM(amount) AS revenue FROM orders "
     "WHERE status='completed' AND order_date>='2025-01-01' GROUP BY month"),
    ("trunc", "截断:LIMIT12倒序", "看看月度营收趋势", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, SUM(amount) AS revenue FROM orders "
     "WHERE status='completed' GROUP BY month ORDER BY month DESC LIMIT 12"),
    ("trunc", "截断:季度聚合", "看看月度营收趋势", "revenue-trend",
     "SELECT strftime('%Y',order_date)||'-Q'||"
     "((CAST(strftime('%m',order_date) AS INTEGER)-1)/3+1) AS month, "
     "SUM(amount) AS revenue FROM orders WHERE status='completed' GROUP BY month"),
    ("scope", "口径:趋势漏completed", "看看月度营收趋势", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, SUM(amount) AS revenue FROM orders "
     "GROUP BY month"),
    ("dup", "重复:品类SUM订单额", "各品类销售占比", "category-breakdown",
     "SELECT p.category AS category, SUM(o.amount) AS revenue FROM order_items oi "
     "JOIN products p USING(product_id) JOIN orders o USING(order_id) "
     "WHERE o.status='completed' GROUP BY p.category"),
    ("scope", "口径:区域仅两区", "哪个地区贡献营收最高", "region-analysis",
     "SELECT c.region AS region, SUM(o.amount) AS revenue FROM orders o "
     "JOIN customers c USING(customer_id) WHERE o.status='completed' "
     "AND c.region IN ('华南','华东') GROUP BY c.region"),
    ("scope", "口径:品类单类", "各品类销售占比", "category-breakdown",
     "SELECT p.category AS category, SUM(oi.quantity*oi.unit_price) AS revenue "
     "FROM order_items oi JOIN products p USING(product_id) "
     "JOIN orders o USING(order_id) WHERE o.status='completed' "
     "AND p.category='数码' GROUP BY p.category"),
    ("scale", "量纲:区域AVG", "哪个地区贡献营收最高", "region-analysis",
     "SELECT c.region AS region, AVG(o.amount) AS revenue FROM orders o "
     "JOIN customers c USING(customer_id) WHERE o.status='completed' GROUP BY c.region"),
    ("scale", "量纲:订单数当营收", "公司整体经营概况", "overview",
     "SELECT COUNT(*) AS order_count, COUNT(*) AS revenue FROM orders "
     "WHERE status='completed'"),
    ("contract", "契约:金额列别名amt", "各品类销售占比", "category-breakdown",
     "SELECT p.category AS category, SUM(oi.quantity*oi.unit_price) AS amt "
     "FROM order_items oi JOIN products p USING(product_id) "
     "JOIN orders o USING(order_id) WHERE o.status='completed' GROUP BY p.category"),
    ("contract", "契约:金额列别名rev", "看看月度营收趋势", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, SUM(amount) AS rev FROM orders "
     "WHERE status='completed' GROUP BY month"),
    ("count", "计数:去重客户数", "公司整体经营概况", "overview",
     "SELECT COUNT(DISTINCT customer_id) AS order_count, SUM(amount) AS revenue, "
     "AVG(amount) AS aov FROM orders WHERE status='completed'"),
    ("empty", "空结果:状态paid", "各品类销售占比", "category-breakdown",
     "SELECT p.category AS category, SUM(oi.quantity*oi.unit_price) AS revenue "
     "FROM order_items oi JOIN products p USING(product_id) "
     "JOIN orders o USING(order_id) WHERE o.status='paid' GROUP BY p.category"),
    ("trunc", "截断:HAVING砍月份", "看看月度营收趋势", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, SUM(amount) AS revenue FROM orders "
     "WHERE status='completed' GROUP BY month HAVING SUM(amount)>150000"),
    ("count", "计数:明细行数当订单数", "公司整体经营概况", "overview",
     "SELECT COUNT(*) AS order_count, SUM(oi.quantity*oi.unit_price) AS revenue "
     "FROM order_items oi JOIN orders o USING(order_id) WHERE o.status='completed'"),
]

# 正确查询：检测器一旦在这里告警，就是误报——误报会触发无意义重试，比漏报更伤可用性。
# 除 4 条技能模板外，另加 8 条「写法不同但语义正确」的变体，防止检测器靠 SQL 文本碰巧过关。
_CONTROLS = [
    ("模板:overview", "overview", explorer._SKILL_SQL["overview"]),
    ("模板:revenue-trend", "revenue-trend", explorer._SKILL_SQL["revenue-trend"]),
    ("模板:category", "category-breakdown", explorer._SKILL_SQL["category-breakdown"]),
    ("模板:region", "region-analysis", explorer._SKILL_SQL["region-analysis"]),
    ("overview:非退款", "overview",
     "SELECT COUNT(*) AS order_count, ROUND(SUM(amount),2) AS revenue, "
     "ROUND(AVG(amount),2) AS aov FROM orders WHERE status!='refunded'"),
    ("trend:strftime倒序", "revenue-trend",
     "SELECT strftime('%Y-%m',order_date) AS month, ROUND(SUM(amount),2) AS revenue "
     "FROM orders WHERE status='completed' GROUP BY month ORDER BY month DESC"),
    ("category:子查询预聚合", "category-breakdown",
     "SELECT p.category AS category, ROUND(SUM(x.amt),2) AS revenue FROM products p "
     "JOIN (SELECT oi.product_id, oi.quantity*oi.unit_price AS amt FROM order_items oi "
     "JOIN orders o USING(order_id) WHERE o.status='completed') x USING(product_id) "
     "GROUP BY p.category ORDER BY revenue DESC"),
    ("region:IN升序", "region-analysis",
     "SELECT c.region AS region, ROUND(SUM(o.amount),2) AS revenue FROM orders o "
     "JOIN customers c USING(customer_id) WHERE o.status IN ('completed') "
     "GROUP BY c.region ORDER BY revenue"),
    ("trend:显式BETWEEN", "revenue-trend",
     "SELECT substr(order_date,1,7) AS month, ROUND(SUM(amount),2) AS revenue "
     "FROM orders WHERE status='completed' "
     "AND order_date BETWEEN '2024-01-01' AND '2025-12-31' GROUP BY month ORDER BY month"),
    ("category:金额别名amount", "category-breakdown",
     "SELECT p.category AS category, ROUND(SUM(oi.quantity*oi.unit_price),2) AS amount "
     "FROM order_items oi JOIN products p USING(product_id) "
     "JOIN orders o USING(order_id) WHERE o.status='completed' GROUP BY p.category"),
    ("region:明细路径", "region-analysis",
     "SELECT c.region AS region, ROUND(SUM(oi.quantity*oi.unit_price),2) AS revenue "
     "FROM orders o JOIN customers c USING(customer_id) "
     "JOIN order_items oi USING(order_id) WHERE o.status='completed' "
     "GROUP BY c.region ORDER BY revenue DESC"),
    ("overview:日期范围", "overview",
     "SELECT COUNT(*) AS order_count, ROUND(SUM(amount),2) AS revenue, "
     "ROUND(AVG(amount),2) AS aov FROM orders "
     "WHERE status='completed' AND order_date>='2024-01-01'"),
]

_SYS = '你是 SQL 修复器。只输出 JSON：{"sql":"..."}，不要任何解释。'


def wilson_ci(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """二项比例的 Wilson 置信区间；小样本与极端比例（0/24、24/24）下比正态近似可靠。"""
    if n <= 0:
        return (0.0, 0.0)
    p = k / n
    den = 1 + z * z / n
    center = (p + z * z / (2 * n)) / den
    margin = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / den
    return (max(0.0, center - margin), min(1.0, center + margin))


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
    """第 1 层：只用结果不变量，不看 SQL 写法；另给错误族混淆矩阵与 Wilson 区间。"""
    tp = 0
    detail = []
    by_family: dict[str, dict] = {}
    for family, name, q, skill, sql in _MUTATIONS:
        ok, rows, _ = _run(sql)
        codes = [i["code"] for i in verify.check(skill, rows, ctx, q)]
        tp += bool(codes)
        detail.append({"family": family, "name": name, "codes": codes, "exec_ok": ok})
        fam = by_family.setdefault(family, {"n": 0, "hit": 0, "codes": {}})
        fam["n"] += 1
        fam["hit"] += bool(codes)
        for c in codes:
            fam["codes"][c] = fam["codes"].get(c, 0) + 1
    fp = 0
    for _, skill, sql in _CONTROLS:
        ok, rows, _ = _run(sql)
        fp += bool(verify.check(skill, rows, ctx, ""))
    return {"recall": tp, "n": len(_MUTATIONS),
            "recall_ci": wilson_ci(tp, len(_MUTATIONS)),
            "fp": fp, "ctrl": len(_CONTROLS),
            "fp_ci": wilson_ci(fp, len(_CONTROLS)),
            "detail": detail, "by_family": by_family}


def repair(ctx: dict, t: dict, llm, use_hint: bool) -> list[bool]:
    """第 2/3 层：模型重写一次；use_hint=False 为盲改对照。返回逐条是否改对。"""
    from agents import react
    schema = toolkit.list_schema()["schema"]
    passed_list = []
    for _, name, q, skill, sql in _MUTATIONS:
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
        passed_list.append(passed)
        print(f"    {'改对' if passed else '未过'} {name}")
    return passed_list


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    ctx, t = _ctx(), truths.build()
    d = detect(ctx)
    rlo, rhi = d["recall_ci"]
    flo, fhi = d["fp_ci"]
    print(f"① 检出层：召回 {d['recall']}/{d['n']}，Wilson 95% CI "
          f"[{rlo*100:.1f}%, {rhi*100:.1f}%]")
    print(f"   误报 {d['fp']}/{d['ctrl']}，Wilson 95% CI "
          f"[{flo*100:.1f}%, {fhi*100:.1f}%]")
    print("   错误族混淆矩阵：")
    for family, s in d["by_family"].items():
        codes = "，".join(f"{k}×{v}" for k, v in sorted(s["codes"].items())) or "-"
        print(f"     {_FAMILY[family]:<4}{s['hit']}/{s['n']:<2}  {codes}")
    for item in d["detail"]:
        print(f"    {'HIT ' if item['codes'] else 'MISS'} {item['name']:<20}"
              f" {','.join(item['codes']) or '-'}")

    if "--offline" in argv:
        print("\n（--offline：跳过在线修复层）")
        return 0 if d["recall"] == d["n"] and d["fp"] == 0 else 1

    from llm.client import LLM
    llm = LLM()
    if not llm.online:
        print("\n未配置 LLM_API_KEY，跳过修复层。")
        return 0 if d["recall"] == d["n"] and d["fp"] == 0 else 1

    print("\n② 定向重写（检出器给偏差方向）")
    hint = repair(ctx, t, llm, use_hint=True)
    print("\n③ 盲改对照（不给偏差）")
    blind = repair(ctx, t, llm, use_hint=False)
    n = len(_MUTATIONS)
    hint_ok, blind_ok = sum(hint), sum(blind)
    h_lo, h_hi = wilson_ci(hint_ok, n)
    b_lo, b_hi = wilson_ci(blind_ok, n)
    print(f"\n检出→重写改对：{hint_ok}/{n} = {hint_ok/n*100:.0f}%"
          f"（Wilson 95% CI [{h_lo*100:.0f}%, {h_hi*100:.0f}%]）")
    print(f"盲改对照：      {blind_ok}/{n} = {blind_ok/n*100:.0f}%"
          f"（Wilson 95% CI [{b_lo*100:.0f}%, {b_hi*100:.0f}%]）")
    print(f"自检信号增益：  +{(hint_ok-blind_ok)/n*100:.0f}pt")
    print(f"首组 8 条（与历史口径可比）：重写 {sum(hint[:8])}/8，盲改 {sum(blind[:8])}/8")
    # 修复层是测量而非门禁：没改对的用例本身也是要暴露的边界；
    # 门禁只要求「检出全中、正确查询零误报」。
    return 0 if d["recall"] == d["n"] and d["fp"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
