# 工具协议 A/B：JSON 文本动作（现网）vs 原生 function calling（消融）。
# 同一 ReAct 循环、同一工具绑定、同一任务集——只换「模型怎么表达动作」。
# 任务集：金标准 36 题按 dims 展开的非 overview 子任务（40 条，逐题配对）；
#   overview 固定走离线模板（不经过 LLM），不参与协议对比。
# 指标：最终数据正确（按金标准真值逐维度比对）、首轮无修复、协议合法性、步骤、token/成本/耗时。
# 显著性：逐题配对 McNemar 精确检验。
#
# 用法：
#   python -m eval.protocol_bench            # 全量 40 题 × 2 协议（需 LLM_API_KEY）
#   python -m eval.protocol_bench --limit 6  # 冒烟
import argparse
import csv
import datetime
import hashlib
import json
import os
import pathlib
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config
from agents import explorer, react, verify
from eval import run_eval
from eval import truths as eval_truths
from eval.bird_mcnemar import mcnemar_exact
from eval.selfcheck_bench import wilson_ci
from llm.client import LLM
from semantics import context as sem_context
from skills import loader
from storage.factory import get_dataset_store
from telemetry import otel

_JSON_ACTIONS = {"run_sql", "run_python", "list_schema", "final"}
_NATIVE_NAMES = {"run_sql", "run_python", "list_schema", "final_answer"}


def build_tasks() -> list:
    gold = json.loads((ROOT / "eval" / "golden.json").read_text(encoding="utf-8"))
    tasks = []
    for g in gold:
        for dim in g["dims"]:
            if dim == "overview":
                continue
            tasks.append({"q": g["q"], "skill": dim, "category": g.get("category", "?"),
                          "split": g.get("split", "dev")})
    return tasks


def _classify_json(text) -> str:
    if text is None:
        return "api_none"
    obj = react.extract_json(text)
    if isinstance(obj, dict) and obj.get("action") in _JSON_ACTIONS:
        return "action"
    return "unparsed"


def _classify_native(msg) -> str:
    if not isinstance(msg, dict):
        return "api_none"
    calls = msg.get("tool_calls") or []
    if calls:
        name = ((calls[0].get("function") or {}).get("name"))
        return "tool_call" if name in _NATIVE_NAMES else "unknown_tool"
    return "text_final" if (msg.get("content") or "").strip() else "empty"


def _ckpt_path() -> pathlib.Path:
    return ROOT / "reports" / "protocol_checkpoint.json"


def _load_state(sig: str) -> dict:
    p = _ckpt_path()
    try:
        state = json.loads(p.read_text(encoding="utf-8"))
        if state.get("sig") == sig:
            return state
    except (OSError, ValueError):
        pass
    return {"sig": sig, "arms": {"json": [], "native": []}}


