# 队列模式自测：原子领取不重复 / 卡死任务回收 / 独立 worker 端到端跑通。
# 运行：python -m workers.selftest_queue
import pathlib
import sqlite3
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import os

for _k in ("ENTERPRISE_MODE", "AUTH_MODE", "API_KEY"):
    os.environ.pop(_k, None)

from api import jobs
from workers import runner


def main() -> int:
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="jobs_selftest_"))
    db = tmpdir / "jobs.db"
    store = jobs.JobStore(path=db)

    # 1) 原子领取：两个 queued 被两个 worker 各领一条，第三次无任务
    j1 = store.create("测试问题A")
    j2 = store.create("测试问题B")
    a = store.claim_next("w1")
    b = store.claim_next("w2")
    c = store.claim_next("w3")
    got = {a["id"] if a else None, b["id"] if b else None}
    ok1 = (a and b and not c and got == {j1, j2} and a["id"] != b["id"] and
           store.get(a["id"])["status"] == "running")
    print(f"[{'PASS' if ok1 else 'FAIL'}] 原子领取 → 领到 {sorted(x for x in got if x)}，第三次={c}")

    # 2) 崩溃恢复：把一条 running 任务心跳改成很久以前，requeue_stale 应回收为 queued
    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE jobs SET heartbeat_at=? WHERE id=?", ("2000-01-01T00:00:00", a["id"]))
    conn.commit()
    conn.close()
    n = store.requeue_stale(older_than_sec=60)
    ok2 = n >= 1 and store.get(a["id"])["status"] == "queued"
    print(f"[{'PASS' if ok2 else 'FAIL'}] 卡死回收 → 回收 {n} 条，A 状态={store.get(a['id'])['status']}")

    # 3) 独立 worker 端到端：用全新库，确保只领到本用例任务
    store3 = jobs.JobStore(path=tmpdir / "jobs3.db")
    j3 = store3.create("看看月度营收趋势")
    done = runner.process_one(store3, "worker-selftest")
    job = store3.get(j3)
    rev = (job.get("result") or {}).get("metrics", {}).get("total_revenue")
    ok3 = done == j3 and job["status"] == "succeeded" and rev and job["worker_id"] == "worker-selftest"
    print(f"[{'PASS' if ok3 else 'FAIL'}] worker 端到端 → status={job['status']} "
          f"营收={rev} worker={job.get('worker_id')}")

    # 4) queue 模式：submit 只入队不自动执行，由独立 worker 领取后才成功
    import os

    import config
    old_jobs, old_mode = config.JOBS, os.environ.get("TASK_MODE")
    config.JOBS = tmpdir / "jobs_mode.db"
    os.environ["TASK_MODE"] = "queue"
    try:
        res = jobs.submit("看看月度营收趋势")
        jid = res["job_id"]
        before = jobs.JobStore().get(jid)["status"]
        runner.process_one(jobs.JobStore(), "worker-queue")
        after = jobs.JobStore().get(jid)["status"]
    finally:
        config.JOBS = old_jobs
        if old_mode is None:
            os.environ.pop("TASK_MODE", None)
        else:
            os.environ["TASK_MODE"] = old_mode
    ok4 = res["mode"] == "queue" and before == "queued" and after == "succeeded"
    print(f"[{'PASS' if ok4 else 'FAIL'}] queue 模式 → 提交后={before}，worker 后={after}")

    all_ok = ok1 and ok2 and ok3 and ok4
    print(f"队列模式自测：{'PASS' if all_ok else 'FAIL'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
