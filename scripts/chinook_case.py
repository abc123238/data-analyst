# Chinook 真实数据案例：公开音乐商店库（11 表 / 412 张发票）上的端到端分析。
# 走外部库分流：semantics auto:sqlite_values → planner.plan_external → free-query 单轮探查，
# 每题再用一份独立参考 SQL 复核（结果等价判定复用 eval.bird_bench.same_result）。
#
# 数据下载（~1MB，不入库）：
#   mkdir -p data/chinook && curl -L -o data/chinook/Chinook_Sqlite.sqlite \
#     https://cdn.jsdelivr.net/gh/lerocha/chinook-database@master/ChinookDatabase/DataSources/Chinook_Sqlite.sqlite
#
# 用法：
#   ./.venv/Scripts/python.exe scripts/chinook_case.py \
#     --out eval/runs/chinook_case_20261211.md
import argparse
import datetime
import pathlib
import sqlite3
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config
from llm.client import LLM
from runtime import loop
from agents import explorer
from telemetry import otel
from eval.bird_bench import same_result

DB = ROOT / "data" / "chinook" / "Chinook_Sqlite.sqlite"

CASES = [
    {
        "name": "国家营收 Top10",
        "question": ("按账单国家统计总营收和付费客户数（客户去重），列出营收最高的 10 个国家，"
                     "输出 country、revenue、customers 三列，按营收降序。"),
        "ref_sql": ("SELECT BillingCountry AS country, ROUND(SUM(Total), 2) AS revenue, "
                    "COUNT(DISTINCT CustomerId) AS customers "
                    "FROM Invoice GROUP BY BillingCountry "
                    "ORDER BY revenue DESC LIMIT 10"),
        "note": "考察单表聚合 + Top-N 截断 + 去重计数",
    },
    {
        "name": "2024 年月度营收",
        "question": ("统计 2024 年每个月的营收合计（按 Invoice 的发票日期），"
                     "输出 month（YYYY-MM）与 revenue 两列，按月份升序。"),
        "ref_sql": ("SELECT substr(InvoiceDate, 1, 7) AS month, ROUND(SUM(Total), 2) AS revenue "
                    "FROM Invoice WHERE substr(InvoiceDate, 1, 7) LIKE '2024-%' "
                    "GROUP BY month ORDER BY month"),
        "note": "考察日期字段的真实格式识别（InvoiceDate 为 'YYYY-MM-DD 00:00:00'）+ 月份聚合",
    },
    {
        "name": "品类（Genre）销售额 Top10",
        "question": ("按音乐类型统计销售额（InvoiceLine 的单价×数量），列出销售额最高的 10 个类型，"
                     "输出 genre、revenue 两列，按销售额降序。"),
        "ref_sql": ("SELECT g.Name AS genre, ROUND(SUM(il.UnitPrice * il.Quantity), 2) AS revenue "
                    "FROM InvoiceLine il JOIN Track t ON t.TrackId = il.TrackId "
                    "JOIN Genre g ON g.GenreId = t.GenreId "
                    "GROUP BY g.Name ORDER BY revenue DESC LIMIT 10"),
        "note": "考察三表 JOIN 与「行项目金额」口径（InvoiceLine 而非 Invoice.Total 分摊）",
    },
]


def _ref_rows(sql: str) -> list:
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    try:
        return [tuple(r) for r in con.execute(sql).fetchall()]
    finally:
        con.close()


def _pred_rows(finding: dict) -> list:
    cols = finding.get("columns") or []
    return [tuple(r.get(c) for c in cols) for r in finding.get("rows") or []]


