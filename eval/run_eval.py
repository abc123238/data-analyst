# 统一评测入口：① 金标准结果回归（6 类 × 6，含留出集）② 修复循环基准 ③ 报告质量评审
# 运行：python -m eval.run_eval [--replay]
#   --replay  回放 eval/recordings/<name>.json（默认 scripted.json）的录制结果，
#             用于「真实模型录制 → 离线回放」：录制由 scripts/record_golden.py 完成。
import json
import pathlib
import sys
from collections import Counter, defaultdict

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import config
from eval import judge, repair_bench, selfcheck_bench, truths
from llm.client import LLM
from runtime import loop
from telemetry import otel

_GOLDEN = pathlib.Path(__file__).parent / "golden.json"
_RECORDINGS = pathlib.Path(__file__).parent / "recordings"
_CATEGORIES = ("overview", "revenue-trend", "category-breakdown",
               "region-analysis", "mixed", "robustness")

_DIM_KEY = {
    "revenue-trend": ("month", "营收由"),
    "category-breakdown": ("category", "占比最高"),
    "region-analysis": ("region", "营收最高"),
}


def load_golden() -> list[dict]:
    data = json.loads(_GOLDEN.read_text(encoding="utf-8"))
    return data["questions"] if isinstance(data, dict) else data


def load_recordings(path: pathlib.Path) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload["results"]


def check_item(item: dict, res: dict, truth: dict) -> tuple[bool, list[str]]:
    """纯函数：按问题声明的 dims 逐维度断言（概览指标 / 趋势 / 品类 / 区域），返回 (是否通过, 失败归因)。

    真值来自 eval/truths.build()（双路交叉校验），与 agent 的技能模板 SQL 分开实现。
    """
    dims = item.get("dims") or [item.get("category", "overview")]
    findings: dict[str, dict] = {}
    for f in res.get("findings") or []:
        findings.setdefault(f.get("skill"), f)
    reasons = []

    if "overview" in dims:
        m = res.get("metrics") or {}
        if m.get("total_revenue") is None:
            reasons.append("overview:缺核心指标")
        else:
            if abs(float(m["total_revenue"]) - truth["revenue"]) >= 1.0:
                reasons.append("overview:营收不一致")
            if int(m.get("order_count") or -1) != truth["count"]:
                reasons.append("overview:订单数不一致")
            if abs(float(m.get("aov") or 0) - truth["aov"]) >= 1.0:
                reasons.append("overview:客单价不一致")

    for dim in dims:
        if dim == "overview":
            continue
        key, marker = _DIM_KEY[dim]
        f = findings.get(dim)
        if not f:
            reasons.append(f"{dim}:维度缺失")
            continue
        rows = f.get("rows") or []
        expected = {"revenue-trend": truth["months"],
                    "category-breakdown": truth["cats"],
                    "region-analysis": truth["regions"]}[dim]
        need = min(12, len(expected)) if dim == "revenue-trend" else len(expected)
        if len(rows) < need:
            reasons.append(f"{dim}:行数不足({len(rows)}<{need})")
            continue
        got = {}
        for r in rows:
            if not isinstance(r.get("revenue"), (int, float)):
                reasons.append(f"{dim}:缺 revenue 列")
                break
            got[r.get(key)] = float(r["revenue"])
        if set(got) != set(expected):
            reasons.append(f"{dim}:维度集合不一致")
            continue
        bad = [k for k, v in got.items() if abs(v - float(expected[k])) >= 1.0]
        if bad:
            reasons.append(f"{dim}:数值不一致({len(bad)}行)")
        if marker not in (f.get("summary") or ""):
            reasons.append(f"{dim}:结论措辞缺失")
        if dim != "revenue-trend":
            top = truth["top_cat"] if dim == "category-breakdown" else truth["top_region"]
            if rows and rows[0].get(key) != top:
                reasons.append(f"{dim}:首位定义不一致")
        if dim == "revenue-trend":
            peak = max(got, key=got.get) if got else None
            if peak != truth["top_month"]:
                reasons.append(f"{dim}:峰值月份不一致")
            if got and abs(sum(got.values()) - truth["revenue"]) >= len(got):
                reasons.append(f"{dim}:合计与总营收不一致")

    missing = [k for k in item.get("expect_keywords", []) if k not in res.get("markdown", "")]
    if missing:
        reasons.append("缺关键词:" + ",".join(missing))
    return (not reasons), reasons


