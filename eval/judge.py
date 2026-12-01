# 报告质量评审：在线用 LLM-as-judge（1-5 分，多维），离线用规则兜底（可复现）。
import sys, pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from tools import db
from agents.react import extract_json

_RUBRIC_SYS = """你是严格的数据分析报告评审。对报告从三个维度打 1-5 分并给总分：
- faithfulness：结论是否有数据支撑、无杜撰
- completeness：是否覆盖了问题涉及的维度
- clarity：结构是否清晰、可读
只输出 JSON：{"score":1-5,"faithfulness":1-5,"completeness":1-5,"clarity":1-5,"reasons":"简述"}
"""


def _truth_revenue() -> float:
    return db.query("SELECT ROUND(SUM(amount),2) AS r FROM orders WHERE status='completed'")["rows"][0]["r"]


def judge_report(question: str, report: dict, llm=None) -> dict:
    """report 为 runtime.loop.run 的返回；返回 {score, mode, reasons}。"""
    if llm is not None and getattr(llm, "online", False):
        try:
            md = report.get("markdown", "")[:4000]
            user = (f"问题：{question}\n关键指标：{report.get('metrics')}\n"
                    f"图表数：{len(report.get('charts', []))}\n\n报告：\n{md}")
            txt = llm.chat(_RUBRIC_SYS, user, temperature=0.0)
            j = extract_json(txt)
            if isinstance(j, dict) and "score" in j:
                return {"score": int(j["score"]), "mode": "llm",
                        "reasons": j.get("reasons", ""), "detail": j}
        except Exception:
            pass
    return _rule_judge(report)


def _rule_judge(report: dict) -> dict:
    """离线规则评审：把 report 的结构化信号映射到 1-5 分。"""
    md = report.get("markdown", "")
    metrics = report.get("metrics", {})
    charts = report.get("charts", [])
    reasons = []
    score = 0

    if metrics.get("total_revenue") and metrics.get("order_count"):
        score += 2
        reasons.append("含核心指标(+2)")
    else:
        reasons.append("缺核心指标(+0)")

    if charts:
        score += 1
        reasons.append(f"含 {len(charts)} 张图(+1)")

    if "整体概览" in md and "结论" in md:
        score += 1
        reasons.append("有结论与概览(+1)")

    truth = _truth_revenue()
    rev = metrics.get("total_revenue") or 0
    if abs(rev - truth) < 1.0:
        score += 1
        reasons.append("营收与真值一致(+1)")
    else:
        reasons.append("营收与真值不一致(+0)")

    return {"score": max(1, min(5, score)), "mode": "rule", "reasons": "；".join(reasons)}


def main() -> int:
    from runtime import loop
    config_ok = True
    q = "近两年营收趋势和各品类占比怎么样"
    import config
    config.ensure_db()
    rep = loop.run(q, llm=None, auto_approve=True, verbose=False)
    j = judge_report(q, rep)
    print(f"评分：{j['score']}/5（{j['mode']}）")
    print(f"理由：{j['reasons']}")
    return 0 if config_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
