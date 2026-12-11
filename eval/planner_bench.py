# 规划层评测：技能路由与维度覆盖（规划是报告质量的入口，错了下游全错）。
# 真值：金标准 36 题的人工标注 dims + 8 条规划压力题。
#   规划器契约会强制补 overview（_normalize），因此期望集 = dims ∪ {overview}，
#   否则非 overview 题恒差一项，exact 失去区分度。
# 对照：关键词规则（离线兜底）vs LLM 规划器，逐题配对 + McNemar 精确检验。
# 指标：exact（技能集合完全一致）、micro P/R/F1、漏规划/多规划、契约合法率、降级率。
#
# 用法：
#   python -m eval.planner_bench                # 只跑关键词基线（离线，无 API 成本）
#   python -m eval.planner_bench --llm          # 加跑在线规划器（需 LLM_API_KEY）
#   python -m eval.planner_bench --prompt-fix   # 再跑「最小化约束」提示变体（含 --llm）
import argparse
import csv
import datetime
import json
import pathlib
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agents import planner as planner_mod
from agents.react import extract_json
from eval.bird_mcnemar import mcnemar_exact
from eval.selfcheck_bench import wilson_ci

# 手工规划压力题：期望维度即题面显式要求（含糊题按最小可用维度标注）
_STRESS = [
    ("客单价和完成订单数是多少", ["overview"]),
    ("最近一年每个月卖了多少钱", ["revenue-trend"]),
    ("哪些地区卖得最好", ["region-analysis"]),
    ("数码和家居品类各占多少", ["category-breakdown"]),
    ("整体营收、月度趋势、品类占比、区域分布我都想看",
     ["overview", "revenue-trend", "category-breakdown", "region-analysis"]),
    ("华东区域和品类结构对比一下", ["region-analysis", "category-breakdown"]),
    ("最近三个月营收是否在增长，哪个区域贡献最大", ["revenue-trend", "region-analysis"]),
    ("一共完成了多少订单", ["overview"]),
]


def load_cases() -> list:
    gold = json.loads((ROOT / "eval" / "golden.json").read_text(encoding="utf-8"))
    cases = [{"q": g["q"], "dims": g["dims"], "category": g.get("category", "?"),
              "split": g.get("split", "dev"), "source": "golden"} for g in gold]
    for q, dims in _STRESS:
        cases.append({"q": q, "dims": dims, "category": "stress",
                      "split": "dev", "source": "stress"})
    for c in cases:
        c["expect"] = sorted(set(c["dims"]) | {"overview"})
    return cases


def score_plan(pred: list, expect: list) -> dict:
    """技能集合打分：exact 为集合完全一致；extra 是多规划的维度，missing 是漏规划的。"""
    P = {x["skill"] for x in pred if isinstance(x, dict) and x.get("skill")}
    E = set(expect) | {"overview"}
    return {"skills": sorted(P), "exact": P == E,
            "tp": len(P & E), "fp": len(P - E), "fn": len(E - P),
            "extra": sorted(P - E), "missing": sorted(E - P)}


def _micro(rows, key) -> dict:
    tp = sum(r[key]["tp"] for r in rows)
    fp = sum(r[key]["fp"] for r in rows)
    fn = sum(r[key]["fn"] for r in rows)
    p = tp / (tp + fp) if tp + fp else 1.0
    rec = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * p * rec / (p + rec) if p + rec else 0.0
    return {"precision": p, "recall": rec, "f1": f1}


def _run_llm_case(llm, q: str, schema: str, context: str, sys_prompt: str | None = None) -> dict:
    """跑一次在线规划；捕获原始响应（判契约）与关键词兜底是否被触发（判降级）。

    sys_prompt 非空时临时替换 _PLAN_SYS（提示变体消融），其余路径不变。
    """
    raw, fell_back = [], {"hit": False}
    orig_kw, orig_chat = planner_mod._keyword_plan, llm.chat
    orig_sys = planner_mod._PLAN_SYS

    def kw_spy(question):
        fell_back["hit"] = True
        return orig_kw(question)

    def chat_spy(*a, **k):
        text = orig_chat(*a, **k)
        raw.append(text)
        return text

    planner_mod._keyword_plan = kw_spy
    llm.chat = chat_spy
    if sys_prompt:
        planner_mod._PLAN_SYS = sys_prompt
    try:
        subs = planner_mod.plan(q, schema, llm, verbose=False, context=context)
    finally:
        planner_mod._keyword_plan = orig_kw
        llm.chat = orig_chat
        planner_mod._PLAN_SYS = orig_sys

    text = raw[0] if raw else ""
    try:
        contract = planner_mod._normalize(extract_json(text or "")) is not None
    except Exception:
        contract = False
    return {"subs": subs, "contract": contract, "fallback": fell_back["hit"]}


