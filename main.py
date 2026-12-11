# CLI 入口：python main.py "问一句"  → 生成带图表的分析报告 + 轨迹 + 指标
import sys

_reconfigure = getattr(sys.stdout, "reconfigure", None)
if _reconfigure is not None:
    try:
        _reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import config
from hitl.gate import ApprovalDenied
from llm.client import LLM
from runtime import loop
from telemetry import otel

_USAGE = '用法: python main.py [--yes] "你的问题"'


def main():
    args = sys.argv[1:]
    if args and args[0] in ("-h", "--help"):
        print(_USAGE)
        print("  --yes  跳过人工确认（非交互环境/自动化时使用；默认在终端里逐次确认）")
        return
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

    try:
        result = loop.run(question, llm=llm, auto_approve=auto)
    except ApprovalDenied as e:
        print(f"\n[已取消] {e}")
        print("非交互环境默认不放行。确认无误可加 --yes，或设置 HITL=auto（仅限受信环境）。")
        sys.exit(2)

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
    print("\n===== 可观测 =====")
    print(f"  span 数：{otel.span_count()}")
    print(f"  LLM tokens：{tokens:.0f}  估算成本：${cost:.6f}  工具调用：{tools:.0f}")
    print(f"  轨迹文件：{otel.trace_path()}")
    print("  指标文件：telemetry/metrics.json")


if __name__ == "__main__":
    main()
