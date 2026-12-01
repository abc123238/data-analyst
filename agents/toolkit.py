# 工具注册表：agent 循环可调用的工具，统一返回 {ok, ...} 观察结果。
# 每次调用打一个 tool span 并累加 tool_calls_total{tool,ok} 指标。
from tools import db, pyexec
from telemetry.otel import span, incr


def list_schema(**_) -> dict:
    with span("tool.list_schema"):
        incr("tool_calls_total", 1, tool="list_schema", ok=True)
        return {"ok": True, "schema": db.schema_summary()}


def run_sql(sql: str, limit: int = 500) -> dict:
    with span("tool.run_sql"):
        try:
            r = db.query(sql, limit=limit)
            incr("tool_calls_total", 1, tool="run_sql", ok=True)
            return {"ok": True, "columns": r["columns"], "rows": r["rows"],
                    "row_count": r["row_count"]}
        except PermissionError as e:
            incr("tool_calls_total", 1, tool="run_sql", ok=False)
            return {"ok": False, "error": str(e), "dangerous": True}
        except Exception as e:
            incr("tool_calls_total", 1, tool="run_sql", ok=False)
            return {"ok": False, "error": f"SQL 执行错误：{e}"}


def run_python(code: str) -> dict:
    with span("tool.run_python"):
        r = pyexec.run(code)
        incr("tool_calls_total", 1, tool="run_python", ok=r.get("ok", False))
        return {
            "ok": r.get("ok", False),
            "stdout": (r.get("stdout") or "")[:2000],
            "stderr": (r.get("stderr") or "")[:1000],
            "files": list((r.get("files") or {}).keys()),
        }
