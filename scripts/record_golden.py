# 录制金标准结果，供 eval.run_eval --replay 离线回放。
#   python scripts/record_golden.py            # 离线脚本策略（确定性模板，用于 CI）
#   python scripts/record_golden.py --llm      # 真实模型（需要 DEEPSEEK_API_KEY）
# 产物：eval/recordings/{scripted,llm}.json。回放时不再执行流水线，只看「录下来的真实产出」。
import argparse
import datetime
import json
import pathlib
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config
from llm.client import LLM
from runtime import loop
from eval import run_eval
from telemetry import otel

_OUT = ROOT / "eval" / "recordings"


def _run_metrics() -> dict:
    """本进程的 LLM 调用/token/延迟汇总；单价未配置时成本如实记 0。"""
    snap = otel.snapshot()
    calls = sum(c["value"] for c in snap["counters"] if c["name"] == "llm_calls_total")
    tokens = {"prompt": 0.0, "completion": 0.0}
    for c in snap["counters"]:
        if c["name"] == "llm_tokens_total":
            tokens[c["labels"].get("kind", "other")] = c["value"]
    cost = sum(c["value"] for c in snap["counters"] if c["name"] == "llm_cost_usd_total")
    lat = next((h for h in snap["histograms"] if h["name"] == "llm_latency_ms"), {})
    return {"llm_calls": int(calls),
            "prompt_tokens": int(tokens.get("prompt", 0)),
            "completion_tokens": int(tokens.get("completion", 0)),
            "cost_usd": round(cost, 6),
            "latency_ms": {k: lat.get(k) for k in ("p50", "p95") if lat.get(k) is not None}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true", help="用真实 LLM 录制（需 API key）")
    ap.add_argument("--name", default=None, help="录制文件名（默认 llm / scripted）")
    ap.add_argument("--only", default=None, help="只录制包含该关键词的问题（调试用）")
    args = ap.parse_args()

    config.ensure_db()
    llm = LLM() if args.llm else None
    if args.llm and not llm.online:
        print("需要 DEEPSEEK_API_KEY 才能用真实模型录制；或去掉 --llm 生成离线录制。")
        return 2

    items = run_eval.load_golden()
    if args.only:
        items = [it for it in items if args.only in it["q"]]
    t0 = time.perf_counter()
    results = {}
    ok = 0
    for it in items:
        try:
            res = loop.run(it["q"], llm=llm, auto_approve=True, verbose=False)
            results[it["q"]] = res
            ok += 1
            print(f"[REC ] {it['category']:<18} {it['q']}")
        except Exception as e:                     # 单条失败不中断，缺的条目回放时会显式失败
            print(f"[SKIP] {it['category']:<18} {it['q']} | {e}")

    name = args.name or ("llm" if (llm is not None and llm.online) else "scripted")
    _OUT.mkdir(parents=True, exist_ok=True)
    path = _OUT / f"{name}.json"
    elapsed = round(time.perf_counter() - t0, 1)
    metrics = _run_metrics()
    payload = {
        "meta": {"policy": "llm" if (llm and llm.online) else "scripted",
                 "model": getattr(llm, "model", None) if llm else None,
                 "base_url": (getattr(llm, "base", "") or None) if llm else None,
                 "temperature": getattr(llm, "temperature", None) if llm else None,
                 "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
                 "elapsed_seconds": elapsed,
                 "n_recorded": ok, "n_questions": len(items),
                 "metrics": metrics},
        "results": results,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n录制完成：{ok}/{len(items)} 条 → {path}（{path.stat().st_size // 1024} KB，"
          f"{elapsed}s）")
    if metrics["llm_calls"]:
        print(f"LLM 调用 {metrics['llm_calls']} 次，token "
              f"{metrics['prompt_tokens']}+{metrics['completion_tokens']}，"
              f"成本 ${metrics['cost_usd']:.4f}（未配单价时为 0），"
              f"延迟 p95 {metrics['latency_ms'].get('p95', 'n/a')}ms")
    return 0 if ok == len(items) else 1


if __name__ == "__main__":
    raise SystemExit(main())
