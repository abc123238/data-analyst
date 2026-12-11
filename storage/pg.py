# Postgres 适配器（惰性 psycopg）：任务库 + 分析库（schema-per-tenant）。
# 本机无 PG 时不会 import；CI 用 postgres service 验证。
from __future__ import annotations

import builtins
import contextlib
import json
import re

from storage.interfaces import StorageUnavailable

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_BUILTINS = ("customers", "products", "orders", "order_items")
# 只剥离字符串与注释，保留带引号的标识符（用于识别 schema 限定名）
_LITERAL_COMMENT = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/", re.S)
_QUALIFIED = re.compile(r'("[^"]+"|[A-Za-z_][A-Za-z0-9_$]*)\s*\.\s*("[^"]+"|[A-Za-z_][A-Za-z0-9_$]*)')
_INTERNAL_NAME = re.compile(r"\b(dataset_versions|data__\w+|sqlite_master)\b", re.I)


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _schema(tenant_id: str) -> str:
    from storage.factory import safe_tenant
    return "t_" + safe_tenant(tenant_id)


def _unquote(ident: str) -> str:
    return ident[1:-1].replace('""', '"') if ident.startswith('"') else ident


def assert_tenant_sql(sql: str, tenant_id: str) -> None:
    """PG 侧表级隔离：限定名只允许本租户 schema 或 public 内置表，禁系统/物理表。"""
    from tools.db import classify
    if classify(sql) != "safe":
        raise PermissionError(f"仅允许只读查询：{sql[:60]}")
    s = _LITERAL_COMMENT.sub(" ", sql)
    if _INTERNAL_NAME.search(s):
        raise PermissionError("禁止访问系统表或物理版本表")
    own = _schema(tenant_id)
    for m in _QUALIFIED.finditer(s):
        schema, table = _unquote(m.group(1)), _unquote(m.group(2))
        if schema == own:
            continue
        if schema == "public" and table in _BUILTINS:
            continue
        raise PermissionError(f"禁止跨 schema 访问：{schema}.{table}")


def _require_psycopg():
    try:
        import psycopg
        from psycopg.rows import dict_row
        return psycopg, dict_row
    except ImportError as e:
        raise StorageUnavailable("未安装 psycopg，请 pip install 'psycopg[binary]'") from e


