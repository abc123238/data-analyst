# 指标自测：模拟两次 LLM 调用，验证 token / 成本 / 延迟 指标管线正确聚合（离线可跑）。
# 运行：python -m telemetry.selftest
import os
import pathlib
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

# 便于演示成本计算：设为 DeepSeek 量级单价（美元/1K tokens），可被外部环境覆盖
os.environ.setdefault("LLM_PRICE_IN_PER_1K", "0.00014")
os.environ.setdefault("LLM_PRICE_OUT_PER_1K", "0.00028")

from telemetry import otel


def main() -> int:
    pin = float(os.environ["LLM_PRICE_IN_PER_1K"])
    pout = float(os.environ["LLM_PRICE_OUT_PER_1K"])

    calls = [(1200, 300, 850.0), (800, 200, 640.0)]
    for pt, ct, lat in calls:
        otel.record_llm("deepseek-chat", pt, ct, lat)
    otel.incr("tool_calls_total", 1, tool="run_sql", ok=True)

    out = otel.dump_metrics()
    tokens = sum(c["value"] for c in out["counters"] if c["name"] == "llm_tokens_total")
    cost = sum(c["value"] for c in out["counters"] if c["name"] == "llm_cost_usd_total")
    lat = [h for h in out["histograms"] if h["name"] == "llm_latency_ms"]

    expect_tokens = sum(pt + ct for pt, ct, _ in calls)
    expect_cost = sum(pt / 1000 * pin + ct / 1000 * pout for pt, ct, _ in calls)

    print(f"tokens 合计：{tokens:.0f}（期望 {expect_tokens}）")
    print(f"成本合计：${cost:.6f}（期望 ${expect_cost:.6f}）")
    print(f"延迟直方图：{lat[0] if lat else '缺失'}")
    ok = (tokens == expect_tokens) and (abs(cost - expect_cost) < 1e-9) and bool(lat)
    print(f"指标管线：{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
