# 性能/成本/成功率 CI 门禁：跑固定工作负载，按阈值断言关键量化指标，超标则非零退出。
# 离线模式无真实 LLM 调用时，LLM 延迟与成本如实 SKIP（不伪造），工具成功率/耗时照常门禁。
# 阈值可用环境变量覆盖：GATE_TOOL_SUCCESS_MIN / GATE_RUN_P95_MS / GATE_LLM_P95_MS / GATE_COST_USD_MAX
import os
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import config
from llm.client import LLM
from runtime import loop
from telemetry import otel

QUESTIONS = [
    "近两年营收趋势和各品类占比怎么样",
    "各区域销售额分布如何",
    "看看月度营收趋势",
]


def _thresholds() -> dict:
    return {
        "tool_min": float(os.environ.get("GATE_TOOL_SUCCESS_MIN", "0.99")),
        "run_p95": float(os.environ.get("GATE_RUN_P95_MS", "20000")),
        "llm_p95": float(os.environ.get("GATE_LLM_P95_MS", "30000")),
        "cost_max": float(os.environ.get("GATE_COST_USD_MAX", "0.10")),
    }


def _p95(values: list) -> float:
    if not values:
        return 0.0
    vs = sorted(values)
    n = len(vs)
    return round(vs[min(n - 1, int(round(0.95 * (n - 1))))], 3)


def _sum(metrics: dict, name: str, pred=lambda labels: True) -> float:
    return sum(c["value"] for c in metrics["counters"]
               if c["name"] == name and pred(c["labels"]))


def _truthy(v) -> bool:
    return v is True or str(v).lower() in ("true", "1")


def _llm_p95(metrics: dict) -> float:
    """取 llm_latency_ms 各 model 直方图的 p95 最大值（门禁进程独立运行，即本负载实测）。"""
    ps = [h["p95"] for h in metrics["histograms"] if h["name"] == "llm_latency_ms"]
    return max(ps) if ps else 0.0


def evaluate(m: dict, th: dict | None = None) -> list:
    """纯函数：给定派生指标与阈值，返回门禁检查项（便于单测）。"""
    th = th or _thresholds()
    checks = []

    def add(label, val, thr, ok, fmt):
        checks.append({"label": label, "value": val, "threshold": thr,
                       "status": "PASS" if ok else "FAIL", "fmt": fmt})

    def skip(label, why):
        checks.append({"label": label, "value": None, "threshold": None,
                       "status": "SKIP", "why": why})

    # 工具成功率
    if m.get("tool_total", 0) > 0:
        rate = m["tool_ok"] / m["tool_total"]
        add("工具成功率", rate, th["tool_min"], rate >= th["tool_min"], "{:.3f}")
    else:
        skip("工具成功率", "本次无工具调用")

    # 单次解析耗时 p95（墙钟）
    rp = m.get("run_p95_ms", 0.0)
    add("单次耗时 p95(ms)", rp, th["run_p95"], rp <= th["run_p95"], "{:.0f}")

    # LLM 延迟 / 成本：仅在有真实 LLM 调用时判定，否则 SKIP
    if m.get("llm_calls", 0) > 0:
        lp = m.get("llm_p95_ms", 0.0)
        add("LLM 延迟 p95(ms)", lp, th["llm_p95"], lp <= th["llm_p95"], "{:.0f}")
        cost = m.get("cost_usd", 0.0)
        add("总成本(USD)", cost, th["cost_max"], cost <= th["cost_max"], "${:.6f}")
    else:
        skip("LLM 延迟 p95(ms)", "离线模式，无真实 LLM 调用")
        skip("总成本(USD)", "离线模式，成本为 0")

    return checks


def main() -> int:
    config.ensure_db()
    otel.setup()
    llm = LLM()

    before = otel.dump_metrics()
    times, errors = [], []
    for q in QUESTIONS:
        t0 = time.perf_counter()
        try:
            loop.run(q, llm=llm, auto_approve=True, verbose=False)
        except Exception as e:          # 任一用例崩溃都算门禁失败
            errors.append(f"{q}: {e}")
        times.append((time.perf_counter() - t0) * 1000)
    after = otel.dump_metrics()

    m = {
        "tool_total": _sum(after, "tool_calls_total") - _sum(before, "tool_calls_total"),
        "tool_ok": (_sum(after, "tool_calls_total", lambda v: _truthy(v.get("ok")))
                    - _sum(before, "tool_calls_total", lambda v: _truthy(v.get("ok")))),
        "llm_calls": _sum(after, "llm_calls_total") - _sum(before, "llm_calls_total"),
        "cost_usd": _sum(after, "llm_cost_usd_total") - _sum(before, "llm_cost_usd_total"),
        "llm_p95_ms": _llm_p95(after),
        "run_p95_ms": _p95(times),
    }

    print(f"工作负载：{len(QUESTIONS)} 个问题，模式={'online' if llm.online else 'offline'}")
    for c in evaluate(m):
        if c["status"] == "SKIP":
            print(f"[SKIP] {c['label']}（{c['why']}）")
        else:
            op = "≤" if c["label"] != "工具成功率" else "≥"
            print(f"[{c['status']}] {c['label']} = {c['fmt'].format(c['value'])} "
                  f"(阈值 {op} {c['threshold']})")

    fails = [c for c in evaluate(m) if c["status"] == "FAIL"]
    if errors:
        for e in errors:
            print(f"[FAIL] 用例异常：{e}")
    overall = (not fails) and (not errors)
    print(f"CI 门禁：{'PASS' if overall else 'FAIL'}")
    return 0 if overall else 1


if __name__ == "__main__":
    raise SystemExit(main())
