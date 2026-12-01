# 门禁逻辑自测：对 evaluate() 纯函数注入合成指标，覆盖通过/失败/SKIP 各类分支。
# 运行：python -m eval.selftest_gate
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from eval.gate import evaluate

TH = {"tool_min": 0.99, "run_p95": 20000.0, "llm_p95": 30000.0, "cost_max": 0.10}


def _status(checks, label):
    for c in checks:
        if c["label"] == label:
            return c["status"]
    return None


def main() -> int:
    # 1) 离线全健康：工具 100%、耗时达标、LLM/成本 SKIP
    ok = evaluate({"tool_total": 9, "tool_ok": 9, "llm_calls": 0,
                   "cost_usd": 0.0, "llm_p95_ms": 0.0, "run_p95_ms": 1500}, TH)
    ok1 = (_status(ok, "工具成功率") == "PASS" and _status(ok, "单次耗时 p95(ms)") == "PASS"
           and _status(ok, "LLM 延迟 p95(ms)") == "SKIP" and _status(ok, "总成本(USD)") == "SKIP")
    print(f"[{'PASS' if ok1 else 'FAIL'}] 离线全健康 → {[c['status'] for c in ok]}")

    # 2) 工具成功率不达标
    bad = evaluate({"tool_total": 100, "tool_ok": 90, "llm_calls": 0, "run_p95_ms": 1000}, TH)
    ok2 = _status(bad, "工具成功率") == "FAIL"
    print(f"[{'PASS' if ok2 else 'FAIL'}] 工具成功率低 → {_status(bad, '工具成功率')}")

    # 3) 单次耗时超阈
    slow = evaluate({"tool_total": 9, "tool_ok": 9, "llm_calls": 0, "run_p95_ms": 99999}, TH)
    ok3 = _status(slow, "单次耗时 p95(ms)") == "FAIL"
    print(f"[{'PASS' if ok3 else 'FAIL'}] 耗时超阈 → {_status(slow, '单次耗时 p95(ms)')}")

    # 4) 在线：LLM 延迟高 → FAIL；成本超 → FAIL
    heat = evaluate({"tool_total": 9, "tool_ok": 9, "llm_calls": 5, "cost_usd": 0.5,
                     "llm_p95_ms": 99999, "run_p95_ms": 1500}, TH)
    ok4 = (_status(heat, "LLM 延迟 p95(ms)") == "FAIL" and _status(heat, "总成本(USD)") == "FAIL")
    print(f"[{'PASS' if ok4 else 'FAIL'}] 在线高延迟/高成本 → "
          f"{_status(heat, 'LLM 延迟 p95(ms)')}/{_status(heat, '总成本(USD)')}")

    # 5) 在线全达标
    good = evaluate({"tool_total": 9, "tool_ok": 9, "llm_calls": 5, "cost_usd": 0.01,
                     "llm_p95_ms": 1200, "run_p95_ms": 1500}, TH)
    ok5 = all(c["status"] == "PASS" for c in good)
    print(f"[{'PASS' if ok5 else 'FAIL'}] 在线全达标 → {[c['status'] for c in good]}")

    all_ok = ok1 and ok2 and ok3 and ok4 and ok5
    print(f"门禁逻辑自测：{'PASS' if all_ok else 'FAIL'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
