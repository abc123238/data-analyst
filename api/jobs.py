# 异步任务系统：提交返回 job_id；支持两种执行模式。
#   - inline（默认）：API 进程内线程池执行，零额外进程，适合演示/单机。
#   - queue：SQLite 当任务队列，API 只入队，独立 worker 进程原子领取执行 —— 可横向扩展 + 崩溃恢复。
# 进度事件落 job_events，供轮询/SSE 回放；heartbeat + requeue_stale 防止 worker 崩溃后任务永久卡死。
import os
import json
import uuid
import sqlite3
import datetime
from concurrent.futures import ThreadPoolExecutor

import config

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="analyze")

TERMINAL = ("succeeded", "failed")
TASK_MODE = lambda: os.environ.get("TASK_MODE", "inline").lower()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id          TEXT PRIMARY KEY,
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
"""

# 队列模式新增列（老库自动补齐）
_ADDED_COLS = {
    "worker_id": "TEXT",
    "heartbeat_at": "TEXT",
    "auto_approve": "INTEGER DEFAULT 1",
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
    def create(self, question: str, auto_approve: bool = True) -> str:
        job_id = uuid.uuid4().hex
        with self._conn() as c:
            c.execute("INSERT INTO jobs(id,question,status,created_at,auto_approve) VALUES(?,?,?,?,?)",
                      (job_id, question, "queued", _now(), 1 if auto_approve else 0))
        return job_id

    def claim_next(self, worker_id: str) -> dict | None:
        """原子领取一条 queued 任务（BEGIN IMMEDIATE 拿写锁，避免多 worker 抢同一条）。"""
        c = self._conn()
        try:
            c.execute("BEGIN IMMEDIATE")
            r = c.execute("SELECT id, question, auto_approve FROM jobs "
                          "WHERE status='queued' ORDER BY created_at ASC LIMIT 1").fetchone()
            if not r:
                c.execute("ROLLBACK")
                return None
            now = _now()
            c.execute("UPDATE jobs SET status='running', worker_id=?, started_at=?, heartbeat_at=? "
                      "WHERE id=? AND status='queued'", (worker_id, now, now, r["id"]))
            c.execute("COMMIT")
            return {"id": r["id"], "question": r["question"],
                    "auto_approve": bool(r["auto_approve"])}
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

    def requeue_stale(self, older_than_sec: int = 120) -> int:
        """回收卡死任务：running 且心跳超时（worker 崩溃）的，重置回 queued 让别的 worker 重跑。"""
        cutoff = (datetime.datetime.now()
                  - datetime.timedelta(seconds=older_than_sec)).isoformat(timespec="seconds")
        with self._conn() as c:
            cur = c.execute("UPDATE jobs SET status='queued', worker_id=NULL, started_at=NULL, "
                            "heartbeat_at=NULL WHERE status='running' "
                            "AND (heartbeat_at IS NULL OR heartbeat_at < ?)", (cutoff,))
            return cur.rowcount

    # ---- 读 ----
    def exists(self, job_id: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is not None

    def _row_to_job(self, r) -> dict:
        keys = r.keys()
        return {
            "id": r["id"], "question": r["question"], "status": r["status"],
            "created_at": r["created_at"], "started_at": r["started_at"],
            "finished_at": r["finished_at"], "report_path": r["report_path"],
            "metrics": json.loads(r["metrics"]) if r["metrics"] else None,
            "result": json.loads(r["result"]) if r["result"] else None,
            "error": r["error"],
            "worker_id": r["worker_id"] if "worker_id" in keys else None,
        }

    def get(self, job_id: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not r:
                return None
            job = self._row_to_job(r)
            job["event_count"] = c.execute(
                "SELECT COUNT(*) AS n FROM job_events WHERE job_id=?", (job_id,)).fetchone()["n"]
        return job

    def list(self, limit: int = 20) -> list:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?",
                             (limit,)).fetchall()
        return [self._row_to_job(r) for r in rows]

    def events_since(self, job_id: str, cursor: int) -> list:
        with self._conn() as c:
            rows = c.execute("""SELECT seq, ts, type, data FROM job_events
                                WHERE job_id=? AND seq>? ORDER BY seq ASC""",
                             (job_id, cursor)).fetchall()
        return [{"seq": r["seq"], "ts": r["ts"], "type": r["type"],
                 "data": json.loads(r["data"]) if r["data"] else {}} for r in rows]


def _execute(store: JobStore, job_id: str, question: str, auto_approve: bool):
    """真正执行一个任务：进度事件逐条落库并刷新心跳，终态在终事件之后写（SSE 不漏尾事件）。"""
    from api import service
    seq = store.max_seq(job_id)

    def on_event(evt: dict):
        nonlocal seq
        seq += 1
        store.append_event(job_id, seq, evt)
        store.heartbeat(job_id)            # 每个事件顺带心跳，长任务保持“活着”

    try:
        store.set_running(job_id)
        on_event({"type": "start", "question": question})
        summary = service.analyze(question, auto_approve=auto_approve, on_event=on_event)
        on_event({"type": "done", "status": "succeeded",
                  "report_path": summary["report_path"], "charts": len(summary["charts"]),
                  "llm_tokens": summary["llm_tokens"]})
        store.finish(job_id, "succeeded", result=summary)
    except Exception as e:
        on_event({"type": "failed", "error": str(e)})
        store.finish(job_id, "failed", error=str(e))


def submit(question: str, auto_approve: bool = True) -> dict:
    """入队并返回 job_id；inline 模式顺带起后台线程执行，queue 模式等独立 worker 领取。"""
    store = JobStore()
    job_id = store.create(question, auto_approve)
    mode = TASK_MODE()
    if mode == "inline":
        _executor.submit(_execute, store, job_id, question, auto_approve)
    return {"job_id": job_id, "status": "queued", "mode": mode}
