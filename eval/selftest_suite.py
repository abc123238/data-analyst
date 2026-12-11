# 评测集完整性自测：数量、分类覆盖、留出比例、故障类型矩阵，以及失败归因纯函数。
# 运行：python -m eval.selftest_suite
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import pathlib

from eval import bird_mcnemar, protocol_bench, repair_bench, run_eval, selfcheck_bench

_REQUIRED_CATS = {"overview", "revenue-trend", "category-breakdown",
                  "region-analysis", "mixed", "robustness"}
_REQUIRED_KINDS = {"column", "table", "syntax", "semantics",
                   "safety", "control", "multi", "termination"}


def main() -> int:
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" → {detail}" if detail else ""))

    gold = run_eval.load_golden()
    check("金标准数量 ≥30", len(gold) >= 30, f"{len(gold)} 条")
    check("问题不重复", len({g["q"] for g in gold}) == len(gold))

    cats = {g.get("category") for g in gold}
    check("分类覆盖完整", _REQUIRED_CATS <= cats, ",".join(sorted(cats)))
    per_cat = {c: sum(1 for g in gold if g.get("category") == c) for c in _REQUIRED_CATS}
    check("每类至少 5 条", all(v >= 5 for v in per_cat.values()), str(per_cat))

    hold = [g for g in gold if g.get("split") == "holdout"]
    ratio = len(hold) / len(gold)
    check("留出集占比 10%~30%", 0.10 <= ratio <= 0.30, f"{len(hold)}/{len(gold)}={ratio:.0%}")
    check("每条都有期望关键词", all(g.get("expect_keywords") for g in gold))
    check("每条都声明了评测维度 dims", all(g.get("dims") for g in gold))

    muts = selfcheck_bench._MUTATIONS
    check("语义变异 ≥24 条", len(muts) >= 24, f"{len(muts)} 条")
    check("变异名称不重复", len({m[1] for m in muts}) == len(muts))
    check("错误族覆盖 7 类", {"trunc", "scope", "scale", "dup", "contract", "count", "empty"}
          <= {m[0] for m in muts}, ",".join(sorted({m[0] for m in muts})))
    check("正确对照 ≥12 条", len(selfcheck_bench._CONTROLS) >= 12,
          f"{len(selfcheck_bench._CONTROLS)} 条")
    lo, hi = selfcheck_bench.wilson_ci(24, 24)
    check("Wilson：24/24 下界≈86%", 0.85 <= lo <= 0.87 and hi == 1.0, f"[{lo:.3f},{hi:.3f}]")
    flo, fhi = selfcheck_bench.wilson_ci(0, 12)
    check("Wilson：0/12 上界≈24%", flo == 0.0 and 0.23 <= fhi <= 0.26, f"[{flo:.3f},{fhi:.3f}]")

    fx = pathlib.Path(__file__).resolve().parent.parent / "eval" / "fixtures"
    base = bird_mcnemar.load_run(fx / "bird_mini_base.json")
    treat = bird_mcnemar.load_run(fx / "bird_mini_treat.json")
    pr = bird_mcnemar.pair(base["items"], treat["items"])
    check("McNemar：配对丢弃", pr["n"] == 10 and pr["dropped_base"] == 1
          and pr["dropped_treat"] == 0,
          f"n={pr['n']} drop={pr['dropped_base']}/{pr['dropped_treat']}")
    check("McNemar：2x2 计数", (pr["a"], pr["b"], pr["c"], pr["d"]) == (4, 0, 6, 0))
    check("McNemar：精确 p=0.03125",
          abs(bird_mcnemar.mcnemar_exact(0, 6) - 0.03125) < 1e-9)
    check("McNemar：对称时 p=1", bird_mcnemar.mcnemar_exact(5, 5) == 1.0)
    check("McNemar：无分歧 p=1", bird_mcnemar.mcnemar_exact(0, 0) == 1.0)
    x2, pchi = bird_mcnemar.mcnemar_chi2(0, 6)
    check("McNemar：χ²(cc) 对照", abs(x2 - 25 / 6) < 1e-9 and 0.03 <= pchi <= 0.05,
          f"χ²={x2:.2f} p={pchi:.4f}")

    from agents import planner
    from eval import planner_bench
    s1 = planner_bench.score_plan([{"skill": "overview"}], ["overview"])
    s2 = planner_bench.score_plan(
        [{"skill": "overview"}, {"skill": "revenue-trend"}], ["overview"])
    s3 = planner_bench.score_plan([{"skill": "overview"}], ["region-analysis"])
    check("规划打分：exact/多规划/漏规划",
          s1["exact"] and not s2["exact"] and s2["extra"] == ["revenue-trend"]
          and not s3["exact"] and s3["missing"] == ["region-analysis"])
    pcases = planner_bench.load_cases()
    check("规划评测集 ≥40 且问题不重复",
          len(pcases) >= 40 and len({c["q"] for c in pcases}) == len(pcases),
          f"{len(pcases)} 题")
    check("规划期望集必含 overview（契约维度）",
          all("overview" in c["expect"] for c in pcases))
    ext = planner.plan_external("按国家看营收", "schema", None, context="口径")
    check("外部库规划：单 free-query + 口径提示",
          len(ext) == 1 and ext[0]["skill"] == "free-query" and ext[0]["id"] == 1
          and "采信" in ext[0]["sub_question"])

    # 原生 function calling 策略：双轮闭环 + tool 角色回灌（用假 LLM，零 API 成本）
    from agents import react as react_mod

    class _FCLLM:
        def __init__(self):
            self.seen, self._n = [], 0

        def chat_tools(self, msgs, tools, temperature=None):
            self.seen.append([dict(m) for m in msgs])
            self._n += 1
            if self._n == 1:
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "type": "function",
                     "function": {"name": "run_sql",
                                  "arguments": "{\"sql\": \"SELECT 1\"}"}}]}
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c2", "type": "function",
                 "function": {"name": "final_answer",
                              "arguments": "{\"answer\": \"done\"}"}}]}

    fc = _FCLLM()
    fc_tools = {"run_sql": lambda sql: {"ok": True, "rows": [{"x": 1}],
                                        "columns": ["x"], "row_count": 1}}
    rr = react_mod.run_react("t", fc_tools, react_mod.NativeToolPolicy(fc),
                             max_steps=4, verbose=False)
    replay_ok = (len(fc.seen) > 1 and any(
        m.get("role") == "tool" and m.get("tool_call_id") == "c1" for m in fc.seen[1]))
    check("原生 FC：双轮闭环 + tool 观察回灌",
          rr["stopped"] == "final" and rr["final"].get("answer") == "done" and replay_ok,
          f"stopped={rr['stopped']}")
    specs = {t["function"]["name"] for t in react_mod.TOOLS_SPEC}
    check("原生 FC：工具规范完备",
          specs == {"run_sql", "run_python", "list_schema", "final_answer"})

    # 协议分类纯函数：A/B 的口径基础，必须把合法 final 与原生收尾计成合法动作
    check("协议分类：JSON 合法 final 不误判",
          protocol_bench._classify_json('{"action":"final","input":{"answer":"x"}}') == "action"
          and protocol_bench._classify_json("我觉得应该查一下") == "unparsed"
          and protocol_bench._classify_json(None) == "api_none")
    check("协议分类：原生 tool_call / text_final / empty",
          protocol_bench._classify_native({"tool_calls": [{"function": {"name": "run_sql"}}]})
          == "tool_call"
          and protocol_bench._classify_native({"tool_calls": [{"function": {"name": "calc"}}]})
          == "unknown_tool"
          and protocol_bench._classify_native({"content": "答案"}) == "text_final"
          and protocol_bench._classify_native({"content": ""}) == "empty"
          and protocol_bench._classify_native(None) == "api_none")

    cases = repair_bench._CASES
    check("故障注入数量 ≥30", len(cases) >= 30, f"{len(cases)} 例")
    check("故障类型覆盖", _REQUIRED_KINDS <= {c["kind"] for c in cases},
          ",".join(sorted({c["kind"] for c in cases})))
    check("用例名称不重复", len({c["name"] for c in cases}) == len(cases))
    check("每个用例有尝试序列", all(c.get("attempts") for c in cases))

    # check_item 纯函数：概览通过 / 营收错 / 维度缺失 / 趋势数值错
    truth = {
        "revenue": 1234.56, "count": 10, "aov": 123.46,
        "months": {"2024-01": 600.0, "2024-02": 634.56}, "top_month": "2024-02",
        "cats": {"数码": 900.0, "家居": 334.56}, "top_cat": "数码",
        "regions": {"华东": 700.0, "华南": 534.56}, "top_region": "华东",
    }
    item = {"dims": ["overview"], "expect_keywords": ["整体概览"]}
    good = {"metrics": {"order_count": 10, "total_revenue": 1234.56, "aov": 123.46},
            "findings": [], "markdown": "整体概览"}
    ok_good, r_good = run_eval.check_item(item, good, truth)
    ok_rev, r_rev = run_eval.check_item(
        item, {**good, "metrics": {"order_count": 10, "total_revenue": 999.0, "aov": 123.46}},
        truth)
    miss = run_eval.check_item(
        {"dims": ["region-analysis"], "expect_keywords": []},
        {"metrics": {}, "findings": [], "markdown": ""}, truth)
    trend_bad = run_eval.check_item(
        {"dims": ["revenue-trend"], "expect_keywords": ["营收由"]},
        {"metrics": {}, "findings": [{"skill": "revenue-trend",
                                      "rows": [{"month": "2024-01", "revenue": 1.0},
                                               {"month": "2024-02", "revenue": 634.56}],
                                      "summary": "营收由 600 增至 634.56"}],
         "markdown": "营收由"}, truth)
    check("归因：概览全通过", ok_good and not r_good)
    check("归因：营收不一致", (not ok_rev) and r_rev == ["overview:营收不一致"])
    check("归因：维度缺失", (not miss[0]) and miss[1] == ["region-analysis:维度缺失"])
    check("归因：趋势数值不一致", (not trend_bad[0]) and "revenue-trend:数值不一致(1行)" in trend_bad[1])

    # judge 规则 rubric：分数是扣出来的（全对=5；数据错≤4；缺维度≤3）
    from eval import judge
    full = {"metrics": {"total_revenue": 1234.56, "order_count": 10, "aov": 123.46},
            "charts": ["a.svg"],
            "findings": [
                {"skill": "revenue-trend", "summary": "营收由 600 增至 634.56",
                 "rows": [{"month": "2024-01", "revenue": 600.0},
                          {"month": "2024-02", "revenue": 634.56}]},
                {"skill": "region-analysis", "summary": "营收最高的是华东",
                 "rows": [{"region": "华东", "revenue": 700.0},
                          {"region": "华南", "revenue": 534.56}]}],
            "markdown": "## 整体概览\n| a | b |\n| c | d |"}
    dims = {"dims": ["overview", "revenue-trend", "region-analysis"]}
    j_full = judge.judge_report("q", full, item=dims, truths=truth)
    j_wrong = judge.judge_report(
        "q", {**full, "metrics": {"total_revenue": 1.0, "order_count": 10, "aov": 123.46}},
        item=dims, truths=truth)
    j_missing = judge.judge_report("q", {**full, "findings": []},
                                   item={"dims": ["region-analysis"]}, truths=truth)
    check("judge：维度全对给 5", j_full["score"] == 5, str(j_full["score"]))
    check("judge：数据不符 ≤4", j_wrong["score"] <= 4, str(j_wrong["score"]))
    check("judge：缺维度 ≤3", j_missing["score"] <= 3, str(j_missing["score"]))

    # 裁判接线回归：在线逐份传给 LLM；离线回放强制规则 rubric，两个分榜互不混口径
    class _FakeLLM:
        online = True

    fake_llm = _FakeLLM()
    check("judge：回放判定", run_eval._judge_llm(True, fake_llm) is None
          and run_eval._judge_llm(False, fake_llm) is fake_llm)

    gold_small = [
        {"q": f"q{i}", "category": "overview", "split": "dev",
         "dims": ["overview"], "expect_keywords": []}
        for i in (1, 2)
    ]
    rec = {g["q"]: good for g in gold_small}
    seen_llm = []
    orig = (run_eval.load_golden, run_eval.truths.build,
            run_eval.loop.run, run_eval.judge.judge_report)

    def fake_judge(q, report, llm=None, item=None, truths=None):
        seen_llm.append(llm)
        return {"score": 4, "mode": "llm" if llm is not None else "rule", "reasons": ""}

    try:
        run_eval.load_golden = lambda: gold_small
        run_eval.truths.build = lambda: truth
        run_eval.loop.run = lambda *a, **k: good
        run_eval.judge.judge_report = fake_judge
        live = run_eval._run_golden(fake_llm, judge_llm=fake_llm)
        replay = run_eval._run_golden(fake_llm, recordings=rec, judge_llm=None)
    finally:
        (run_eval.load_golden, run_eval.truths.build,
         run_eval.loop.run, run_eval.judge.judge_report) = orig

    check("judge：在线逐份传入 LLM",
          len(seen_llm) == 4 and all(x is fake_llm for x in seen_llm[:2])
          and all(x is None for x in seen_llm[2:]),
          f"calls={len(seen_llm)} llm={sum(x is fake_llm for x in seen_llm)}")
    check("judge：在线/离线分榜",
          live["llm_scores"] == [4, 4] and not live["rule_scores"]
          and replay["rule_scores"] == [4, 4] and not replay["llm_scores"],
          f"live={live['by_mode']} replay={replay['by_mode']}")

    all_ok = all(results)
    print(f"评测集自测：{'PASS' if all_ok else 'FAIL'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
