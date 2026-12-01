# 数据库工具：只读查询 + SQL 风险分级（危险语句一律拒绝，配合 HITL 前置确认）
import sqlite3, pathlib

DB = pathlib.Path(__file__).resolve().parent.parent / "data" / "analytics.db"

_READONLY = ("select", "with")
_DANGEROUS = ("insert", "update", "delete", "drop", "alter", "attach",
              "pragma", "create", "replace", "vacuum", "truncate")


def classify(sql: str) -> str:
    """把 SQL 分成 safe / dangerous，供 HITL 与沙箱裁决。"""
    s = sql.strip().lower()
    if not s.startswith(_READONLY) or any(w in s for w in _DANGEROUS):
        return "dangerous"
    return "safe"


def query(sql: str, params=(), limit: int = 500) -> dict:
    """只读执行查询：强制只读连接 + 行数上限，防止误写与全表拖库。"""
    if classify(sql) != "safe":
        raise PermissionError(f"仅允许只读查询：{sql[:60]}")
    uri = f"file:{DB.as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    try:
        cur = con.execute(sql, params)
        cols = [d[0] for d in (cur.description or [])]
        rows = [dict(r) for r in cur.fetchmany(limit)]
    finally:
        con.close()
    return {"columns": cols, "rows": rows, "row_count": len(rows)}


def schema_summary() -> str:
    """返回精简的表结构，供规划/子 agent 使用。"""
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    try:
        out = []
        for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            cols = [r[1] for r in con.execute(f"PRAGMA table_info({t})")]
            out.append(f"{t}({', '.join(cols)})")
    finally:
        con.close()
    return "\n".join(out)
