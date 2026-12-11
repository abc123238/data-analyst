# BIRD 配对显著性检验：逐题 2x2 + McNemar 精确检验 + 逐题工件 CSV。
#
# 只报「EX 从 41.4% 涨到 51.8%」是不够的——同一批题、同一次运行条件下，
# 涨的这 52 道题里有多少是「本来就对」，多少是「真的改对/改错」？
# McNemar 检验回答的正是这个问题：只看两种模式结论不一致的题（b/c），
# 在 H0「改对与改错的概率相同」下，b 应服从 Binomial(b+c, 0.5)。
# 这里用精确二项检验（小样本也成立），同时给出连续性校正 χ² 作对照。
#
# 运行：
#   python -m eval.bird_mcnemar reports/bird_once.json reports/bird_semantic.json \
#       reports/bird_vote.json reports/bird_verify.json \
#       --csv eval/runs/bird_per_question_20261211.csv
#   python -m eval.bird_mcnemar --intra-verify reports/bird_verify.json
#       # 同一次运行内：同批多数投票 vs 验证器（恰为同一候选集，配对最干净）
import csv
import json
import math
import pathlib
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_ROOT = pathlib.Path(__file__).resolve().parent.parent


def load_run(path) -> dict:
    d = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    name = str(d.get("mode") or pathlib.Path(path).stem)
    return {"name": name, "ex": d.get("ex"), "n": d.get("n"),
            "items": {r["question_id"]: r for r in d["results"]}}


def pair(base: dict, treat: dict) -> dict:
    """按 question_id 配对，返回 2x2 计数与逐题状态。

    a=两边都对  b=仅 base 对（改错/丢失）  c=仅 treat 对（改对/新增）  d=两边都错
    """
    ids = sorted(set(base) & set(treat))
    counts = {"a": 0, "b": 0, "c": 0, "d": 0}
    status = {}
    for qid in ids:
        bo, to = bool(base[qid]["ok"]), bool(treat[qid]["ok"])
        if bo and to:
            counts["a"] += 1
            status[qid] = "both_ok"
        elif bo:
            counts["b"] += 1
            status[qid] = "lost"
        elif to:
            counts["c"] += 1
            status[qid] = "gained"
        else:
            counts["d"] += 1
            status[qid] = "both_wrong"
    n = len(ids)
    return {"n": n, **counts,
            "delta": (counts["c"] - counts["b"]) / n if n else 0.0,
            "status": status,
            "dropped_base": len(set(base) - set(treat)),
            "dropped_treat": len(set(treat) - set(base))}


def mcnemar_exact(b: int, c: int) -> float:
    """双侧精确 McNemar：H0 下 b ~ Binomial(b+c, 0.5)，取更极端一侧概率的两倍。"""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(b, c) + 1)) / (2 ** n)
    return min(1.0, 2.0 * tail)


def mcnemar_chi2(b: int, c: int) -> tuple[float, float]:
    """连续性校正 χ²（1 自由度）；p = erfc(sqrt(χ²/2))。仅作精确检验的对照。"""
    if b + c == 0:
        return 0.0, 1.0
    x2 = (abs(b - c) - 1) ** 2 / (b + c)
    return x2, math.erfc(math.sqrt(max(0.0, x2) / 2.0))


def _fmt_p(p: float) -> str:
    return "<0.0001" if p < 1e-4 else f"{p:.4f}"


def report_pair(r: dict, base_name: str, treat_name: str) -> None:
    p_exact = mcnemar_exact(r["b"], r["c"])
    x2, p_chi = mcnemar_chi2(r["b"], r["c"])
    print(f"\n{base_name} → {treat_name}（配对 {r['n']} 题；"
          f"丢弃 base {r['dropped_base']} / treat {r['dropped_treat']}）")
    print(f"  2x2：双对 {r['a']} | 仅{base_name}对 {r['b']} | "
          f"仅{treat_name}对 {r['c']} | 双错 {r['d']}")
    print(f"  ΔEX {r['delta'] * 100:+.1f}pt（{r['c']} 题改对 / {r['b']} 题改错）")
    print(f"  McNemar 精确 p = {_fmt_p(p_exact)}；"
          f"χ²(连续性校正) = {x2:.2f}，p = {_fmt_p(p_chi)}")