def _save_state(state: dict) -> None:
    p = _ckpt_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def _run_arm(tasks: list, llm, schema: str, sem_text: str, truth: dict,
             truth_gold: dict, skill_bodies: dict, arm: str, state: dict) -> dict:
    """跑一个协议臂（逐题检查点续跑）；返回逐题结果与协议分类计数、资源用量。

    资源按题记账：单题前后取 usage 差值，进程被杀也能从检查点恢复且成本不丢。
    """
    results = state["arms"].setdefault(arm, [])
    cls_all = []
    for r in results:
        for k, c in (r.get("proto_class") or {}).items():
            cls_all.extend([k] * c)
    orig_multi, orig_tools = llm.chat_multi, llm.chat_tools
    try:
        for i in range(len(results), len(tasks)):
            t = tasks[i]
            seen = []
            if arm == "json":
                def multi_spy(*a, **k):
                    text = orig_multi(*a, **k)
                    seen.append(_classify_json(text))
                    return text
                llm.chat_multi = multi_spy
            else:
                def tools_spy(*a, **k):
                    msg = orig_tools(*a, **k)
                    seen.append(_classify_native(msg))
                    return msg
                llm.chat_tools = tools_spy
            u0 = otel.usage_summary()
            t0 = time.perf_counter()
            try:
                res = explorer.investigate(
                    {"sub_question": t["q"], "skill": t["skill"]},
                    schema, skill_bodies.get(t["skill"]), llm, verbose=False,
                    tenant_id="demo", sem=sem_text, ctx=truth, protocol=arm)
            finally:
                llm.chat_multi, llm.chat_tools = orig_multi, orig_tools
            dt = time.perf_counter() - t0
            u1 = otel.usage_summary()
            issues = []
            if t["skill"] != "free-query" and res["rows"]:
                try:
                    issues = verify.check(t["skill"], res["rows"], truth, t["q"])
                except Exception:
                    issues = []
            # 主指标是「最终数据正确」：不退化成不变量自洽，直接按金标准真值逐维度比对；
            # 修复闭环两臂共用，不能把共用机制算成协议差异。
            # 首轮无修复（first_pass）单列，用来看两种协议各自触发修复的频率。
            ok, reasons = run_eval.check_item(
                {"dims": [t["skill"]], "expect_keywords": []},
                {"metrics": {}, "markdown": res["summary"],
                 "findings": [{"skill": t["skill"], "rows": res["rows"],
                               "summary": res["summary"]}]},
                truth_gold)
            ok = ok and bool(res["rows"])
            first_pass = ok and not res.get("degraded")
            row = {"q": t["q"], "skill": t["skill"], "category": t["category"],
                   "split": t["split"], "ok": ok, "first_pass": first_pass,
                   "rows": len(res["rows"]), "steps": res["steps"],
                   "stopped": res["stopped"], "degraded": bool(res.get("degraded")),
                   "repair_mode": res.get("repair_mode", "none"),
                   "fail_reasons": reasons,
                   "issue_codes": [x.get("code") for x in issues],
                   "calls": u1["llm_calls"] - u0["llm_calls"],
                   "prompt_tokens": u1["prompt_tokens"] - u0["prompt_tokens"],
                   "completion_tokens": u1["completion_tokens"] - u0["completion_tokens"],
                   "cost_usd": round(u1["cost_usd"] - u0["cost_usd"], 6),
                   "wall_s": round(dt, 1)}
            from collections import Counter
            row["proto_class"] = dict(Counter(seen)) if seen else {}
            results.append(row)
            _save_state(state)
            cls_all.extend(seen)
            flag = "OK" if ok else "FAIL"
            print(f"  [{arm} {i + 1}/{len(tasks)}] {t['skill']:<18s} "
                  f"{flag} rows={len(res['rows'])} steps={res['steps']} "
                  f"repair={row['repair_mode']} {dt:.1f}s", flush=True)
    finally:
        llm.chat_multi, llm.chat_tools = orig_multi, orig_tools
    return {"results": results, "protocol": cls_all,
            "wall_s": sum(r["wall_s"] for r in results),
            "calls": sum(r["calls"] for r in results),
            "prompt_tokens": sum(r["prompt_tokens"] for r in results),
            "completion_tokens": sum(r["completion_tokens"] for r in results),
            "cost_usd": sum(r["cost_usd"] for r in results)}


