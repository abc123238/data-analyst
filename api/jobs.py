# 异步任务系统：提交返回 job_id，后台线程执行分析流水线，进度事件落 SQLite 供轮询/SSE 回放。
# 单进程内 ThreadPoolExecutor 执行（uvicorn 多 worker 下需外部队列，见 README）。
import json
import uuid
import sqlite3
import datetime
from concurrent.futures import ThreadPoolExecutor

import config

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="analyze")

TERMINAL = ("succeeded", "failed")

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


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


class JobStore:
    """SQLite(WAL) 任务存储：每个操作独立连接，写线程与读请求并发安全。"""

    def __init__(self, path=None):
        self.path = str(path or config.JOBS)
        import pathlib
        pathlib.Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(_SCHEMA)
            c.execute("PRAGMA journal_mode=WAL")

    def _conn(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        return c

    # ---- 写 ----
    def create(self, question: str) -> str:
        job_id = uuid.uuid4().hex
        with self._conn() as c:
            c.execute("INSERT INTO jobs(id,question,status,created_at) VALUES(?,?,?,?)",
                      (job_id, question, "queued", _now()))
        return job_id

    def set_running(self, job_id: str):
        with self._conn() as c:
            c.execute("UPDATE jobs SET status='running', started_at=? WHERE id=?",
                      (_now(), job_id))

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

    # ---- 读 ----
    def exists(self, job_id: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is not None

    def _row_to_job(self, r) -> dict:
        return {
            "id": r["id"], "question": r["question"], "status": r["status"],
            "created_at": r["created_at"], "started_at": r["started_at"],
            "finished_at": r["finished_at"], "report_path": r["report_path"],
            "metrics": json.loads(r["metrics"]) if r["metrics"] else None,
            "result": json.loads(r["result"]) if r["result"] else None,
            "error": r["error"],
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


def _worker(job_id: str, question: str, auto_approve: bool):
    """后台执行：把 loop 进度事件逐条落库，最后置终态（终态在终事件之后写，SSE 才不会漏尾事件）。"""
    from api import service
    store = JobStore()
    seq = store.max_seq(job_id)

    def on_event(evt: dict):
        nonlocal seq
        seq += 1
        store.append_event(job_id, seq, evt)

    try:
        store.set_running(job_id)
        on_event({"type": "start", "question": question})
        summary = service.analyze(question, auto_approve=auto_approve, on_event=on_event)
        on_event({"type": "done", "status": "succeeded",
                  "report_path": summary["report_path"], "charts": len(summary["charts"]),
                  "llm_tokens": summary["llm_tokens"]})
        store.finish(job_id, "succeeded", result=summary)
    except Exception as e:
        on_event({"type": "error", "error": str(e)})
        store.finish(job_id, "failed", error=str(e))


def submit(question: str, auto_approve: bool = True) -> dict:
    """创建任务并异步执行，立即返回 job_id（不阻塞请求）。"""
    store = JobStore()
    job_id = store.create(question)
    _executor.submit(_worker, job_id, question, auto_approve)
    return {"job_id": job_id, "status": "queued"}