class PGJobRepository:
    def __init__(self, dsn: str):
        if not dsn:
            raise StorageUnavailable("缺少 DATABASE_URL")
        self._psycopg, self._dict_row = _require_psycopg()
        self.dsn = dsn

    @contextlib.contextmanager
    def _conn(self):
        conn = self._psycopg.connect(self.dsn, row_factory=self._dict_row)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def ensure_schema(self):
        with self._conn() as c:
            c.execute("""
              CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT 'demo',
                owner_id TEXT,
                question TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                mode TEXT,
                report_path TEXT,
                metrics JSONB,
                result JSONB,
                error TEXT,
                auto_approve BOOLEAN DEFAULT TRUE,
                worker_id TEXT,
                heartbeat_at TEXT
              );
              CREATE TABLE IF NOT EXISTS job_events (
                job_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                ts TEXT NOT NULL,
                type TEXT NOT NULL,
                data JSONB,
                PRIMARY KEY (job_id, seq)
              );
              CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
              CREATE INDEX IF NOT EXISTS idx_jobs_tenant ON jobs(tenant_id, created_at);
            """)

    def create(self, question: str, auto_approve: bool = True,
               tenant_id: str = "demo", owner_id: str | None = None) -> str:
        import uuid

        from api.jobs import _now
        job_id = uuid.uuid4().hex
        with self._conn() as c:
            c.execute("INSERT INTO jobs(id,tenant_id,owner_id,question,status,created_at,auto_approve) "
                      "VALUES(%s,%s,%s,%s,'queued',%s,%s)",
                      (job_id, tenant_id, owner_id, question, _now(), bool(auto_approve)))
        return job_id

    def claim_next(self, worker_id: str) -> dict | None:
        from api.jobs import _now
        with self._conn() as c:
            r = c.execute("SELECT id,tenant_id,owner_id,question,auto_approve FROM jobs "
                          "WHERE status='queued' ORDER BY created_at ASC "
                          "FOR UPDATE SKIP LOCKED LIMIT 1").fetchone()
            if not r:
                return None
            now = _now()
            c.execute("UPDATE jobs SET status='running', worker_id=%s, started_at=%s, heartbeat_at=%s "
                      "WHERE id=%s", (worker_id, now, now, r["id"]))
            return {"id": r["id"], "question": r["question"],
                    "auto_approve": bool(r["auto_approve"]),
                    "tenant_id": r["tenant_id"], "owner_id": r["owner_id"]}

    def set_running(self, job_id: str):
        from api.jobs import _now
        with self._conn() as c:
            c.execute("UPDATE jobs SET status='running', started_at=%s, heartbeat_at=%s WHERE id=%s",
                      (_now(), _now(), job_id))

    def heartbeat(self, job_id: str):
        from api.jobs import _now
        with self._conn() as c:
            c.execute("UPDATE jobs SET heartbeat_at=%s WHERE id=%s", (_now(), job_id))

    def max_seq(self, job_id: str) -> int:
        with self._conn() as c:
            r = c.execute("SELECT COALESCE(MAX(seq),0) AS m FROM job_events WHERE job_id=%s",
                          (job_id,)).fetchone()
        return int(r["m"])

    def append_event(self, job_id: str, seq: int, evt: dict):
        from api.jobs import _now
        with self._conn() as c:
            c.execute("INSERT INTO job_events(job_id,seq,ts,type,data) VALUES(%s,%s,%s,%s,%s::jsonb)",
                      (job_id, seq, _now(), evt.get("type", "event"),
                       json.dumps(evt, ensure_ascii=False)))

    def finish(self, job_id: str, status: str, result: dict | None = None,
               error: str | None = None):
        from api.jobs import _now
        slim = None
        if result:
            slim = {k: result.get(k) for k in
                    ("question", "mode", "metrics", "charts", "report_path",
                     "spans", "llm_tokens", "llm_cost_usd")}
        with self._conn() as c:
            c.execute("UPDATE jobs SET status=%s, finished_at=%s, report_path=%s, metrics=%s::jsonb, "
                      "result=%s::jsonb, error=%s WHERE id=%s",
                      (status, _now(), (result or {}).get("report_path"),
                       json.dumps((result or {}).get("metrics", {}), ensure_ascii=False),
                       json.dumps(slim, ensure_ascii=False) if slim else None,
                       error, job_id))

    def requeue_stale(self, older_than_sec: int = 120) -> int:
        import datetime as dt
        cutoff = (dt.datetime.now() - dt.timedelta(seconds=older_than_sec)).isoformat(timespec="seconds")
        with self._conn() as c:
            cur = c.execute("UPDATE jobs SET status='queued', worker_id=NULL, started_at=NULL, "
                            "heartbeat_at=NULL WHERE status='running' "
                            "AND (heartbeat_at IS NULL OR heartbeat_at < %s)", (cutoff,))
            return cur.rowcount

    def _row(self, r: dict) -> dict:
        return {
            "id": r["id"], "tenant_id": r.get("tenant_id"), "owner_id": r.get("owner_id"),
            "question": r["question"], "status": r["status"], "created_at": r["created_at"],
            "started_at": r.get("started_at"), "finished_at": r.get("finished_at"),
            "report_path": r.get("report_path"),
            "metrics": r.get("metrics") if isinstance(r.get("metrics"), dict) else None,
            "result": r.get("result") if isinstance(r.get("result"), dict) else None,
            "error": r.get("error"), "worker_id": r.get("worker_id"),
        }

    def exists(self, job_id: str, tenant_id: str = "demo") -> bool:
        with self._conn() as c:
            r = c.execute("SELECT 1 FROM jobs WHERE id=%s AND tenant_id=%s",
                          (job_id, tenant_id)).fetchone()
        return r is not None

    def get(self, job_id: str, tenant_id: str = "demo") -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM jobs WHERE id=%s AND tenant_id=%s",
                          (job_id, tenant_id)).fetchone()
            if not r:
                return None
            job = self._row(r)
            job["event_count"] = c.execute(
                "SELECT COUNT(*) AS n FROM job_events WHERE job_id=%s", (job_id,)).fetchone()["n"]
        return job

    def list(self, limit: int = 20, tenant_id: str = "demo") -> list:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM jobs WHERE tenant_id=%s ORDER BY created_at DESC LIMIT %s",
                             (tenant_id, limit)).fetchall()
        return [self._row(r) for r in rows]

    def events_since(self, job_id: str, cursor: int, tenant_id: str = "demo") -> builtins.list:
        with self._conn() as c:
            rows = c.execute(
                "SELECT e.seq,e.ts,e.type,e.data FROM job_events e JOIN jobs j ON j.id=e.job_id "
                "WHERE e.job_id=%s AND j.tenant_id=%s AND e.seq>%s ORDER BY e.seq ASC",
                (job_id, tenant_id, cursor)).fetchall()
        return [{"seq": r["seq"], "ts": r["ts"], "type": r["type"],
                 "data": r["data"] if isinstance(r["data"], dict) else {}} for r in rows]


