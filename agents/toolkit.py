# 工具注册表：agent 循环可调用的工具，统一返回 {ok, ...} 观察结果。
# 每次调用打一个 tool span 并累加 tool_calls_total{tool,ok} 指标。
from agents import sqlcheck
from telemetry.otel import incr, span
from tools import pyexec


def _store():
    from storage.factory import get_dataset_store
    return get_dataset_store()


def list_schema(tenant_id: str = "demo", **_) -> dict:
    with span("tool.list_schema"):
        incr("tool_calls_total", 1, tool="list_schema", ok=True)
        return {"ok": True, "schema": _store().schema_summary(tenant_id=tenant_id)}


def run_sql(sql: str, limit: int = 500, tenant_id: str = "demo") -> dict:
    with span("tool.run_sql"):
        # 静态校验：语法/表/列/笛卡尔积在编译期就能判定，提前返回比执行后报错更省一次往返
        try:
            blocked = [i for i in sqlcheck.precheck(sql) if i.get("block")]
        except Exception:
            blocked = []                   # 校验自身异常不得阻断正常执行
        if blocked:
            incr("tool_calls_total", 1, tool="run_sql", ok=False)
            incr("sql_precheck_blocked_total", 1, code=blocked[0]["code"])
            return {"ok": False, "precheck": True,
                    "error": f"{blocked[0]['detail']}；{blocked[0]['hint']}"}
        try:
            r = _store().query(sql, limit=limit, tenant_id=tenant_id)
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
