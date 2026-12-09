# 语义层自测：定义生成的 SQL 必须可执行且守恒，提示词必须带上关键约束。
# 运行：python -m semantics.selftest
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import config
from semantics import loader
from storage.factory import get_dataset_store


def check(name: str, cond: bool, detail: str = "") -> bool:
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"：{detail}" if detail else ""))
    return cond


def main() -> int:
    config.ensure_db()
    store = get_dataset_store()
    ctx = loader.truth_context("demo")
    total, cnt = ctx["total_revenue"], ctx["total_count"]
    ok = [check("基准快照非零", total > 0 and cnt > 0,
                f"营收 {total:,.2f}，完成单 {cnt}，跨度 {ctx['span']}")]

    # 任一维度拆分后合计必须回到总量——这是结果断言的前提
    for dim in (None, "month", "category", "region"):
        sql = loader.metric_sql("revenue", dim)
        rows = store.query(sql, tenant_id="demo")["rows"]
        sub = sum(float(r["revenue"]) for r in rows)
        ok.append(check(f"守恒：{dim or 'total'}", abs(sub - total) < 1,
                        f"{len(rows)} 行，合计 {sub:,.2f}"))

    # 品类是一对多维度，必须用明细金额，否则按行数翻倍
    cat_sql = loader.metric_sql("revenue", "category")
    ok.append(check("品类用明细金额", "order_items.quantity" in cat_sql, cat_sql[:70]))

    block = loader.prompt_block(ctx["span"])
    for kw in ("orders.status = 'completed'", "不得自行加日期下界", "华东", "one_to_many"):
        ok.append(check(f"提示词含 {kw}", kw in block))

    try:
        loader.metric_sql("aov")
        derived_ok = False
    except ValueError:
        derived_ok = True
    ok.append(check("派生指标拒绝直接拼 SQL", derived_ok))

    all_ok = all(ok)
    print(f"语义层自测：{'PASS' if all_ok else 'FAIL'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