def _line(label: str, arm: dict) -> None:
    from collections import Counter
    n = len(arm["results"])
    ok = sum(r["ok"] for r in arm["results"])
    fp = sum(r["first_pass"] for r in arm["results"])
    lo, hi = wilson_ci(ok, n)
    clean = [r for r in arm["results"] if r["repair_mode"] == "none"]
    steps = (sum(r["steps"] for r in clean) / len(clean)) if clean else 0
    cls = Counter(arm["protocol"])
    print(f"== {label} ==")
    print(f"最终数据正确 {ok}/{n} = {ok / n * 100:.1f}%（Wilson [{lo * 100:.1f}%, {hi * 100:.1f}%]）；"
          f"首轮无修复 {fp}/{n}；平均步数（未修复任务）{steps:.2f}")
    print(f"协议分类：{dict(cls)}")
    print(f"资源：{arm['calls']} 次调用；token {arm['prompt_tokens']}+{arm['completion_tokens']}；"
          f"${arm['cost_usd']:.4f}；{arm['wall_s']:.1f}s")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 个任务（冒烟）")
    ap.add_argument("--out", default=str(ROOT / "reports" / "protocol_bench.json"))
    ap.add_argument("--csv", default=None)
    args = ap.parse_args()

    # 长时间批量跑对单次调用更敏感：环境未显式配置时用 30s 超时，
    # 配合逐题检查点，个别长尾最多拖慢单题而不是拖死全程
    os.environ.setdefault("LLM_TIMEOUT", "30")
    llm = LLM()
    if not llm.online:
        print("协议 A/B 需要在线模型（free-query 之外的探查全走 LLM）。")
        return 2

    config.ensure_db()
    otel.setup()
    schema = get_dataset_store().schema_summary(tenant_id="demo")
    db_path = config.analytics_path()
    truth = sem_context.truth_context("demo", db_path)
    truth_gold = eval_truths.build()
    sem_text, sem_source = sem_context.semantic_text(
        "整体分析", db_path, tenant_id="demo", span=truth.get("span"))
    skill_bodies = {s: loader.load(s) for s in ("revenue-trend", "category-breakdown",
                                                 "region-analysis")}

    tasks = build_tasks()
    if args.limit:
        tasks = tasks[:args.limit]
    sig = hashlib.md5("|".join(f"{t['q']}#{t['skill']}" for t in tasks).encode()).hexdigest()
    state = _load_state(sig)
    done = {a: len(rows) for a, rows in state["arms"].items()}
    print(f"工具协议 A/B：{len(tasks)} 个子任务；语义来源 {sem_source}；模型 {llm.model}")
    print("JSON 动作保真：LLMPolicy 文本协议；原生：tools/tool_calls，均绑定同一租户工具")
    if any(done.values()):
        print(f"检查点续跑：json 已完成 {done.get('json', 0)}，native 已完成 {done.get('native', 0)}")
    print()

    json_arm = _run_arm(tasks, llm, schema, sem_text, truth, truth_gold,
                        skill_bodies, "json", state)
    _line("JSON 文本动作（现网）", json_arm)
    native_arm = _run_arm(tasks, llm, schema, sem_text, truth, truth_gold,
                          skill_bodies, "native", state)
    _line("原生 function calling", native_arm)

    pairs = list(zip(json_arm["results"], native_arm["results"]))
    n = len(tasks)
    b = sum(1 for a, c in pairs if a["ok"] and not c["ok"])
    c_ = sum(1 for a, c in pairs if c["ok"] and not a["ok"])
    p = mcnemar_exact(b, c_)
    print(f"\n配对（最终数据正确）：json 对 & native 错 = {b}，native 对 & json 错 = {c_}"
          f"（McNemar 精确 p = {p:.4f}）")
    fb = sum(1 for a, c in pairs if a["first_pass"] and not c["first_pass"])
    fc = sum(1 for a, c in pairs if c["first_pass"] and not a["first_pass"])
    fp = mcnemar_exact(fb, fc)
    print(f"配对（首轮无修复）：json 对 & native 错 = {fb}，native 对 & json 错 = {fc}"
          f"（McNemar 精确 p = {fp:.4f}）")
    repairs = {arm: sum(1 for r in rows if r["repair_mode"] != "none")
               for arm, rows in (("json", json_arm["results"]),
                                 ("native", native_arm["results"]))}
    print(f"触发修复/兜底：{repairs}")

    days = datetime.date.today().strftime("%Y%m%d")
    csv_path = pathlib.Path(args.csv or ROOT / "eval" / "runs" / f"protocol_per_task_{days}.csv")
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["q", "skill", "category", "split",
              "json_ok", "json_steps", "json_stopped", "json_degraded", "json_repair",
              "native_ok", "native_steps", "native_stopped", "native_degraded",
              "native_repair", "json_issue_codes", "native_issue_codes",
              "json_fail_reasons", "native_fail_reasons"]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for a, c in zip(json_arm["results"], native_arm["results"]):
            w.writerow({"q": a["q"], "skill": a["skill"], "category": a["category"],
                        "split": a["split"],
                        "json_ok": int(a["ok"]), "json_steps": a["steps"],
                        "json_stopped": a["stopped"], "json_degraded": int(a["degraded"]),
                        "json_repair": a["repair_mode"],
                        "json_issue_codes": "|".join(str(x) for x in a["issue_codes"]),
                        "json_fail_reasons": "|".join(a["fail_reasons"]),
                        "native_ok": int(c["ok"]), "native_steps": c["steps"],
                        "native_stopped": c["stopped"],
                        "native_degraded": int(c["degraded"]),
                        "native_repair": c["repair_mode"],
                        "native_issue_codes": "|".join(str(x) for x in c["issue_codes"]),
                        "native_fail_reasons": "|".join(c["fail_reasons"])})

    payload = {"n": n, "model": llm.model, "temperature": llm.temperature,
               "metric": "run_eval.check_item 按技能逐维度比对金标准真值（eval/truths.build）",
               "json": json_arm, "native": native_arm, "repairs": repairs,
               "mcnemar": {"b": b, "c": c_, "p": p,
                           "first_pass": {"b": fb, "c": fc, "p": fp}}}
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n逐题工件：{csv_path}")
    print(f"明细 JSON：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