def _run_golden(llm, recordings: dict | None = None, judge_llm=None) -> dict:
    truth = truths.build()
    items = load_golden()
    print("独立真值（双路交叉校验通过）：" + truths.summary(truth) + "\n")
    rows = []
    first_report = None
    for item in items:
        try:
            if recordings is not None:
                res = recordings.get(item["q"])
                if res is None:
                    raise KeyError("录制结果缺失")
            else:
                res = loop.run(item["q"], llm=llm, auto_approve=True, verbose=False)
        except Exception as e:
            rows.append({"item": item, "ok": False, "reasons": [f"异常:{e}"],
                         "score": 0, "report": None})
            print(f"[FAIL] [{item['category']}] {item['q']} | 异常:{e}")
            continue
        if first_report is None:
            first_report = res
        ok, reasons = check_item(item, res, truth)
        verdict = judge.judge_report(item["q"], res, judge_llm, item=item, truths=truth)
        rows.append({"item": item, "ok": ok, "reasons": reasons,
                     "score": verdict["score"], "judge_reasons": verdict.get("reasons", ""),
                     "judge_mode": verdict.get("mode", "rule"), "report": res})
        mark = "PASS" if ok else "FAIL"
        tail = "" if ok else " | " + "；".join(reasons)
        print(f"[{mark}] [{item['category']:<18}] {item['q']}{tail}")

    total = len(rows)
    passed = sum(r["ok"] for r in rows)
    by_cat = defaultdict(lambda: [0, 0])
    by_split = defaultdict(lambda: [0, 0])
    for r in rows:
        cat, split = r["item"]["category"], r["item"].get("split", "dev")
        for bucket in (by_cat[cat], by_split[split]):
            bucket[1] += 1
            bucket[0] += int(r["ok"])
    taxonomy = Counter(reason.split(":")[0] for r in rows for reason in r["reasons"])

    print("\n分类通过率：")
    for cat in _CATEGORIES:
        p, n = by_cat.get(cat, [0, 0])
        print(f"  {cat:<20}{p}/{n}")
    print("分档通过率："
          + "  ".join(f"{k} {v[0]}/{v[1]}" for k, v in sorted(by_split.items())))
    if taxonomy:
        print("失败归因：" + "  ".join(f"{k}×{v}" for k, v in taxonomy.most_common()))
    hold = by_split.get("holdout", [0, 0])
    print(f"金标准：{passed}/{total}（留出 {hold[0]}/{hold[1]}）\n")
    scores = [r["score"] for r in rows]
    return {"passed": passed, "total": total, "by_cat": dict(by_cat),
            "by_split": dict(by_split), "rows": rows, "first_report": first_report,
            "scores": scores,
            "llm_scores": [r["score"] for r in rows if r["judge_mode"] == "llm"],
            "rule_scores": [r["score"] for r in rows if r["judge_mode"] != "llm"],
            "by_mode": dict(Counter(r["judge_mode"] for r in rows))}


