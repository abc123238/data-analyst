# CLI 入口：python main.py "问一句"  → 生成带图表的分析报告 + 轨迹 + 指标
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import config
from runtime import loop
from telemetry import otel
from llm.client import LLM


def main():
    args = sys.argv[1:]
    auto = "--yes" in args
    args = [a for a in args if a != "--yes"]
    question = " ".join(args) or "看看近两年营收趋势和各品类占比"

    config.ensure_db()
    tel = otel.setup()
    llm = LLM()

    print(f"问题：{question}")
    print(f"模式：{'在线 LLM' if llm.online else '离线 mock（未配置 API Key，走确定性规划）'}")
    print(f"追踪：{tel['exporter']}")
    print()

    result = loop.run(question, llm=llm, auto_approve=auto)

    print("\n===== 关键指标 =====")
    for k, v in result["metrics"].items():
        print(f"  {k}: {v}")

    m = otel.dump_metrics()
    tokens = sum(c["value"] for c in m["counters"] if c["name"] == "llm_tokens_total")
    cost = sum(c["value"] for c in m["counters"] if c["name"] == "llm_cost_usd_total")
    tools = sum(c["value"] for c in m["counters"] if c["name"] == "tool_calls_total")

    print(f"\n报告：{result['report_path']}")
    for c in result["charts"]:
        print(f"图表：{c}")
    print(f"\n===== 可观测 =====")
    print(f"  span 数：{otel.span_count()}")
    print(f"  LLM tokens：{tokens:.0f}  估算成本：${cost:.6f}  工具调用：{tools:.0f}")
    print(f"  轨迹文件：{otel.trace_path()}")
    print(f"  指标文件：telemetry/metrics.json")


if __name__ == "__main__":
    main()
