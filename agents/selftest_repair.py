# 自纠错自测：故意先发一条错误 SQL，验证 agent 循环能读取错误观察、修正后重试成功。
# 运行：python -m agents.selftest_repair
import json
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from agents import explorer, toolkit, react
from eval import truths
from skills import loader


class _RepairPolicy:
    """第 1 步发错 SQL；收到错误观察后第 2 步发正确 SQL；之后收尾。"""

    def __init__(self, bad: str, good: str):
        self.bad, self.good = bad, good

    def next(self, task, history):
        if not history:
            return {"thought": "先按直觉写一版", "action": "run_sql", "input": {"sql": self.bad}}
        last = history[-1]["observation"]
        if not last.get("ok") and len(history) == 1:
            return {"thought": "报错，改成真实列名重试", "action": "run_sql", "input": {"sql": self.good}}
        return {"thought": "拿到数据", "action": "final", "input": {"answer": "ok"}}


class _NarrowingLLM:
    """假模型：趋势查询擅自加日期过滤，模拟「24 个月查成 4 个月」的常见偏差。"""

    online = True

    def __init__(self):
        self.calls = 0

    def chat_multi(self, msgs):
        self.calls += 1
        if self.calls == 1:
            return json.dumps({"thought": "近两年趋势", "action": "run_sql", "input": {"sql": (
                "SELECT substr(order_date,1,7) AS month, ROUND(SUM(amount),2) AS revenue "
                "FROM orders WHERE status='completed' AND order_date >= '2025-09-01' "
                "GROUP BY month ORDER BY month")}}, ensure_ascii=False)
        return json.dumps({"thought": "拿到数据", "action": "final",
                           "input": {"answer": "ok"}}, ensure_ascii=False)


class _SloppyScopeLLM:
    """假模型：区域分析漏了 `status='completed'`，模拟口径违规（把退款单也算进营收）。"""

    online = True

    def __init__(self):
        self.calls = 0

    def chat_multi(self, msgs):
        self.calls += 1
        if self.calls == 1:
            return json.dumps({"thought": "按区域汇总", "action": "run_sql", "input": {"sql": (
                "SELECT c.region AS region, ROUND(SUM(o.amount),2) AS revenue "
                "FROM orders o JOIN customers c USING(customer_id) "
                "GROUP BY c.region ORDER BY revenue DESC")}}, ensure_ascii=False)
        return json.dumps({"thought": "拿到数据", "action": "final",
                           "input": {"answer": "ok"}}, ensure_ascii=False)


def _scope_case() -> tuple[bool, str]:
    """口径校验：漏了完成订单过滤时，应按技能模板重查并打上 coverage_fixed。"""
    truth = truths.build()["regions"]
    finding = explorer.investigate(
        {"sub_question": "哪个地区贡献营收最高", "skill": "region-analysis"},
        schema="orders(order_id, customer_id, amount, status)",
        skill=loader.load("region-analysis"), llm=_SloppyScopeLLM(), verbose=False)
    rows = {r["region"]: r["revenue"] for r in finding["rows"]}
    ok = (finding["coverage_fixed"] and "completed" in (finding["sql"] or "")
          and all(abs(rows.get(k, -1) - v) < 1.0 for k, v in truth.items()))
    return ok, f"漏过滤 → 重查后 SQL 含 completed={('completed' in (finding['sql'] or ''))}，与真值一致={ok}"


def _coverage_case() -> tuple[bool, str]:
    """覆盖率校验：模型把 24 个月查成 4 个月时，应补查为全量并打上 coverage_fixed。"""
    n_db, lo, hi = explorer._db_span("demo")
    finding = explorer.investigate(
        {"sub_question": "看看月度营收趋势", "skill": "revenue-trend"},
        schema="orders(order_id, order_date, amount, status)",
        skill=loader.load("revenue-trend"), llm=_NarrowingLLM(), verbose=False)
    rows = len(finding["rows"])
    # 三条边界：显式限定年份要保留、问范围内不存在的年份不该用全量顶、跨年问题按跨度算
    kept = not explorer.trend_truncated("2025 年的月度趋势", [{}] * 12, (n_db, lo, hi))
    ignored = not explorer.trend_truncated("2023 年的月度趋势", [{}] * 3, (n_db, lo, hi))
    spanned = explorer.trend_truncated("2024 到 2025 的月度走势", [{}] * 10, (n_db, lo, hi))
    ok = (rows == n_db and n_db >= 12 and finding["coverage_fixed"]
          and kept and ignored and spanned)
    return ok, (f"库内 {n_db} 个月（{lo}~{hi}），模型返回 4 个月 → 最终 {rows} 行，"
                f"coverage_fixed={finding['coverage_fixed']}，"
                f"显式年份保留={kept}，范围外年份跳过={ignored}，跨年按跨度={spanned}")


def main() -> int:
    tools = {"run_sql": toolkit.run_sql}
    bad = "SELECT no_such_column FROM orders"                       # 故意错误列名
    good = "SELECT COUNT(*) AS n FROM orders WHERE status='completed'"
    res = react.run_react("自纠错测试", tools, _RepairPolicy(bad, good), max_steps=5)

    steps = res["steps"]
    first = steps[0]["observation"]
    last = steps[-1]["observation"]
    ok = (not first.get("ok")) and last.get("ok") and len(steps) >= 2

    print(f"步骤数：{res['step_count']}")
    print(f"第 1 步：错误 → {first.get('error', '')[:60]}")
    print(f"第 2 步：成功 → {last.get('rows')} 行")
    print(f"自纠错：{'PASS' if ok else 'FAIL'}")

    cov_ok, cov_msg = _coverage_case()
    print(f"覆盖率校验：{cov_msg}")
    print(f"覆盖率修正：{'PASS' if cov_ok else 'FAIL'}")

    scope_ok, scope_msg = _scope_case()
    print(f"口径校验：{scope_msg}")
    print(f"口径修正：{'PASS' if scope_ok else 'FAIL'}")
    return 0 if (ok and cov_ok and scope_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