def _judge_llm(replay: bool, llm):
    """回放模式不调用在线裁判，避免把录制结果与实时评审混为一个口径。"""
    return None if replay else llm


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    replay = "--replay" in argv
    recordings = None
    if replay:
        path = pathlib.Path(_RECORDINGS / "scripted.json")
        for a in argv:
            if a.startswith("--recordings="):
                path = pathlib.Path(a.split("=", 1)[1])
        recordings = load_recordings(path)
        print(f"回放模式：{path.name}（{len(recordings)} 条录制结果）\n")

    config.ensure_db()
    llm = LLM()

    print("=" * 56)
    print("① 金标准回归（6 类 × 6，含留出集）")
    print("=" * 56)
    # 在线模式逐份交给 LLM 裁判；离线回放强制规则 rubric，口径不混
    g = _run_golden(llm, recordings, judge_llm=_judge_llm(replay, llm))

    print("=" * 56)
    print("② 修复循环基准（循环能否读错误后继续、能否按 max_steps 终止）")
    print("=" * 56)
    rb = repair_bench.run_bench()
    print(f"{'用例':<18}{'类型':<12}{'单步':<6}{'自纠错':<6}{'步数'}")
    for d in rb["detail"]:
        print(f"{d['case']:<18}{d['kind']:<12}{'PASS' if d['baseline'] else 'FAIL':<6}"
              f"{'PASS' if d['repair'] else 'FAIL':<6}{d['steps']}")
    print("\n按故障类型：")
    for kind, k in sorted(rb["by_kind"].items()):
        print(f"  {kind:<12} 单步 {k['baseline']}/{k['n']}  自纠错 {k['repair']}/{k['n']}")
    print(f"\n单步 {rb['baseline_rate']:.1f}% → 读错重试 {rb['repair_rate']:.1f}%"
          f"（平均 {rb['avg_repair_steps']:.1f} 步）")
    print("注：attempts 为预先写好的 SQL 序列，数字是构造值，只证明循环终止与重试生效，"
          "不作为自纠错能力指标；能力度量见 python -m eval.selfcheck_bench\n")

    print("=" * 56)
    print("③ 报告质量评审（逐份报告，规则/LLM 分榜）")
    print("=" * 56)
    scores = g["scores"]
    mean = sum(scores) / len(scores) if scores else 0.0
    rule_scores, llm_scores = g["rule_scores"], g["llm_scores"]
    if rule_scores:
        rule_mean = sum(rule_scores) / len(rule_scores)
        rule_ge4 = sum(1 for s in rule_scores if s >= 4)
        print(f"规则 rubric：均值 {rule_mean:.2f}/5，≥4 分 {rule_ge4}/{len(rule_scores)}")
    else:
        print("规则 rubric：SKIP（在线模式逐份使用 LLM 裁判）")
    if llm_scores:
        llm_mean = sum(llm_scores) / len(llm_scores)
        llm_ge4 = sum(1 for s in llm_scores if s >= 4)
        print(f"LLM 评审：均值 {llm_mean:.2f}/5，≥4 分 {llm_ge4}/{len(llm_scores)}")
        low = [r for r in g["rows"] if r["judge_mode"] == "llm" and r["score"] < 4]
        if low:
            print(f"低于 4 分的 {len(low)} 份：")
            for r in low:
                print(f"  {r['score']}/5 [{r['item']['category']}] {r['item']['q']}"
                      f" — {(r.get('judge_reasons') or '')[:90]}")
    else:
        print("LLM 评审：SKIP（离线回放或裁判降级）")
    print(f"评审模式分布：{g['by_mode']}\n")

    print("=" * 56)
    # 门禁不再用构造值（repair_bench 的 improvement 只证明循环能重试）。
    # 改用确定性断言：语义变异必须全部检出、正确查询零误报。
    det = selfcheck_bench.detect(selfcheck_bench._ctx())
    ok_all = (g["passed"] == g["total"] and min(scores, default=0) >= 4
              and det["recall"] == det["n"] and det["fp"] == 0)
    hold = g["by_split"].get("holdout", [0, 0])
    rlo, _ = det["recall_ci"]
    _, fhi = det["fp_ci"]
    print(f"总评：{'PASS' if ok_all else 'FAIL'} | "
          f"金标准 {g['passed']}/{g['total']}（留出 {hold[0]}/{hold[1]}） | "
          f"语义错检出 {det['recall']}/{det['n']}（Wilson 95% 下界 {rlo*100:.1f}%；"
          f"误报 {det['fp']}/{det['ctrl']}，上界 {fhi*100:.1f}%） | "
          f"质量均值 {mean:.2f}/5")
    u = otel.usage_summary()
    if u["llm_calls"]:
        print(f"LLM 用量：{u['llm_calls']} 次调用，token "
              f"{u['prompt_tokens']}+{u['completion_tokens']}，成本 ${u['cost_usd']:.4f}，"
              f"延迟 p50 {u['latency_ms'].get('p50', 'n/a')}ms"
              f" / p95 {u['latency_ms'].get('p95', 'n/a')}ms")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
