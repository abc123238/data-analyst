# 异步任务系统：提交返回 job_id；支持两种执行模式。
#   - inline（默认）：API 进程内线程池执行，零额外进程，适合演示/单机。
#   - queue：SQLite 当任务队列，API 只入队，独立 worker 进程原子领取执行 —— 可横向扩展 + 崩溃恢复。
# 进度事件落 job_events，供轮询/SSE 回放；heartbeat + requeue_stale 防止 worker 崩溃后任务永久卡死。
import builtins
import datetime
import json
import os
import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import config

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="analyze")

TERMINAL = ("succeeded", "failed")


def TASK_MODE() -> str:
    return os.environ.get("TASK_MODE", "inline").lower()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id          TEXT PRIMARY KEY,
  tenant_id   TEXT DEFAULT 'demo',
  owner_id    TEXT,
  question    TEXT NOT NULL,
  status      TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  started_at  TEXT,
  finished_at TEXT,
  mode        TEXT,
  report_path TEXT,
  metrics     TEXT,
  result      TEXT,
  error       TEXT
);
CREATE TABLE IF NOT EXISTS job_events (
  job_id TEXT NOT NULL,
  seq    INTEGER NOT NULL,
  ts     TEXT NOT NULL,
  type   TEXT NOT NULL,
  data   TEXT,
  PRIMARY KEY (job_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_tenant ON jobs(tenant_id, status);
"""

# 队列模式新增列（老库自动补齐）
_ADDED_COLS = {
    "worker_id": "TEXT",
    "heartbeat_at": "TEXT",
    "auto_approve": "INTEGER DEFAULT 1",
    "tenant_id": "TEXT DEFAULT 'demo'",
    "owner_id": "TEXT",
    "attempts": "INTEGER DEFAULT 0",
}


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


class JobStore:
    """SQLite(WAL) 任务存储：每操作独立连接，autocommit；跨进程共享同一文件即可当队列。"""

    def __init__(self, path=None):
        import pathlib
        self.path = str(path or config.JOBS)
        pathlib.Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(_SCHEMA)
            c.execute("PRAGMA journal_mode=WAL")
            have = {r["name"] for r in c.execute("PRAGMA table_info(jobs)").fetchall()}
            for col, typ in _ADDED_COLS.items():
                if col not in have:
                    c.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")

    def _conn(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.isolation_level = None      # 显式事务控制（claim 用 BEGIN IMMEDIATE）
        c.row_factory = sqlite3.Row
        return c

    # ---- 写 ----
    def create(self, question: str, auto_approve: bool = True,
               tenant_id: str = "demo", owner_id: str | None = None) -> str:
        job_id = uuid.uuid4().hex
        with self._conn() as c:
            c.execute("INSERT INTO jobs(id,tenant_id,owner_id,question,status,created_at,auto_approve) "
                      "VALUES(?,?,?,?,?,?,?)",
                      (job_id, tenant_id, owner_id, question, "queued", _now(),
                       1 if auto_approve else 0))
        return job_id

    def claim_next(self, worker_id: str) -> dict | None:
        """原子领取一条 queued 任务（BEGIN IMMEDIATE 拿写锁，避免多 worker 抢同一条）。"""
        c = self._conn()
        try:
            c.execute("BEGIN IMMEDIATE")
            r = c.execute("SELECT id, tenant_id, owner_id, question, auto_approve, attempts FROM jobs "
                          "WHERE status='queued' ORDER BY created_at ASC LIMIT 1").fetchone()
            if not r:
                c.execute("ROLLBACK")
                return None
            now = _now()
            c.execute("UPDATE jobs SET status='running', worker_id=?, started_at=?, heartbeat_at=?, "
                      "attempts=COALESCE(attempts,0)+1 "
                      "WHERE id=? AND status='queued'", (worker_id, now, now, r["id"]))
            c.execute("COMMIT")
            return {"id": r["id"], "question": r["question"],
                    "auto_approve": bool(r["auto_approve"]),
                    "attempts": int(r["attempts"] or 0) + 1,
                    "tenant_id": r["tenant_id"] or "demo", "owner_id": r["owner_id"]}
        finally:
            c.close()

    def set_running(self, job_id: str):
        with self._conn() as c:
            c.execute("UPDATE jobs SET status='running', started_at=?, heartbeat_at=? WHERE id=?",
                      (_now(), _now(), job_id))

    def heartbeat(self, job_id: str):
        with self._conn() as c:
            c.execute("UPDATE jobs SET heartbeat_at=? WHERE id=?", (_now(), job_id))

    def max_seq(self, job_id: str) -> int:
        with self._conn() as c:
            r = c.execute("SELECT COALESCE(MAX(seq),0) AS m FROM job_events WHERE job_id=?",
                          (job_id,)).fetchone()
        return int(r["m"])

    def append_event(self, job_id: str, seq: int, evt: dict):
        with self._conn() as c:
            c.execute("INSERT INTO job_events(job_id,seq,ts,type,data) VALUES(?,?,?,?,?)",
                      (job_id, seq, _now(), evt.get("type", "event"),
                       json.dumps(evt, ensure_ascii=False)))

    def finish(self, job_id: str, status: str, result: dict | None = None, error: str | None = None):
        """把任务置为终态。结果只存摘要（不含 markdown 正文），报告正文走 /reports 取。"""
        slim = None
        if result:
            slim = {k: result.get(k) for k in
                    ("question", "mode", "metrics", "charts", "report_path",
                     "spans", "llm_tokens", "llm_cost_usd")}
        with self._conn() as c:
            c.execute("""UPDATE jobs SET status=?, finished_at=?, report_path=?, metrics=?,
                         result=?, error=? WHERE id=?""",
                      (status, _now(),
                       (result or {}).get("report_path"),
                       json.dumps((result or {}).get("metrics", {}), ensure_ascii=False),
                       json.dumps(slim, ensure_ascii=False) if slim else None,
                       error, job_id))

    def requeue_stale(self, older_than_sec: int = 120, max_attempts: int = 3) -> int:
        """回收卡死任务：running 且心跳超时的重置回 queued 让别的 worker 重跑。

        超过 max_attempts 的直接判失败，避免「同一任务被无限重跑」。
        worker 执行期间由独立心跳线程保活，长 LLM 调用不会被误判为卡死。
        """
        cutoff = (datetime.datetime.now()
                  - datetime.timedelta(seconds=older_than_sec)).isoformat(timespec="seconds")
        with self._conn() as c:
            c.execute("UPDATE jobs SET status='failed', finished_at=?, "
                      "error='心跳超时且超过最大重试次数' "
                      "WHERE status='running' AND (heartbeat_at IS NULL OR heartbeat_at < ?) "
                      "AND COALESCE(attempts,0) >= ?", (_now(), cutoff, max_attempts))
            cur = c.execute("UPDATE jobs SET status='queued', worker_id=NULL, started_at=NULL, "
                            "heartbeat_at=NULL WHERE status='running' "
                            "AND (heartbeat_at IS NULL OR heartbeat_at < ?) "
                            "AND COALESCE(attempts,0) < ?", (cutoff, max_attempts))
            return cur.rowcount

    # ---- 读 ----
    def _row_to_job(self, r) -> dict:
        keys = r.keys()
        return {
            "id": r["id"], "tenant_id": r["tenant_id"] if "tenant_id" in keys else "demo",
            "owner_id": r["owner_id"] if "owner_id" in keys else None,
            "question": r["question"], "status": r["status"],
            "created_at": r["created_at"], "started_at": r["started_at"],
            "finished_at": r["finished_at"], "report_path": r["report_path"],
            "metrics": json.loads(r["metrics"]) if r["metrics"] else None,
            "result": json.loads(r["result"]) if r["result"] else None,
            "error": r["error"],
            "worker_id": r["worker_id"] if "worker_id" in keys else None,
        }

    def exists(self, job_id: str, tenant_id: str | None = "demo") -> bool:
        sql = "SELECT 1 FROM jobs WHERE id=?"
        params = [job_id]
        if tenant_id is not None:
            sql += " AND tenant_id=?"
            params.append(tenant_id)
        with self._conn() as c:
            return c.execute(sql, params).fetchone() is not None

    def get(self, job_id: str, tenant_id: str | None = "demo") -> dict | None:
        sql = "SELECT * FROM jobs WHERE id=?"
        params = [job_id]
        if tenant_id is not None:
            sql += " AND tenant_id=?"
            params.append(tenant_id)
        with self._conn() as c:
            r = c.execute(sql, params).fetchone()
            if not r:
                return None
            job = self._row_to_job(r)
            job["event_count"] = c.execute(
                "SELECT COUNT(*) AS n FROM job_events WHERE job_id=?", (job_id,)).fetchone()["n"]
        return job

    def list(self, limit: int = 20, tenant_id: str | None = "demo") -> list:
        sql = "SELECT * FROM jobs"
        params: list = []
        if tenant_id is not None:
            sql += " WHERE tenant_id=?"
            params.append(tenant_id)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._conn() as c:
            rows = c.execute(sql, params).fetchall()
        return [self._row_to_job(r) for r in rows]

    def events_since(self, job_id: str, cursor: int, tenant_id: str | None = "demo") -> builtins.list:
        sql = ("SELECT e.seq, e.ts, e.type, e.data FROM job_events e "
               "JOIN jobs j ON j.id=e.job_id WHERE e.job_id=? AND e.seq>?")
        params = [job_id, cursor]
        if tenant_id is not None:
            sql += " AND j.tenant_id=?"
            params.append(tenant_id)
        sql += " ORDER BY e.seq ASC"
        with self._conn() as c:
            rows = c.execute(sql, params).fetchall()
        return [{"seq": r["seq"], "ts": r["ts"], "type": r["type"],
                 "data": json.loads(r["data"]) if r["data"] else {}} for r in rows]


def _execute(store: JobStore, job_id: str, question: str, auto_approve: bool,
             tenant_id: str = "demo", owner_id: str | None = None):
    """真正执行一个任务：进度事件逐条落库并刷新心跳，终态在终事件之后写（SSE 不漏尾事件）。"""
    from api import service
    seq = store.max_seq(job_id)
    seq_lock = threading.Lock()          # 子 agent 并行时事件序号必须原子递增

    def on_event(evt: dict):
        nonlocal seq
        with seq_lock:
            seq += 1
            cur = seq
        store.append_event(job_id, cur, evt)
        store.heartbeat(job_id)            # 每个事件顺带心跳，长任务保持“活着”

    # 独立心跳线程：即使一次 LLM 调用/工具执行超过 stale 阈值也不会被判死重跑
    stop_beat = threading.Event()

    def _beat():
        while not stop_beat.wait(15):
            try:
                store.heartbeat(job_id)
            except Exception:
                pass

    beat_thread = threading.Thread(target=_beat, name=f"beat-{job_id[:8]}", daemon=True)
    beat_thread.start()
    try:
        store.set_running(job_id)
        on_event({"type": "start", "question": question})
        summary = service.analyze(question, auto_approve=auto_approve, on_event=on_event,
                                  tenant_id=tenant_id, owner_id=owner_id)
        on_event({"type": "done", "status": "succeeded",
                  "report_path": summary["report_path"], "charts": len(summary["charts"]),
                  "llm_tokens": summary["llm_tokens"]})
        store.finish(job_id, "succeeded", result=summary)
    except Exception as e:
        on_event({"type": "failed", "error": str(e)})
        store.finish(job_id, "failed", error=str(e))
    finally:
        stop_beat.set()
        beat_thread.join(timeout=2)


def get_store():
    """按 JOBS_BACKEND 返回任务仓库；默认 SQLite（零依赖），企业可切 Postgres。"""
    from storage.factory import get_job_repo
    return get_job_repo()


def submit(question: str, auto_approve: bool = True,
           tenant_id: str = "demo", owner_id: str | None = None) -> dict:
    """入队并返回 job_id；inline 模式顺带起后台线程执行，queue 模式等独立 worker 领取。"""
    store = get_store()
    job_id = store.create(question, auto_approve, tenant_id=tenant_id, owner_id=owner_id)
    mode = TASK_MODE()
    if mode == "inline":
        _executor.submit(_execute, store, job_id, question, auto_approve, tenant_id, owner_id)
    return {"job_id": job_id, "status": "queued", "mode": mode}
