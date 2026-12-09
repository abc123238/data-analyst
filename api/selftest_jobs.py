# 异步任务自测：提交 → 轮询至 succeeded → 校验结果/事件/计量 → SSE 拉取全量 → 历史列表。
# 运行：python -m api.selftest_jobs
import sys
import time
import json

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import os
for _k in ("ENTERPRISE_MODE", "AUTH_MODE", "API_KEY"):
    os.environ.pop(_k, None)

from fastapi.testclient import TestClient
from api.app import app


def main() -> int:
    c = TestClient(app)

    # 1) 提交异步任务，应立即拿到 202 + job_id
    r = c.post("/analyze/async", json={"question": "看看月度营收趋势", "auto_approve": True})
    job_id = r.json().get("job_id") if r.status_code == 202 else None
    ok1 = r.status_code == 202 and bool(job_id)
    print(f"[{'PASS' if ok1 else 'FAIL'}] POST /analyze/async → {r.status_code} job={job_id}")

    # 2) 轮询直到终态
    job = {}
    for _ in range(150):
        job = c.get(f"/jobs/{job_id}").json()
        if job.get("status") in ("succeeded", "failed"):
            break
        time.sleep(0.2)
    ok2 = job.get("status") == "succeeded" and bool(job.get("result"))
    rev = (job.get("result") or {}).get("metrics", {}).get("total_revenue")
    print(f"[{'PASS' if ok2 else 'FAIL'}] GET /jobs/{{id}} 终态 → {job.get('status')} "
          f"营收={rev} 事件数={job.get('event_count')}")

    # 3) 事件应有 planned/subagent_start/subagent_done/report/done
    sse = c.get(f"/jobs/{job_id}/events")
    body = sse.text
    need = ["planned", "subagent_start", "subagent_done", "report", "done"]
    ok3 = sse.status_code == 200 and all(f"event: {t}" in body for t in need) and "event: end" in body
    print(f"[{'PASS' if ok3 else 'FAIL'}] GET /jobs/{{id}}/events(SSE) → {sse.status_code} "
          f"含事件={[t for t in need if f'event: {t}' in body]}")

    # 4) 历史列表应含本次任务
    lst = c.get("/jobs").json()
    ok4 = any(x["id"] == job_id for x in lst.get("jobs", []))
    print(f"[{'PASS' if ok4 else 'FAIL'}] GET /jobs 历史 → 共 {lst.get('count')} 条，含本次={ok4}")

    all_ok = ok1 and ok2 and ok3 and ok4
    print(f"异步任务自测：{'PASS' if all_ok else 'FAIL'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