def _md_table(cols: list, rows: list, cap: int = 12) -> str:
    if not cols or not rows:
        return "_（无数据）_\n"
    out = ["| " + " | ".join(str(c) for c in cols) + " |",
           "|" + "|".join(["---"] * len(cols)) + "|"]
    for r in rows[:cap]:
        out.append("| " + " | ".join(str(r.get(c, "")) for c in cols) + " |")
    if len(rows) > cap:
        out.append(f"\n_（共 {len(rows)} 行，仅展示前 {cap} 行）_")
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "reports" / "chinook_case.md"))
    args = ap.parse_args()

    if not DB.exists():
        print(f"缺少数据文件：{DB}\n下载命令见脚本头部注释。")
        return 2

    llm = LLM()
    if not llm.online:
        print("需要 LLM_API_KEY（在线模型）才能走 free-query 外部库路径。")
        return 2

    tel = otel.setup()
    config.DATA = DB          # 全链路（semantics/db/loop）统一指向 Chinook

    # 捕获流水线内的 findings（loop.run 只回报告路径，不回流明细）
    captured: list = []
    orig = explorer.investigate

    def spy(*a, **k):
        f = orig(*a, **k)
        captured.append(f)
        return f

    explorer.investigate = spy

    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    inv_n, d_lo, d_hi = con.execute(
        "SELECT COUNT(*), MIN(InvoiceDate), MAX(InvoiceDate) FROM Invoice").fetchone()
    n_tables = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    con.close()

    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    md = [f"# Chinook 真实数据案例（{stamp}）", "",
          f"- 数据：`data/chinook/Chinook_Sqlite.sqlite`（{n_tables} 张表，"
          f"{inv_n} 张发票，{d_lo[:10]} ~ {d_hi[:10]}；公开示例库，不入库）",
          f"- 路径：外部库分流 → 语义块 `auto:sqlite_values` → `plan_external` → free-query 单轮探查",
          f"- 模型：`{llm.model}`，温度 `{llm.temperature}`；复核：独立参考 SQL + "
          f"`same_result`（行数一致、顺序无关、数值容差 1e-4）", ""]

    ok_n = 0
    t_all = time.perf_counter()
    for i, case in enumerate(CASES, 1):
        print(f"\n{'=' * 60}\n[案例 {i}/{len(CASES)}] {case['name']}\n{'=' * 60}")
        captured.clear()
        t0 = time.perf_counter()
        res = loop.run(case["question"], llm=llm, auto_approve=True)
        dt = time.perf_counter() - t0
        finding = captured[0] if captured else {}
        gold = _ref_rows(case["ref_sql"])
        pred = _pred_rows(finding)
        passed = bool(pred) and same_result(gold, pred)
        ok_n += passed
        print(f"  复核：{'PASS' if passed else 'FAIL'}（参考 {len(gold)} 行 / 生成 {len(pred)} 行，{dt:.1f}s）")

        md += [f"## 案例 {i}：{case['name']}", "",
               f"**问题**：{case['question']}", "",
               f"**设计**：{case['note']}", "",
               f"**复核**：{'✅ PASS' if passed else '❌ FAIL'}"
               f"（参考 SQL {len(gold)} 行 / 流水线 {len(pred)} 行；耗时 {dt:.1f}s）", "",
               "**流水线生成的 SQL**：", "", "```sql",
               (finding.get("sql") or "(无)").strip(), "```", "",
               f"**结论**：{finding.get('summary', '')}", "",
               f"**过程**：{finding.get('steps', 0)} 步，stopped={finding.get('stopped')}，"
               f"degraded={finding.get('degraded')}，repair_mode={finding.get('repair_mode')}", "",
               _md_table(finding.get("columns") or [], finding.get("rows") or []), "",
               f"_报告文件：`{pathlib.Path(res['report_path']).relative_to(ROOT).as_posix()}`_", ""]

    usage = otel.usage_summary()
    total_dt = time.perf_counter() - t_all
    md += ["## 汇总", "",
           f"- 复核通过：**{ok_n}/{len(CASES)}**",
           f"- LLM 调用 {usage['llm_calls']} 次；token {usage['prompt_tokens']}+{usage['completion_tokens']}；"
           f"成本 ${usage['cost_usd']:.4f}；延迟 p50 {usage['latency_ms'].get('p50', '-')}ms / "
           f"p95 {usage['latency_ms'].get('p95', '-')}ms",
           f"- 端到端耗时 {total_dt:.1f}s；追踪导出器 {tel['exporter']}", ""]

    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(md), encoding="utf-8")
    print(f"\n汇总：{ok_n}/{len(CASES)} 通过；工件已写入 {out}")
    print(f"LLM 用量：{usage}")
    return 0 if ok_n == len(CASES) else 1


if __name__ == "__main__":
    sys.exit(main())
