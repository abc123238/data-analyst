# 统一评测入口：① 金标准结果回归 ② 自纠错消融基准 ③ 报告质量评审(LLM-judge/规则兜底)
# 运行：python -m eval.run_eval
import json, pathlib, sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import config
from runtime import loop
from tools import db
from eval import repair_bench, judge
from llm.client import LLM


def _truth() -> dict:
    return db.query(
        "SELECT COUNT(*) AS n, ROUND(SUM(amount),2) AS revenue "
        "FROM orders WHERE status='completed'"
    )["rows"][0]


def _run_golden(llm) -> tuple[int, int, dict | None]:
    t = _truth()
    gold = json.loads((pathlib.Path(__file__).parent / "golden.json").read_text(encoding="utf-8"))
    passed = 0
    first_report = None
    print(f"金标准真值：营收 ¥{t['revenue']:,.2f}，完成订单 {t['n']}\n")
    for item in gold:
        res = loop.run(item["q"], llm=llm, auto_approve=True, verbose=False)
        if first_report is None:
            first_report = res
        m = res["metrics"]
        ok_revenue = abs((m.get("total_revenue") or 0) - t["revenue"]) < 1.0
        ok_orders = (m.get("order_count") == t["n"])
        ok_kw = all(k in res["markdown"] for k in item.get("expect_keywords", []))
        ok = ok_revenue and ok_orders and ok_kw
        passed += ok
        print(f"[{'PASS' if ok else 'FAIL'}] {item['q']} | "
              f"营收={ok_revenue} 订单={ok_orders} 关键词={ok_kw}")
    print(f"金标准：{passed}/{len(gold)}\n")
    return passed, len(gold), first_report


def main() -> int:
    config.ensure_db()
    llm = LLM()

    print("=" * 56)
    print("① 金标准结果回归")
    print("=" * 56)
    passed, total, report = _run_golden(llm)

    print("=" * 56)
    print("② 自纠错消融基准（单步不重试 vs 读错误重试）")
    print("=" * 56)
    rb = repair_bench.run_bench()
    print(f"{'用例':<18}{'单步':<6}{'自纠错':<6}{'步数'}")
    for d in rb["detail"]:
        print(f"{d['case']:<18}{'PASS' if d['baseline'] else 'FAIL':<6}"
              f"{'PASS' if d['repair'] else 'FAIL':<6}{d['steps']}")
    print(f"\n单步成功率 {rb['baseline_rate']:.1f}% → 自纠错 {rb['repair_rate']:.1f}%"
          f"（+{rb['improvement']:.1f}pt，平均 {rb['avg_repair_steps']:.1f} 步修复）\n")

    print("=" * 56)
    print("③ 报告质量评审")
    print("=" * 56)
    j = judge.judge_report(report["question"], report, llm) if report else {"score": 0, "mode": "n/a", "reasons": "无报告"}
    print(f"评分：{j['score']}/5（{j['mode']}）")
    print(f"理由：{j['reasons']}\n")

    print("=" * 56)
    ok_all = (passed == total) and (rb["improvement"] > 0) and (j["score"] >= 4)
    print(f"总评：{'PASS' if ok_all else 'FAIL'} | "
          f"金标准 {passed}/{total} | 自纠错+{rb['improvement']:.1f}pt | 质量 {j['score']}/5")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
