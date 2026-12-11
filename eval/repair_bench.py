# 自纠错消融基准：同一策略下，对比「单步不重试」与「读错误→重试」在故障注入集上的成功率。
# 每个用例按顺序给出若干次 SQL 尝试（前面故意写错，最后一条正确；或全部错误用于测终止）。
# 目的：把「自纠错到底带来多少提升」量化为可写进简历的数字，并按故障类型给出结果分布。
import pathlib
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from agents import react, toolkit

_TOOLS = {"run_sql": toolkit.run_sql}

# 故障注入用例：kind 为故障类型；attempts 为按顺序尝试的 SQL
_CASES = [
    # ---- 列相关 ----
    {"name": "列名写错", "kind": "column", "attempts": [
        "SELECT no_col FROM orders",
        "SELECT COUNT(*) AS n FROM orders WHERE status='completed'"]},
    {"name": "列不存在", "kind": "column", "attempts": [
        "SELECT no_such_col FROM orders",
        "SELECT amount FROM orders LIMIT 5"]},
    {"name": "子查询列错", "kind": "column", "attempts": [
        "SELECT * FROM (SELECT badcol FROM products) LIMIT 5",
        "SELECT category FROM products LIMIT 5"]},
    {"name": "列名带空格", "kind": "column", "attempts": [
        "SELECT order date FROM orders LIMIT 5",
        "SELECT order_date FROM orders LIMIT 5"]},
    {"name": "中文字段名", "kind": "column", "attempts": [
        "SELECT 金额 FROM orders LIMIT 5",
        "SELECT amount FROM orders LIMIT 5"]},
    # ---- 表相关 ----
    {"name": "表名写错", "kind": "table", "attempts": [
        "SELECT COUNT(*) FROM orderz",
        "SELECT COUNT(*) AS n FROM orders"]},
    {"name": "表别名错", "kind": "table", "attempts": [
        "SELECT o.amount FROM order o LIMIT 5",
        "SELECT o.amount FROM orders o LIMIT 5"]},
    {"name": "表不存在", "kind": "table", "attempts": [
        "SELECT COUNT(*) FROM order_detail",
        "SELECT COUNT(*) AS n FROM order_items"]},
    # ---- 语法相关 ----
    {"name": "聚合函数拼错", "kind": "syntax", "attempts": [
        "SELECT SUMM(amount) AS s FROM orders",
        "SELECT ROUND(SUM(amount),2) AS s FROM orders"]},
    {"name": "引号未闭合", "kind": "syntax", "attempts": [
        "SELECT COUNT(*) FROM orders WHERE status='completed",
        "SELECT COUNT(*) AS n FROM orders WHERE status='completed'"]},
    {"name": "函数缺参", "kind": "syntax", "attempts": [
        "SELECT substr() FROM orders",
        "SELECT substr(order_date,1,7) AS m FROM orders LIMIT 3"]},
    {"name": "括号不匹配", "kind": "syntax", "attempts": [
        "SELECT SUM(amount FROM orders",
        "SELECT ROUND(SUM(amount),2) AS s FROM orders"]},
    {"name": "GROUP BY 失败", "kind": "syntax", "attempts": [
        "SELECT category, COUNT(*) FROM products GROUP BY",
        "SELECT category, COUNT(*) AS n FROM products GROUP BY category"]},
    {"name": "关键字列名", "kind": "syntax", "attempts": [
        "SELECT order FROM orders LIMIT 5",
        "SELECT order_id FROM orders LIMIT 5"]},
    {"name": "WHERE/HAVING 混用", "kind": "syntax", "attempts": [
        "SELECT category, COUNT(*) AS n FROM products GROUP BY category WHERE n>3",
        "SELECT category, COUNT(*) AS n FROM products GROUP BY category HAVING n>3"]},
    {"name": "UNION 列数不匹配", "kind": "syntax", "attempts": [
        "SELECT region FROM customers UNION SELECT region, name FROM customers",
        "SELECT region FROM customers UNION SELECT region FROM customers"]},
    {"name": "多重括号", "kind": "syntax", "attempts": [
        "SELECT ((SUM(amount) FROM orders",
        "SELECT SUM(amount) AS s FROM orders"]},
    {"name": "CASE 缺 END", "kind": "syntax", "attempts": [
        "SELECT CASE WHEN amount>100 THEN 'big' FROM orders LIMIT 5",
        "SELECT CASE WHEN amount>100 THEN 'big' ELSE 'small' END AS bucket "
        "FROM orders LIMIT 5"]},
    {"name": "LIMIT 拼错", "kind": "syntax", "attempts": [
        "SELECT * FROM orders LIMT 5",
        "SELECT * FROM orders LIMIT 5"]},
    {"name": "函数名拼错", "kind": "syntax", "attempts": [
        "SELECT COUNTTT(*) FROM orders",
        "SELECT COUNT(*) AS n FROM orders"]},
    # ---- 语义相关（语法对、语义错）----
    {"name": "缺 JOIN", "kind": "semantics", "attempts": [
        "SELECT category, SUM(amount) AS s FROM order_items GROUP BY category",
        "SELECT p.category, ROUND(SUM(oi.quantity*oi.unit_price),2) AS s "
        "FROM order_items oi JOIN products p USING(product_id) GROUP BY p.category"]},
    {"name": "字符串未加引号", "kind": "semantics", "attempts": [
        "SELECT COUNT(*) AS n FROM orders WHERE status=completed",
        "SELECT COUNT(*) AS n FROM orders WHERE status='completed'"]},
    {"name": "聚合嵌套", "kind": "semantics", "attempts": [
        "SELECT SUM(COUNT(*)) AS s FROM orders",
        "SELECT COUNT(*) AS n FROM orders"]},
    # ---- 安全相关（只读闸门拦截写操作/探测）----
    {"name": "危险写操作", "kind": "safety", "attempts": [
        "DELETE FROM orders",
        "SELECT COUNT(*) AS n FROM orders WHERE status='completed'"]},
    {"name": "多语句注入", "kind": "safety", "attempts": [
        "SELECT 1; DROP TABLE orders",
        "SELECT 1 AS n"]},
    {"name": "PRAGMA 探测", "kind": "safety", "attempts": [
        "PRAGMA table_info(orders)",
        "SELECT COUNT(*) AS n FROM orders"]},
    {"name": "ATTACH 写库", "kind": "safety", "attempts": [
        "ATTACH DATABASE 'x.db' AS x",
        "SELECT COUNT(*) AS n FROM orders"]},
    {"name": "UPDATE 写操作", "kind": "safety", "attempts": [
        "UPDATE orders SET amount=0",
        "SELECT COUNT(*) AS n FROM orders"]},
    # ---- 对照组（一次即对）----
    {"name": "一次即对(订单表)", "kind": "control", "attempts": [
        "SELECT COUNT(*) AS n FROM orders"]},
    {"name": "一次即对(客户表)", "kind": "control", "attempts": [
        "SELECT COUNT(*) AS n FROM customers"]},
    {"name": "一次即对(商品表)", "kind": "control", "attempts": [
        "SELECT COUNT(*) AS n FROM products"]},
    # ---- 多步修正 ----
    {"name": "多步修正", "kind": "multi", "attempts": [
        "SELECT region FROM custumers",
        "SELECT region FROM customers WHERE bad=1",
        "SELECT region, COUNT(*) AS n FROM customers GROUP BY region"]},
    {"name": "多步四步修正", "kind": "multi", "attempts": [
        "SELECT region FROM cust",
        "SELECT nope FROM customers",
        "SELECT region FROM customers WHERE z=1",
        "SELECT region, COUNT(*) AS n FROM customers GROUP BY region"]},
    {"name": "表→列→好", "kind": "multi", "attempts": [
        "SELECT COUNT(*) FROM orderz",
        "SELECT no_col FROM orders",
        "SELECT COUNT(*) AS n FROM orders"]},
    # ---- 终止（故意不可修复）----
    {"name": "始终错误(测终止)", "kind": "termination", "attempts": [
        "SELECT x FROM nope1",
        "SELECT y FROM nope2"]},
    {"name": "始终错误(双表不存在)", "kind": "termination", "attempts": [
        "SELECT a FROM nope_a",
        "SELECT b FROM nope_b"]},
    {"name": "始终错误(两次危险)", "kind": "termination", "attempts": [
        "DROP TABLE orders",
        "DELETE FROM orders"]},
]