def _print_mode(name: str, rows: list, key: str) -> None:
    n = len(rows)
    k = sum(r[key]["exact"] for r in rows)
    lo, hi = wilson_ci(k, n)
    m = _micro(rows, key)
    over = sum(1 for r in rows if r[key]["extra"])
    miss = sum(1 for r in rows if r[key]["missing"])
    print(f"\n== {name} ==")
    print(f"exact {k}/{n} = {k / n * 100:.1f}%（Wilson 95% CI [{lo * 100:.1f}%, {hi * 100:.1f}%]）")
    print(f"micro P/R/F1 = {m['precision']:.3f} / {m['recall']:.3f} / {m['f1']:.3f}")
    print(f"多规划 {over} 题 / 漏规划 {miss} 题")


def _by_category(rows: list) -> None:
    cats = []
    for r in rows:
        if r["category"] not in cats:
            cats.append(r["category"])
    modes = [k for k in ("kw", "llm", "llm_fix") if k in rows[0]]
    print("\n按类别（exact：" + " / ".join(modes) + "）：")
    groups = [(c, [r for r in rows if r["category"] == c]) for c in cats]
    groups += [(f"split={s}", [r for r in rows if r["split"] == s])
               for s in ("dev", "holdout")]
    for name, sub in groups:
        if not sub:
            continue
        counts = [f"{sum(r[k]['exact'] for r in sub)}/{len(sub)}" for k in modes]
        print(f"  {name:20s} " + "  /  ".join(counts))


