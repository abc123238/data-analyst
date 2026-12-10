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
    ("拼写错误", "SELECT SUMM(amount) FROM orders"),
]

# 应提示但不阻断：静态无法判断表大小，单行 CTE 与事实表逗号并列是合法广播写法
_HINT = [
    ("无连接多表", "SELECT * FROM orders, customers", "cartesian_join"),
]

_GOOD = [
    ("普通查询", "SELECT COUNT(*) AS n FROM orders WHERE status='completed'"),
    ("显式 JOIN", "SELECT c.region, SUM(o.amount) AS revenue FROM orders o "
                  "JOIN customers c ON o.customer_id = c.customer_id GROUP BY c.region"),
    ("窗口函数", "SELECT substr(order_date,1,7) AS m, SUM(amount) AS r, "
                 "LAG(SUM(amount)) OVER (ORDER BY substr(order_date,1,7)) AS prev FROM orders GROUP BY m"),
    ("CTE", "WITH x AS (SELECT order_id, amount FROM orders) SELECT COUNT(*) FROM x"),
    ("子查询", "SELECT * FROM orders WHERE amount > (SELECT AVG(amount) FROM orders)"),
    ("老式逗号连接", "SELECT c.region, SUM(o.amount) AS revenue FROM orders o, customers c "
                    "WHERE o.customer_id = c.customer_id GROUP BY c.region"),
    ("CTE 含多个 FROM", "WITH a AS (SELECT DISTINCT status FROM orders), "
                       "b AS (SELECT COUNT(*) AS n FROM orders GROUP BY status) "
                       "SELECT * FROM b"),
    ("CTE 逗号连接", "WITH a AS (SELECT customer_id FROM customers), "
                    "b AS (SELECT customer_id, amount FROM orders WHERE status='completed') "
                    "SELECT COUNT(*) FROM a, b WHERE a.customer_id = b.customer_id"),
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

    print("\n应提示但不阻断：")
    for name, sql, code in _HINT:
        issues = sqlcheck.precheck(sql)
        hinted = any(i["code"] == code and not i["block"] for i in issues)
        ok.append(hinted)
        print(f"[{'PASS' if hinted else 'FAIL'}] {name}"
              + (f" → {issues[0]['code']}: {issues[0]['detail'][:40]}" if issues else " → 无提示"))

    print("\n不应拦截：")
    for name, sql in _GOOD:
        issues = sqlcheck.precheck(sql)
        blocked = any(i["block"] for i in issues)
        ok.append(not blocked)
        print(f"[{'PASS' if not blocked else 'FAIL'}] {name}"
              + (f" → {issues[0]['detail'][:50]}" if issues else ""))

    all_ok = all(ok)
    print(f"\n静态校验自测：{'PASS' if all_ok else 'FAIL'}"
          f"（拦截 {len(_BAD)}/{len(_BAD)}，提示 {len(_HINT)}/{len(_HINT)}，误拦 0/{len(_GOOD)} 应为真）")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
