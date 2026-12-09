# 每题独立真值：与 agent 的技能模板 SQL **分开实现**，并用第二路实现交叉校验。
# 设计目标：消除「出题 SQL 与判卷 SQL 是同一句」的循环论证。
#   - 主路：直连 SQLite 聚合
#   - 校验路：把明细行拉到 Python 里重新聚合（不同实现、不同代码路径）
# 两路结果不一致时直接抛错，避免用一份可疑真值去判卷。
import pathlib
import sqlite3
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import config

_TOL = 0.05          # 金额容差：两端都做了 2 位小数 round


def _rows(sql: str, params=()) -> list[dict]:
    """独立只读连接（不复用 tools.db 的 500 行上限与词法闸门，便于取全量明细）。"""
    uri = f"file:{config.analytics_path().as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    finally:
        con.close()


def _same(a, b, tol: float = _TOL) -> bool:
    return abs(float(a) - float(b)) <= tol


def _check(label: str, cond: bool, detail: str = "") -> None:
    if not cond:
        raise RuntimeError(f"真值交叉校验失败：{label} {detail}")


def build() -> dict:
    """算 6 类评测维度所需的独立真值，并做双路校验。"""
    # ---------- ① 概览：完成订单数 / 总营收 / 客单价 ----------
    ov_sql = _rows(
        "SELECT COUNT(*) AS n, ROUND(SUM(amount),2) AS revenue, "
        "ROUND(AVG(amount),2) AS aov FROM orders WHERE status='completed'")[0]
    per_order = _rows(
        "SELECT o.order_id AS oid, SUM(oi.quantity*oi.unit_price) AS amt "
        "FROM orders o JOIN order_items oi ON oi.order_id=o.order_id "
        "WHERE o.status='completed' GROUP BY o.order_id")
    py_rev = round(sum(r["amt"] for r in per_order), 2)
    py_aov = round(py_rev / len(per_order), 2) if per_order else 0.0
    _check("订单数", ov_sql["n"] == len(per_order), f"{ov_sql['n']} vs {len(per_order)}")
    _check("总营收", _same(ov_sql["revenue"], py_rev), f"{ov_sql['revenue']} vs {py_rev}")
    _check("客单价", _same(ov_sql["aov"], py_aov), f"{ov_sql['aov']} vs {py_aov}")

    # ---------- ② 月度：SQL strftime 聚合 vs Python 重聚合 ----------
    months_sql = _rows(
        "SELECT strftime('%Y-%m', order_date) AS m, ROUND(SUM(amount),2) AS revenue "
        "FROM orders WHERE status='completed' GROUP BY m ORDER BY m")
    raw = _rows("SELECT order_date, amount FROM orders WHERE status='completed'")
    py_months: dict[str, float] = {}
    for r in raw:
        m = r["order_date"][:7]
        py_months[m] = round(py_months.get(m, 0.0) + r["amount"], 2)
    sql_months = {r["m"]: r["revenue"] for r in months_sql}
    _check("月度键一致", set(sql_months) == set(py_months),
           f"{sorted(sql_months)[:3]} vs {sorted(py_months)[:3]}")
    for m in sql_months:
        _check(f"月度 {m}", _same(sql_months[m], py_months[m]), f"{sql_months[m]} vs {py_months[m]}")

    # ---------- ③ 品类：SQL JOIN 聚合 vs Python 明细重聚合 ----------
    cats_sql = _rows(
        "SELECT p.category AS cat, ROUND(SUM(oi.quantity*oi.unit_price),2) AS revenue "
        "FROM orders o JOIN order_items oi ON oi.order_id=o.order_id "
        "JOIN products p ON p.product_id=oi.product_id "
        "WHERE o.status='completed' GROUP BY p.category ORDER BY revenue DESC")
    raw_items = _rows(
        "SELECT p.category AS cat, oi.quantity AS q, oi.unit_price AS up "
        "FROM orders o JOIN order_items oi ON oi.order_id=o.order_id "
        "JOIN products p ON p.product_id=oi.product_id WHERE o.status='completed'")
    py_cats: dict[str, float] = {}
    for r in raw_items:
        py_cats[r["cat"]] = round(py_cats.get(r["cat"], 0.0) + r["q"] * r["up"], 2)
    sql_cats = {r["cat"]: r["revenue"] for r in cats_sql}
    _check("品类键一致", set(sql_cats) == set(py_cats),
           f"{sorted(sql_cats)} vs {sorted(py_cats)}")
    for c in sql_cats:
        _check(f"品类 {c}", _same(sql_cats[c], py_cats[c]), f"{sql_cats[c]} vs {py_cats[c]}")

    # ---------- ④ 区域：SQL JOIN 聚合 vs Python 明细重聚合 ----------
    region_sql = _rows(
        "SELECT c.region AS region, ROUND(SUM(oi.quantity*oi.unit_price),2) AS revenue "
        "FROM orders o JOIN order_items oi ON oi.order_id=o.order_id "
        "JOIN customers c ON c.customer_id=o.customer_id "
        "WHERE o.status='completed' GROUP BY c.region ORDER BY revenue DESC")
    raw_region = _rows(
        "SELECT c.region AS region, oi.quantity AS q, oi.unit_price AS up "
        "FROM orders o JOIN order_items oi ON oi.order_id=o.order_id "
        "JOIN customers c ON c.customer_id=o.customer_id WHERE o.status='completed'")
    py_region: dict[str, float] = {}
    for r in raw_region:
        py_region[r["region"]] = round(py_region.get(r["region"], 0.0) + r["q"] * r["up"], 2)
    sql_region = {r["region"]: r["revenue"] for r in region_sql}
    _check("区域键一致", set(sql_region) == set(py_region),
           f"{sorted(sql_region)} vs {sorted(py_region)}")
    for rg in sql_region:
        _check(f"区域 {rg}", _same(sql_region[rg], py_region[rg]), f"{sql_region[rg]} vs {py_region[rg]}")

    # 交叉维度的总量必须一致：品类合计 = 区域合计 = 概览营收
    cat_total = round(sum(sql_cats.values()), 2)
    region_total = round(sum(sql_region.values()), 2)
    _check("品类合计=总营收", _same(cat_total, ov_sql["revenue"]), f"{cat_total} vs {ov_sql['revenue']}")
    _check("区域合计=总营收", _same(region_total, ov_sql["revenue"]), f"{region_total} vs {ov_sql['revenue']}")

    def _shares(d: dict, total: float) -> dict:
        return {k: round(v / total * 100, 2) for k, v in d.items()}

    top_month = max(sql_months, key=sql_months.get)
    top_cat = max(sql_cats, key=sql_cats.get)
    top_region = max(sql_region, key=sql_region.get)
    return {
        "revenue": ov_sql["revenue"], "count": ov_sql["n"], "aov": ov_sql["aov"],
        "months": sql_months, "top_month": top_month,
        "cats": sql_cats, "cat_shares": _shares(sql_cats, cat_total), "top_cat": top_cat,
        "regions": sql_region, "region_shares": _shares(sql_region, region_total),
        "top_region": top_region,
    }


def summary(t: dict) -> str:
    return (f"完成订单 {t['count']}，总营收 ¥{t['revenue']:,.2f}，客单价 ¥{t['aov']:,.2f}；"
            f"月份 {len(t['months'])} 个（峰值 {t['top_month']}），"
            f"品类 {len(t['cats'])} 个（最高 {t['top_cat']}），"
            f"区域 {len(t['regions'])} 个（最高 {t['top_region']}）")


def main() -> int:
    config.ensure_db()
    t = build()
    print("独立真值（双路交叉校验通过）：")
    print(summary(t))
    print("\n月度：")
    for m, v in t["months"].items():
        print(f"  {m}  ¥{v:,.2f}")
    print("\n品类：")
    for c, v in t["cats"].items():
        print(f"  {c}  ¥{v:,.2f}  ({t['cat_shares'][c]:.2f}%)")
    print("\n区域：")
    for r, v in t["regions"].items():
        print(f"  {r}  ¥{v:,.2f}  ({t['region_shares'][r]:.2f}%)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