class PGDatasetStore:
    def __init__(self, dsn: str):
        if not dsn:
            raise StorageUnavailable("缺少 DATABASE_URL")
        self._psycopg, self._dict_row = _require_psycopg()
        self.dsn = dsn

    @contextlib.contextmanager
    def _conn(self, tenant_id: str = "demo"):
        conn = self._psycopg.connect(self.dsn, row_factory=self._dict_row)
        try:
            conn.execute(f"SET search_path TO {_q(_schema(tenant_id))}, public")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def ensure_schema(self):
        with self._conn("demo") as c:
            c.execute("""
              CREATE TABLE IF NOT EXISTS public.dataset_versions (
                tenant_id TEXT NOT NULL,
                logical_name TEXT NOT NULL,
                version INTEGER NOT NULL,
                physical_name TEXT NOT NULL,
                columns_json JSONB,
                rows INTEGER,
                created_at TEXT,
                is_current INTEGER DEFAULT 1,
                PRIMARY KEY (tenant_id, logical_name, version)
              );
            """)

    def _ensure_tenant_schema(self, c, tenant_id: str):
        c.execute(f"CREATE SCHEMA IF NOT EXISTS {_q(_schema(tenant_id))}")

    def ingest(self, tenant_id: str, table: str, filename: str, raw: bytes) -> dict:
        self.ensure_schema()
        table = (table or "").strip()
        if not _IDENT.match(table):
            raise ValueError("表名需为字母/数字/下划线，字母或下划线开头，长度≤63")
        if table in _BUILTINS:
            raise ValueError(f"'{table}' 是内置表，禁止覆盖，请换个表名")
        from api import datasets as ds
        header, rows = ds.parse_file(filename, raw)
        if not rows:
            raise ValueError("没有数据行")
        if len(rows) > ds.MAX_ROWS:
            raise ValueError(f"数据行超过 {ds.MAX_ROWS} 上限")
        seen: set = set()
        cols = [ds._clean_col(h, i + 1, seen) for i, h in enumerate(header)]
        types = []
        for ci in range(len(cols)):
            vals = [(r[ci].strip() if ci < len(r) and r[ci] is not None else "") for r in rows]
            types.append(ds._infer(vals))
        pg_type = {"INTEGER": "integer", "REAL": "double precision", "TEXT": "text"}
        data = []
        for r in rows:
            vals = []
            for ci, t in enumerate(types):
                raw_v = r[ci].strip() if ci < len(r) and r[ci] is not None else ""
                vals.append(ds._coerce(raw_v, t))
            data.append(vals)

        schema = _schema(tenant_id)
        with self._conn(tenant_id) as c:
            self._ensure_tenant_schema(c, tenant_id)
            r = c.execute("SELECT COALESCE(MAX(version),0)+1 AS v FROM public.dataset_versions "
                          "WHERE tenant_id=%s AND logical_name=%s",
                          (tenant_id, table)).fetchone()
            version = int(r["v"])
            physical = f"data__{table}__v{version}"
            coldef = ", ".join(f"{_q(col)} {pg_type[t]}" for col, t in zip(cols, types))
            c.execute(f"CREATE TABLE {_q(schema)}.{_q(physical)} ({coldef})")
            ph = ",".join(["%s"] * len(cols))
            if data:
                c.executemany(f"INSERT INTO {_q(schema)}.{_q(physical)} VALUES ({ph})", data)
            c.execute("UPDATE public.dataset_versions SET is_current=0 "
                      "WHERE tenant_id=%s AND logical_name=%s", (tenant_id, table))
            c.execute("INSERT INTO public.dataset_versions(tenant_id,logical_name,version,physical_name,"
                      "columns_json,rows,created_at,is_current) VALUES(%s,%s,%s,%s,%s::jsonb,%s,now(),1)",
                      (tenant_id, table, version, physical,
                       json.dumps([{"name": col, "type": t} for col, t in zip(cols, types)],
                                  ensure_ascii=False), len(data)))
            c.execute(f"DROP VIEW IF EXISTS {_q(schema)}.{_q(table)}")
            c.execute(f"DROP TABLE IF EXISTS {_q(schema)}.{_q(table)} CASCADE")
            c.execute(f"CREATE VIEW {_q(schema)}.{_q(table)} AS "
                      f"SELECT * FROM {_q(schema)}.{_q(physical)}")
            n = c.execute(f"SELECT COUNT(*) AS n FROM {_q(schema)}.{_q(physical)}").fetchone()["n"]
        return {"table": table, "version": version, "rows": n,
                "columns": [{"name": col, "type": t} for col, t in zip(cols, types)]}

    def list(self, tenant_id: str = "demo") -> list:
        self.ensure_schema()
        with self._conn(tenant_id) as c:
            rows = c.execute("SELECT logical_name, version, rows, columns_json, created_at "
                             "FROM public.dataset_versions WHERE tenant_id=%s AND is_current=1 "
                             "ORDER BY logical_name", (tenant_id,)).fetchall()
        return [{"table": r["logical_name"], "version": r["version"], "rows": r["rows"],
                 "protected": r["logical_name"] in _BUILTINS,
                 "columns": r["columns_json"] if isinstance(r["columns_json"], list) else []}
                for r in rows]

    def query(self, sql: str, limit: int = 500, tenant_id: str = "demo") -> dict:
        assert_tenant_sql(sql, tenant_id)
        with self._conn(tenant_id) as c:
            cur = c.execute(sql)
            cols = [d[0] for d in (cur.description or [])]
            rows = [dict(r) for r in cur.fetchmany(limit)]
        return {"columns": cols, "rows": rows, "row_count": len(rows)}

    def schema_summary(self, tenant_id: str = "demo") -> str:
        schema = _schema(tenant_id)
        out = []
        with self._conn(tenant_id) as c:
            for sc in (schema, "public"):
                try:
                    tables = c.execute(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema=%s AND table_type IN ('BASE TABLE','VIEW') "
                        "ORDER BY table_name", (sc,)).fetchall()
                except Exception:
                    tables = []
                for t in tables:
                    name = t["table_name"]
                    if name.startswith("data__") or name == "dataset_versions":
                        continue
                    if sc == "public" and name not in _BUILTINS:
                        continue
                    cols = c.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position",
                        (sc, name)).fetchall()
                    out.append(f"{name}({', '.join(x['column_name'] for x in cols)})")
        return "\n".join(out)
