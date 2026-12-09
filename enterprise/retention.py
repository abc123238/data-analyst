# 保留期清理：删除超期的终态任务/事件与本地报告文件。企业 PG/S3 由对应清理器扩展。
import datetime as dt
import pathlib
import sqlite3

import config
from enterprise.settings import load_settings


def sweep_jobs_sqlite(days: int) -> int:
    db = pathlib.Path(config.JOBS)
    if not db.exists():
        return 0
    cutoff = (dt.datetime.now(dt.timezone.utc)
              - dt.timedelta(days=days)).isoformat(timespec="seconds")
    con = sqlite3.connect(str(db))
    try:
        cur = con.execute("DELETE FROM jobs WHERE status IN ('succeeded','failed') "
                          "AND finished_at IS NOT NULL AND finished_at < ?", (cutoff,))
        n = cur.rowcount
        con.execute("DELETE FROM job_events WHERE job_id NOT IN (SELECT id FROM jobs)")
        con.commit()
        return n
    finally:
        con.close()


def sweep_reports(days: int) -> int:
    cutoff = (dt.datetime.now().timestamp() - days * 86400)
    removed = 0
    base = config.REPORTS
    if not base.exists():
        return 0
    for p in base.rglob("*"):
        if p.is_file() and p.suffix.lower() in (".md", ".svg"):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
            except OSError:
                pass
    return removed


def sweep() -> dict:
    s = load_settings()
    return {"jobs": sweep_jobs_sqlite(s.retention_event_days),
            "reports": sweep_reports(s.retention_report_days)}
