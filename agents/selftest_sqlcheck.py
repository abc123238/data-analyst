# SQL 静态校验自测：结构性错误必须在执行前拦住，正常 SQL 不能被误拦。
# 运行：python -m agents.selftest_sqlcheck
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import config
from agents import sqlcheck

_BAD = [
    ("语法错误", "SELECT FROM orders"),
    ("列名不存在", "SELECT no_such_column FROM orders"),
    ("表不存在", "SELECT * FROM no_such_table"),
    ("隐式笛卡尔积", "SELECT * FROM orders, customers"),
    ("拼写错误", "SELECT SUMM(amount) FROM orders"),
]

_GOOD = [
    ("普通查询", "SELECT COUNT(*) AS n FROM orders WHERE status='completed'"),
    ("显式 JOIN", "SELECT c.region, SUM(o.amount) AS revenue FROM orders o "
                  "JOIN customers c ON o.customer_id = c.customer_id GROUP BY c.region"),
    ("窗口函数", "SELECT substr(order_date,1,7) AS m, SUM(amount) AS r, "
                 "LAG(SUM(amount)) OVER (ORDER BY substr(order_date,1,7)) AS prev FROM orders GROUP BY m"),
    ("CTE", "WITH x AS (SELECT order_id, amount FROM orders) SELECT COUNT(*) FROM x"),
    ("子查询", "SELECT * FROM orders WHERE amount > (SELECT AVG(amount) FROM orders)"),
]


def main() -> int:
    config.ensure_db()
    ok = []
    print("应当拦截：")
    for name, sql in _BAD:
        issues = sqlcheck.precheck(sql)
        blocked = any(i["block"] for i in issues)
        ok.append(blocked)
        print(f"[{'PASS' if blocked else 'FAIL'}] {name}"
              + (f" → {issues[0]['code']}: {issues[0]['detail'][:50]}" if issues else " → 未拦截"))

    print("\n不应拦截：")
    for name, sql in _GOOD:
        issues = sqlcheck.precheck(sql)
        blocked = any(i["block"] for i in issues)
        ok.append(not blocked)
        print(f"[{'PASS' if not blocked else 'FAIL'}] {name}"
              + (f" → {issues[0]['detail'][:50]}" if issues else ""))

    all_ok = all(ok)
    print(f"\n静态校验自测：{'PASS' if all_ok else 'FAIL'}"
          f"（拦截 {sum(1 for s in _BAD)}/{len(_BAD)}，误拦 0/{len(_GOOD)} 应为真）")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
