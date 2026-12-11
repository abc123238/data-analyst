# 多租户隔离自测：AUTH_MODE=enforce 下任务/数据集/报告/SSE 按租户隔离，RBAC 生效。
# 用临时身份库 + 临时分析库，不污染演示数据。运行：python -m enterprise.selftest_isolation
import os
import pathlib
import sys
import tempfile
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

tmp = pathlib.Path(tempfile.mkdtemp(prefix="iso_"))
os.environ.pop("ENTERPRISE_MODE", None)
os.environ.pop("API_KEY", None)
os.environ["AUTH_MODE"] = "enforce"
os.environ["AUTH_SECRET"] = "isolation-selftest-secret"
os.environ["IDENTITY_DB"] = "sqlite:///" + str(tmp / "app.db")

import config

config.DATA = tmp / "analytics.db"          # 隔离分析库（首次使用自动播种）
config.JOBS = tmp / "jobs.db"

from fastapi.testclient import TestClient

from agents.toolkit import run_sql
from api.app import app
from enterprise import auth

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" → {detail}" if detail else ""))


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def wait(client, jid, headers, tries=150):
    job = {}
    for _ in range(tries):
        job = client.get(f"/jobs/{jid}", headers=headers).json()
        if job.get("status") in ("succeeded", "failed"):
            break
        time.sleep(0.2)
    return job


def main() -> int:
    uid_a = auth.create_user("tenant-a", "alice", "pw", role="analyst")
    token_a = auth.create_token(uid_a, ttl_hours=1)
    uid_v = auth.create_user("tenant-a", "vic", None, role="viewer")
    token_v = auth.create_token(uid_v, ttl_hours=1)
    uid_b = auth.create_user("tenant-b", "bob", "pw", role="analyst")
    token_b = auth.create_token(uid_b, ttl_hours=1)
    A, V, B = bearer(token_a), bearer(token_v), bearer(token_b)

    c = TestClient(app)

    # 1) 无凭证拒绝
    r = c.get("/jobs")
    check("未认证 401", r.status_code == 401, f"status={r.status_code}")

    # 2) alice 提交任务成功；bob 看不到（IDOR 404 / 列表不含）
    sub = c.post("/analyze/async", json={"question": "看看月度营收趋势", "auto_approve": True},
                 headers=A)
    jid = (sub.json() or {}).get("job_id") if sub.status_code == 202 else None
    job = wait(c, jid, A) if jid else {}
    check("alice 任务完成", sub.status_code == 202 and job.get("status") == "succeeded",
          f"status={job.get('status')} job={jid}")
    r404 = c.get(f"/jobs/{jid}", headers=B)
    lst_b = c.get("/jobs", headers=B).json()
    check("跨租户任务不可见",
          r404.status_code == 404 and all(x["id"] != jid for x in lst_b.get("jobs", [])),
          f"bob_get={r404.status_code} bob_count={lst_b.get('count')}")
    r_events = c.get(f"/jobs/{jid}/events", headers=B)
    check("跨租户事件流不可见", r_events.status_code == 404, f"status={r_events.status_code}")

    # 3) RBAC：viewer 不能分析/上传，但可读
    rv = c.post("/analyze", json={"question": "营收"}, headers=V)
    rv_read = c.get(f"/jobs/{jid}", headers=V)
    check("RBAC viewer", rv.status_code == 403 and rv_read.status_code == 200,
          f"analyze={rv.status_code} read={rv_read.status_code}")

    # 4) SSE 短时 ticket：有效 / 篡改
    t = c.post(f"/jobs/{jid}/ticket", headers=A)
    ticket = (t.json() or {}).get("ticket") if t.status_code == 200 else None
    ev = c.get(f"/jobs/{jid}/events?ticket={ticket}") if ticket else None
    bad = (ticket[:-3] + "abc") if ticket else ""
    ev_bad = c.get(f"/jobs/{jid}/events?ticket={bad}") if ticket else None
    check("SSE ticket", t.status_code == 200 and ev is not None and ev.status_code == 200
          and "event: planned" in ev.text
          and ev_bad is not None and ev_bad.status_code == 401,
          f"issue={t.status_code} ev={getattr(ev, 'status_code', None)} bad={getattr(ev_bad, 'status_code', None)}")

    # 5) 数据集按租户隔离
    csv = b"region,amount\n\xe5\x8d\x8e\xe4\xb8\x9c,100\n\xe5\x8d\x8e\xe5\x8d\x97,200\n"
    up = c.post("/datasets", data={"table": "sales"},
                files={"file": ("sales.csv", csv, "text/csv")}, headers=A)
    la = c.get("/datasets", headers=A).json()
    lb = c.get("/datasets", headers=B).json()
    check("数据集租户隔离", up.status_code == 201 and la.get("count") == 1
          and lb.get("count") == 0,
          f"upload={up.status_code} alice={la.get('count')} bob={lb.get('count')}")

    # 5b) SQL 工具层越权回归：列表不可见 ≠ SQL 读不到
    cross = run_sql('SELECT * FROM "tenant-a__sales"', tenant_id="tenant-b")
    enum = run_sql("SELECT name FROM sqlite_master", tenant_id="tenant-b")
    check("跨租户 SQL 读取被拒",
          not cross.get("ok") and bool(cross.get("dangerous")), str(cross)[:120])
    check("系统表枚举被拒", not enum.get("ok"), str(enum)[:120])

    # 6) 报告按租户隔离
    rp = (job.get("result") or {}).get("report_path") or ""
    base = rp.replace("\\", "/").split("/")[-1]
    ra = c.get(f"/reports/{base}", headers=A) if base else None
    rb = c.get(f"/reports/{base}", headers=B) if base else None
    check("报告租户隔离", ra is not None and ra.status_code == 200 and "# 数据分析报告" in ra.text
          and rb is not None and rb.status_code == 404,
          f"alice={getattr(ra, 'status_code', None)} bob={getattr(rb, 'status_code', None)}")

    ok = all(results)
    print(f"隔离自测：{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