def _paired(rows: list, a: str, b: str) -> tuple[int, int, float]:
    n1 = sum(1 for r in rows if r[a]["exact"] and not r[b]["exact"])
    n2 = sum(1 for r in rows if r[b]["exact"] and not r[a]["exact"])
    return n1, n2, mcnemar_exact(n1, n2)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true", help="加跑在线 LLM 规划器")
    ap.add_argument("--prompt-fix", action="store_true",
                    help="加跑最小化提示变体（隐含 --llm）")
    ap.add_argument("--out", default=str(ROOT / "reports" / "planner_bench.json"))
    ap.add_argument("--csv", default=None, help="逐题工件 CSV 路径")
    args = ap.parse_args()
    if args.prompt_fix:
        args.llm = True

    import config
    from semantics import context as sem_context
    from storage.factory import get_dataset_store
    from telemetry import otel

    config.ensure_db()
    otel.setup()
    schema = get_dataset_store().schema_summary(tenant_id="demo")
    db_path = config.analytics_path()
    truth = sem_context.truth_context("demo", db_path)
    cases = load_cases()

    t0 = time.perf_counter()
    for c in cases:
        c["kw"] = score_plan(planner_mod.plan(c["q"], schema, None), c["expect"])

    llm = None
    if args.llm:
        from llm.client import LLM
        llm = LLM()
        if not llm.online:
            print("需要 LLM_API_KEY 才能跑在线规划器；先只跑关键词基线。")
            args.llm = False
    usage = {}
    if args.llm:
        for c in cases:
            sem_text, _ = sem_context.semantic_text(
                c["q"], db_path, tenant_id="demo", span=truth.get("span"))
            got = _run_llm_case(llm, c["q"], schema, sem_text)
            c["llm"] = score_plan(got["subs"], c["expect"])
            c["llm"].update(contract=got["contract"], fallback=got["fallback"])
        usage["llm"] = otel.usage_summary()

    if args.prompt_fix:
        fix_sys = planner_mod._PLAN_SYS + "\n只拆解问题中明确要求的分析维度；问题没明确要求的维度不要自行扩展。"
        for c in cases:
            sem_text, _ = sem_context.semantic_text(
                c["q"], db_path, tenant_id="demo", span=truth.get("span"))
            got = _run_llm_case(llm, c["q"], schema, sem_text, sys_prompt=fix_sys)
            c["llm_fix"] = score_plan(got["subs"], c["expect"])
            c["llm_fix"].update(contract=got["contract"], fallback=got["fallback"])
        usage["llm_fix"] = otel.usage_summary()

    days = datetime.date.today().strftime("%Y%m%d")
    csv_path = pathlib.Path(args.csv or ROOT / "eval" / "runs" / f"planner_per_case_{days}.csv")
    fields = ["q", "source", "category", "split", "expect", "kw_skills", "kw_exact",
              "kw_extra", "kw_missing", "llm_skills", "llm_exact", "llm_extra",
              "llm_missing", "llm_contract", "llm_fallback", "llm_fix_skills",
              "llm_fix_exact", "llm_fix_extra", "llm_fix_missing",
              "llm_fix_contract", "llm_fix_fallback"]
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for c in cases:
            row = {"q": c["q"], "source": c["source"], "category": c["category"],
                   "split": c["split"], "expect": "|".join(c["expect"]),
                   "kw_skills": "|".join(c["kw"]["skills"]),
                   "kw_exact": int(c["kw"]["exact"]),
                   "kw_extra": "|".join(c["kw"]["extra"]),
                   "kw_missing": "|".join(c["kw"]["missing"])}
            for mode, prefix in (("llm", "llm"), ("llm_fix", "llm_fix")):
                if mode in c:
                    row.update({f"{prefix}_skills": "|".join(c[mode]["skills"]),
                                f"{prefix}_exact": int(c[mode]["exact"]),
                                f"{prefix}_extra": "|".join(c[mode]["extra"]),
                                f"{prefix}_missing": "|".join(c[mode]["missing"]),
                                f"{prefix}_contract": int(c[mode]["contract"]),
                                f"{prefix}_fallback": int(c[mode]["fallback"])})
            w.writerow(row)

    print(f"规划层评测：{len(cases)} 题（金标准 {len(cases) - len(_STRESS)} + 压力 {len(_STRESS)}）")
    print(f"耗时 {time.perf_counter() - t0:.1f}s")
    _print_mode("关键词规则（离线兜底）", cases, "kw")
    if args.llm:
        _print_mode("LLM 规划器（在线）", cases, "llm")
        b, c_, p = _paired(cases, "kw", "llm")
        print(f"\n配对（exact，keyword vs llm）：keyword 对 & llm 错 = {b}，"
              f"llm 对 & keyword 错 = {c_}（McNemar 精确 p = {p:.4f}）")
    if args.prompt_fix:
        _print_mode("LLM 规划器（最小化提示）", cases, "llm_fix")
        b, c_, p = _paired(cases, "kw", "llm_fix")
        print(f"\n配对（exact，keyword vs llm_fix）：keyword 对 & fix 错 = {b}，"
              f"fix 对 & keyword 错 = {c_}（McNemar 精确 p = {p:.4f}）")
        b, c_, p = _paired(cases, "llm", "llm_fix")
        print(f"配对（exact，llm vs llm_fix）：llm 对 & fix 错 = {b}，"
              f"fix 对 & llm 错 = {c_}（McNemar 精确 p = {p:.4f}）")
    if args.llm:
        n = len(cases)
        for key, label in (("llm", "llm"), ("llm_fix", "llm_fix")):
            if key in usage:
                bad = sum(1 for c in cases if not c[key]["contract"])
                fb = sum(c[key]["fallback"] for c in cases)
                print(f"{label} 契约合法 {n - bad}/{n}；关键词兜底 {fb}/{n}")
        u = otel.usage_summary()
        print(f"LLM 用量（全部）：{u['llm_calls']} 次；token {u['prompt_tokens']}+"
              f"{u['completion_tokens']}；成本 ${u['cost_usd']:.4f}；"
              f"延迟 p50 {u['latency_ms'].get('p50', '-')}ms / p95 {u['latency_ms'].get('p95', '-')}ms")
        if "llm_fix" in usage:
            d_calls = usage["llm_fix"]["llm_calls"] - usage["llm"]["llm_calls"]
            d_cost = usage["llm_fix"]["cost_usd"] - usage["llm"]["cost_usd"]
            print(f"其中提示变体一次：{d_calls} 次调用，${d_cost:.4f}")
    _by_category(cases)

    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {"n": len(cases), "llm": bool(args.llm),
               "prompt_fix": bool(args.prompt_fix), "cases": []}
    for c in cases:
        item = {k: c[k] for k in ("q", "source", "category", "split", "expect", "kw")}
        for mode in ("llm", "llm_fix"):
            if mode in c:
                item[mode] = c[mode]
        payload["cases"].append(item)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n逐题工件：{csv_path}")
    print(f"明细 JSON：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
