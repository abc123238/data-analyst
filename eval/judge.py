# 报告质量评审：在线用 LLM-as-judge（1-5 分，多维）；离线用可解释的规则 rubric 兜底。
# 规则 rubric 不再「凑满分母」：按问题声明的 dims 逐维度核对数据正确性、覆盖与结构，
# 任一维度数据不符最高 4 分，缺维度最高 3 分——分数是扣出来的，不是默认送的。
import pathlib
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from agents.react import extract_json
from tools import db

_RUBRIC_SYS = """你是严格的数据分析报告评审。对报告从三个维度打 1-5 分并给总分：
- faithfulness：结论是否有数据支撑、无杜撰
- completeness：是否覆盖了问题涉及的维度
- clarity：结构是否清晰、可读
只输出 JSON：{"score":1-5,"faithfulness":1-5,"completeness":1-5,"clarity":1-5,"reasons":"简述"}
"""

_DIM_KEY = {
    "revenue-trend": ("month", "months"),
    "category-breakdown": ("category", "cats"),
    "region-analysis": ("region", "regions"),
}


def _fallback_truths() -> dict:
    row = db.query(
        "SELECT COUNT(*) AS n, ROUND(SUM(amount),2) AS revenue, "
        "ROUND(AVG(amount),2) AS aov FROM orders WHERE status='completed'")["rows"][0]
    return {"revenue": row["revenue"], "count": row["n"], "aov": row["aov"],
            "months": {}, "cats": {}, "regions": {},
            "top_month": "", "top_cat": "", "top_region": ""}


def _truth_line(truths: dict, dims: list) -> str:
    """只把问题涉及的维度写进裁判上下文：问品类的不该因「没写区域」被判不完整。"""
    parts = []
    if "overview" in dims:
        parts.append(f"总营收 {truths['revenue']:.2f}，完成订单 {truths['count']}，"
                     f"客单价 {truths['aov']:.2f}")
    if "revenue-trend" in dims:
        months = truths.get("months") or {}
        parts.append(f"月份数 {len(months)}，峰值月 {truths.get('top_month', '')}")
    if "category-breakdown" in dims:
        parts.append(f"品类 {truths.get('cats', {})}")
    if "region-analysis" in dims:
        parts.append(f"区域 {truths.get('regions', {})}")
    return "真值参考（仅本问题涉及的维度）：" + "；".join(parts or ["无"])


def judge_report(question: str, report: dict, llm=None, item: dict | None = None,
                 truths: dict | None = None) -> dict:
    """report 为 runtime.loop.run 的返回；返回 {score, mode, reasons}。

    item/truths 由 eval.run_eval 传入（含 dims 与独立真值）；单独调用时退化为概览真值。
    """
    if truths is None:
        truths = _fallback_truths()
    if llm is not None and getattr(llm, "online", False):
        try:
            md = report.get("markdown", "")[:4000]
            dims = (item or {}).get("dims") or ["overview"]
            truth_line = _truth_line(truths, dims)
            user = (f"问题：{question}\n关键指标：{report.get('metrics')}\n"
                    f"图表数：{len(report.get('charts', []))}\n{truth_line}\n\n报告：\n{md}")
            txt = llm.chat(_RUBRIC_SYS, user, temperature=0.0)
            j = extract_json(txt)
            if isinstance(j, dict) and "score" in j:
                return {"score": int(j["score"]), "mode": "llm",
                        "reasons": j.get("reasons", ""), "detail": j}
        except Exception:
            pass
    return _rule_judge(report, item, truths)


def _rule_judge(report: dict, item: dict | None, truths: dict) -> dict:
    """离线规则 rubric：忠实度（数据是否与真值一致）+ 覆盖率（维度是否齐全）+ 结构。"""
    dims = (item or {}).get("dims") or [(item or {}).get("category", "overview")]
    findings: dict[str, dict] = {}
    for f in report.get("findings") or []:
        findings.setdefault(f.get("skill"), f)
    md = report.get("markdown", "")
    metrics = report.get("metrics") or {}
    charts = report.get("charts") or []

    passed, reasons = 0, []
    for dim in dims:
        if dim == "overview":
            good = (metrics.get("total_revenue") is not None
                    and abs(float(metrics["total_revenue"]) - truths["revenue"]) < 1.0
                    and int(metrics.get("order_count") or -1) == truths["count"]
                    and abs(float(metrics.get("aov") or 0) - truths["aov"]) < 1.0)
            reasons.append(("√ " if good else "× ") + "概览指标与真值")
        else:
            key, tkey = _DIM_KEY[dim]
            expected = truths.get(tkey, {})
            rows = (findings.get(dim) or {}).get("rows") or []
            need = min(12, len(expected)) if dim == "revenue-trend" else len(expected)
            good = bool(rows) and len(rows) >= max(1, need) and all(
                abs(float(r.get("revenue", 0)) - float(expected.get(r.get(key), -1e12))) < 1.0
                for r in rows)
            reasons.append(("√ " if good else "× ") + dim)
        passed += bool(good)
    total = max(1, len(dims))
    fidelity = passed / total

    covered = sum(1 for d in dims
                  if (d == "overview" and metrics) or (d != "overview" and findings.get(d)))
    coverage = covered / total

    struct = 0.0
    struct += 0.4 if ("## 整体概览" in md or metrics) else 0.0
    struct += 0.3 if charts else 0.0
    struct += 0.3 if md.count("|") >= 6 else 0.0

    raw = 1 + 4 * (0.55 * fidelity + 0.30 * coverage + 0.15 * struct)
    score = max(1, min(5, round(raw)))
    if fidelity < 1:
        score = min(score, 4)          # 数据对不上，不能给满分
    if coverage < 1:
        score = min(score, 3)          # 缺维度，最多及格线
    return {"score": score, "mode": "rule",
            "reasons": "；".join(reasons) + f"（忠实 {fidelity:.0%}，覆盖 {coverage:.0%}，结构 {struct:.0%}）",
            "detail": {"fidelity": round(fidelity, 3), "coverage": round(coverage, 3),
                       "structure": round(struct, 3)}}


def main() -> int:
    import config
    from eval import truths
    from runtime import loop
    config.ensure_db()
    q = "近两年营收趋势和各品类占比怎么样"
    rep = loop.run(q, llm=None, auto_approve=True, verbose=False)
    j = judge_report(q, rep, item={"dims": ["revenue-trend", "category-breakdown"]},
                     truths=truths.build())
    print(f"评分：{j['score']}/5（{j['mode']}）")
    print(f"理由：{j['reasons']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