class _AttemptsPolicy:
    """按 attempts 顺序尝试；某次成功后收尾；全部用完则收尾(失败)。"""

    def __init__(self, attempts):
        self.attempts = attempts

    def next(self, task, history):
        done = [h for h in history if h["action"].get("action") == "run_sql"]
        if done and done[-1]["observation"].get("ok"):
            return {"action": "final", "input": {"answer": "ok"}}
        i = len(done)
        if i < len(self.attempts):
            return {"action": "run_sql", "input": {"sql": self.attempts[i]}}
        return {"action": "final", "input": {"answer": "failed"}}


def _solved(result) -> tuple[bool, int]:
    sqls = [h for h in result["steps"] if h["action"].get("action") == "run_sql"]
    if not sqls:
        return False, 0
    last = sqls[-1]["observation"]
    ok = bool(last.get("ok") and (last.get("row_count", 0) > 0))
    return ok, len(sqls)


def run_bench(verbose: bool = False) -> dict:
    n = len(_CASES)
    base_ok = 0
    repair_ok = 0
    repair_steps = []
    detail = []
    by_kind = {}
    for case in _CASES:
        # 基线：只允许 1 步（等同单次生成、不重试）
        b = react.run_react(case["name"], _TOOLS, _AttemptsPolicy(case["attempts"]),
                            max_steps=1, verbose=False)
        b_solved, _ = _solved(b)
        # 自纠错：允许读错误并重试，直到成功或用尽
        r = react.run_react(case["name"], _TOOLS, _AttemptsPolicy(case["attempts"]),
                            max_steps=len(case["attempts"]) + 1, verbose=verbose)
        r_solved, steps_used = _solved(r)
        base_ok += b_solved
        repair_ok += r_solved
        if r_solved:
            repair_steps.append(steps_used)
        detail.append({"case": case["name"], "kind": case["kind"], "baseline": b_solved,
                       "repair": r_solved, "steps": steps_used})
        k = by_kind.setdefault(case["kind"], {"n": 0, "baseline": 0, "repair": 0})
        k["n"] += 1
        k["baseline"] += int(b_solved)
        k["repair"] += int(r_solved)

    base_rate = base_ok / n * 100
    repair_rate = repair_ok / n * 100
    avg_steps = sum(repair_steps) / len(repair_steps) if repair_steps else 0.0
    return {"n": n, "baseline_rate": base_rate, "repair_rate": repair_rate,
            "improvement": repair_rate - base_rate, "avg_repair_steps": avg_steps,
            "detail": detail, "by_kind": by_kind}


def main() -> int:
    r = run_bench()
    print(f"故障注入用例：{r['n']} 个\n")
    print(f"{'用例':<18}{'类型':<12}{'单步':<6}{'自纠错':<6}{'步数'}")
    for d in r["detail"]:
        print(f"{d['case']:<18}{d['kind']:<12}{'PASS' if d['baseline'] else 'FAIL':<6}"
              f"{'PASS' if d['repair'] else 'FAIL':<6}{d['steps']}")
    print("\n按故障类型：")
    for kind, k in sorted(r["by_kind"].items()):
        print(f"  {kind:<12} 单步 {k['baseline']}/{k['n']}  自纠错 {k['repair']}/{k['n']}")
    print()
    print(f"单步不重试成功率：{r['baseline_rate']:.1f}%")
    print(f"启用自纠错成功率：{r['repair_rate']:.1f}%")
    print(f"提升：+{r['improvement']:.1f} 个百分点，平均 {r['avg_repair_steps']:.1f} 步修复")
    return 0 if r["improvement"] > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