def write_csv(path: pathlib.Path, runs: dict, base_name: str) -> None:
    """逐题工件：union 所有 question_id，每行记录各模式 ok/why 与相对 base 的状态。"""
    names = list(runs)
    items = {nm: runs[nm]["items"] for nm in names}
    qids = sorted(set().union(*[set(m) for m in items.values()]))

    cols = ["question_id", "db_id", "difficulty"]
    for nm in names:
        cols += [f"ok_{nm}", f"why_{nm}"]
        if any("oracle" in it for it in items[nm].values()):
            cols.append(f"oracle_{nm}")
        if any("majority_ok" in it for it in items[nm].values()):
            cols.append(f"majority_ok_{nm}")
    for nm in names[1:]:
        cols.append(f"status_{nm}_vs_{base_name}")

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for qid in qids:
            rows = {nm: items[nm].get(qid) for nm in names}
            any_row = next(r for r in rows.values() if r)
            out = [qid, any_row.get("db_id", ""), any_row.get("difficulty", "")]
            for nm in names:
                r = rows[nm]
                out += ["", ""] if not r else [int(bool(r["ok"])), r.get("why", "")]
                if f"oracle_{nm}" in cols:
                    out.append("" if not r or "oracle" not in r else int(bool(r["oracle"])))
                if f"majority_ok_{nm}" in cols:
                    out.append("" if not r or "majority_ok" not in r
                               else int(bool(r["majority_ok"])))
            b = rows[base_name]
            # 状态列按每个 treat 单独算：只看该题在该 treat 中是否配对成功
            for nm in names[1:]:
                t = rows[nm]
                if not b or not t:
                    out.append("")
                    continue
                bo, to = bool(b["ok"]), bool(t["ok"])
                out.append("both_ok" if bo and to else "lost" if bo
                           else "gained" if to else "both_wrong")
            w.writerow(out)
    print(f"\n逐题工件已写入 {path}（{len(qids)} 行 × {len(cols)} 列）")


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    csv_path = None
    intra = None
    paths = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--csv" and i + 1 < len(argv):
            csv_path = pathlib.Path(argv[i + 1])
            i += 2
        elif a == "--intra-verify" and i + 1 < len(argv):
            intra = argv[i + 1]
            i += 2
        elif a in ("-h", "--help"):
            print(__doc__ or "python -m eval.bird_mcnemar BASE.json TREAT.json ... "
                             "[--csv out.csv] [--intra-verify verify.json]")
            return 0
        else:
            paths.append(a)
            i += 1

    if len(paths) < 2 and not intra:
        print("用法：python -m eval.bird_mcnemar BASE.json TREAT.json ... "
              "[--csv out.csv] [--intra-verify reports/bird_verify.json]")
        return 2

    runs = {}
    if paths:
        base = load_run(paths[0])
        runs[base["name"]] = base
        for p in paths[1:]:
            t = load_run(p)
            runs[t["name"]] = t
        print(f"配对检验：base = {base['name']}（{len(base['items'])} 题）")
        for t in [load_run(p) for p in paths[1:]]:
            r = pair(base["items"], t["items"])
            report_pair(r, base["name"], t["name"])

    if intra:
        v = load_run(intra)
        base_items = {q: {**it, "ok": it.get("majority_ok")} for q, it in v["items"].items()
                      if it.get("majority_ok") is not None}
        if not base_items:
            print(f"\n{v['name']} 没有 majority_ok 字段，跳过 intra 检验")
            return 1
        runs["majority"] = {"name": "majority", "n": len(base_items), "items": base_items}
        r = pair(base_items, v["items"])
        report_pair(r, "majority", v["name"])

    if csv_path:
        # 逐题 CSV 只收真实运行；intra 的 majority 已由 verify 行的 majority_ok 列覆盖
        csv_runs = {nm: r for nm, r in runs.items() if nm != "majority"}
        base_name = next(iter(csv_runs))
        write_csv(csv_path, csv_runs, base_name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
