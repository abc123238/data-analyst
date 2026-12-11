# 容错自测：验证 tool-calling 循环在「策略崩溃 / 工具报错 / 未知工具」下不崩溃、能降级收尾。
# 运行：python -m agents.selftest_fault
import json
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from agents import explorer, react, toolkit
from tools import db


class _DeadLLM:
    """模拟在线但调用总是失败（超时/重试耗尽返回 None）。"""
    online = True

    def chat(self, *a, **k):
        return None

    def chat_multi(self, messages, temperature=0.2):
        return None


class _RaisingPolicy:
    def next(self, task, history):
        raise RuntimeError("模拟策略崩溃")


class _BadToolThenFinal:
    def next(self, task, history):
        if not history:
            return {"action": "run_sql", "input": {"sql": "SELECT * FROM nope_table"}}
        return {"action": "final", "input": {"answer": "ok"}}


class _UnknownToolThenFinal:
    def next(self, task, history):
        if not history:
            return {"action": "boom", "input": {}}   # 不存在的工具
        return {"action": "final", "input": {"answer": "ok"}}


class _AliasLLM:
    """在线模型写了合法 SQL，但用 ym/total 别名，摘要层不能因此丢数据。"""
    online = True

    def chat(self, *a, **k):
        return None

    def chat_multi(self, messages, temperature=0.2):
        if not any("观察：" in m.get("content", "") for m in messages):
            return json.dumps({"action": "run_sql", "input": {
                "sql": "SELECT substr(order_date,1,7) AS ym, ROUND(SUM(amount),2) AS total "
                       "FROM orders WHERE status='completed' GROUP BY ym ORDER BY ym"}})
        return json.dumps({"action": "final", "input": {"answer": "ok"}})


def main() -> int:
    tools = {"run_sql": toolkit.run_sql}
    results = []

    r1 = react.run_react("策略崩溃", tools, _RaisingPolicy(), verbose=False)
    ok1 = r1["stopped"] == "policy_error"
    results.append(("策略崩溃→降级结束", ok1))

    r2 = react.run_react("工具报错", tools, _BadToolThenFinal(), verbose=False)
    ok2 = (r2["steps"][0]["observation"].get("ok") is False) and r2["stopped"] == "final"
    results.append(("工具报错→观察为错误并继续", ok2))

    r3 = react.run_react("未知工具", tools, _UnknownToolThenFinal(), verbose=False)
    ok3 = (r3["steps"][0]["observation"].get("ok") is False) and r3["stopped"] == "final"
    results.append(("未知工具→观察为错误并继续", ok3))

    # LLM 失败 → explorer 自动降级到模板策略，仍有数据
    sub = {"sub_question": "月度营收趋势", "skill": "revenue-trend"}
    f = explorer.investigate(sub, db.schema_summary(), None, _DeadLLM(), verbose=False)
    ok4 = bool(f["degraded"]) and len(f["rows"]) > 0
    results.append(("LLM 失败→降级模板仍产出数据", ok4))

    # LLM 用了不同列别名 → 摘要层回退模板，不因 KeyError 丢掉已取到的行
    f2 = explorer.investigate(sub, db.schema_summary(), None, _AliasLLM(), verbose=False)
    ok5 = bool(f2["degraded"]) and "营收由" in f2["summary"] and len(f2["rows"]) > 0
    results.append(("在线 SQL 列别名不同→回退模板不丢数据", ok5))

    for name, ok in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    all_ok = all(ok for _, ok in results)
    print(f"容错自测：{'PASS' if all_ok else 'FAIL'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
