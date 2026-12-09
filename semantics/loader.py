# 语义层加载器：把指标口径从代码里抽出来，成为唯一真值源。
#
# 三个用途，共用同一份定义，避免「生成用一套口径、校验用另一套」：
#   1. prompt_block()  —— 注入规划/探查提示词，收窄模型自由度（准确率主要来自这里）
#   2. metric_sql()    —— 按定义拼标准 SQL，供兜底模板与基准计算
#   3. truth_context() —— 给结果断言提供总量与时间跨度
import json
import pathlib

from storage.factory import get_dataset_store

ROOT = pathlib.Path(__file__).parent
_METRICS = ROOT / "metrics.json"
_cache: dict | None = None


def load() -> dict:
    """读取并缓存指标定义（纯静态文件，进程内只解析一次）。"""
    global _cache
    if _cache is None:
        _cache = json.loads(_METRICS.read_text(encoding="utf-8"))
    return _cache


def prompt_block(span: tuple | None = None) -> str:
    """渲染成紧凑提示词片段：口径、维度、join 风险、枚举值、时间规则。

    控制在 20 行内——注入每个子 agent，太长会挤占上下文预算。
    """
    m = load()
    out = ["【指标口径（唯一真值，不得自行改写）】"]

    for name, spec in m["metrics"].items():
        label = spec.get("label", name)
        if spec.get("derived_from"):
            out.append(f"- {label}({name}) = {' / '.join(spec['derived_from'])}")
            continue
        line = f"- {label}({name}) = {spec['definition']}"
        filters = " AND ".join(spec.get("filters") or [])
        if filters:
            line += f"，过滤 {filters}"
        out.append(line + f"，单位 {spec.get('unit', '')}")

    out.append("\n【维度】")
    for name, spec in m["dimensions"].items():
        expr = spec.get("expression") or spec.get("column") or ""
        path = spec.get("join_path")
        out.append(f"- {spec.get('label', name)}：{expr}" + (f"（{path}）" if path else ""))

    risky = [j for j in m.get("joins", []) if not j.get("safe_to_aggregate", True)]
    if risky:
        out.append("\n【join 规则】")
        for j in risky:
            out.append(f"- {j['path']} 是 {j['cardinality']}：{j['warning']}")

    if m.get("sample_values"):
        out.append("\n【枚举值（照抄，不要猜）】")
        for col, vals in m["sample_values"].items():
            out.append(f"- {col}：{' / '.join(map(str, vals))}")

    tw = m.get("time_window") or {}
    if tw.get("rules"):
        out.append("\n【时间范围】")
        if span and span[0]:
            out.append(f"- 当前数据覆盖 {span[1]} 至 {span[2]}，共 {span[0]} 个月")
        for r in tw["rules"]:
            out.append(f"- {r}")

    return "\n".join(out)


def metric_sql(name: str, dimension: str | None = None) -> str:
    """按指标定义拼标准 SQL；dimension 为维度名时追加分组。

    维度可声明 revenue_expression 覆盖默认表达式——品类这种一对多维度必须用
    明细金额，否则 SUM(orders.amount) 会按明细行数翻倍。
    """
    m = load()
    spec = m["metrics"][name]
    if spec.get("derived_from"):
        raise ValueError(f"{name} 是派生指标，请用基础指标计算")

    expr, join_path, order_by = spec["definition"], None, ""
    if dimension:
        dim = m["dimensions"][dimension]
        join_path = dim.get("join_path")
        expr = dim.get("revenue_expression") or expr
        order_by = f" ORDER BY {dimension}" if dim.get("sort") == "asc" else ""

    select = f"{expr} AS {name}" if not dimension else \
        f"{_dim_expr(m, dimension)} AS {dimension}, {expr} AS {name}"

    sql = f"SELECT {select} FROM orders"
    if join_path:
        sql += " " + _join_tail(join_path)
    filters = spec.get("filters") or []
    if filters:
        sql += " WHERE " + " AND ".join(filters)
    if dimension:
        sql += f" GROUP BY {dimension}{order_by}"
    return sql


def _dim_expr(m: dict, dimension: str) -> str:
    dim = m["dimensions"][dimension]
    return dim.get("expression") or dim.get("column")


def _join_tail(pathing: str) -> str:
    """把 'orders -> order_items -> products' 转成 join 片段。"""
    tables = [t.strip() for t in pathing.split("->")][1:]
    joins = {j["path"]: j for j in load().get("joins", [])}
    parts, prev = [], "orders"
    for t in tables:
        j = joins.get(f"{prev} -> {t}")
        if not j:
            raise ValueError(f"缺少 join 定义：{prev} -> {t}")
        parts.append(f"JOIN {t} ON {j['on']}")
        prev = t
    return " ".join(parts)


def truth_context(tenant_id: str = "demo") -> dict:
    """从库中算一次基准快照，供结果断言使用。

    库为空或后端不可用时返回零值——断言侧会跳过守恒校验，不至于误报。
    """
    m = load()
    empty = {"total_revenue": 0.0, "total_count": 0, "span": (0, "", "")}
    try:
        store = get_dataset_store()
        rev = _scalar(store, m, "revenue", tenant_id)
        cnt = _scalar(store, m, "order_count", tenant_id)
        span = _span(store, m, tenant_id)
        return {"total_revenue": rev, "total_count": int(cnt), "span": span}
    except Exception:
        return empty


def _scalar(store, m: dict, name: str, tenant_id: str) -> float:
    sql = metric_sql(name)
    row = (store.query(sql, limit=1, tenant_id=tenant_id).get("rows") or [{}])[0]
    return float(row.get(name) or row.get("v") or 0)


def _span(store, m: dict, tenant_id: str) -> tuple:
    col = (m.get("time_window") or {}).get("column", "orders.order_date")
    month = f"substr({col}, 1, 7)"
    sql = (f"SELECT COUNT(DISTINCT {month}) AS n, MIN({month}) AS lo, MAX({month}) AS hi "
           f"FROM orders WHERE orders.status = 'completed'")
    row = (store.query(sql, limit=1, tenant_id=tenant_id).get("rows") or [{}])[0]
    return int(row.get("n") or 0), str(row.get("lo") or ""), str(row.get("hi") or "")
