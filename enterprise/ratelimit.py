# 每租户滑动窗口限流（跨进程：事件落 app.db）。
import time

from enterprise import db as idb
from enterprise.settings import load_settings


def allow(tenant_id: str, bucket: str = "analyze", per_min: int | None = None) -> bool:
    if per_min is None:
        per_min = load_settings().rate_per_min
    if per_min <= 0:
        return True
    now = time.time()
    try:
        with idb.conn() as c:
            c.execute("DELETE FROM rate_events WHERE ts < ?", (now - 60,))
            n = c.execute("SELECT COUNT(*) AS n FROM rate_events WHERE tenant_id=? AND bucket=? AND ts>?",
                          (tenant_id, bucket, now - 60)).fetchone()["n"]
            if n >= per_min:
                return False
            c.execute("INSERT INTO rate_events(tenant_id,bucket,ts) VALUES(?,?,?)",
                      (tenant_id, bucket, now))
        return True
    except Exception:
        return True
