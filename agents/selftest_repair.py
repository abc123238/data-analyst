# 自纠错自测：故意先发一条错误 SQL，验证 agent 循环能读取错误观察、修正后重试成功。
# 运行：python -m agents.selftest_repair
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from agents import toolkit, react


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
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
