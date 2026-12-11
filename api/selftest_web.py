# Web 前端自测：确认 / 托管页面、页面引用了关键端点、报告/图表可经 /reports 取到。
# 运行：python -m api.selftest_web
import sys
import time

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

    r = c.get("/")
    html = r.text if r.status_code == 200 else ""
    ok1 = (r.status_code == 200 and "text/html" in r.headers.get("content-type", "")
           and "data-analyst web ui" in html)
    print(f"[{'PASS' if ok1 else 'FAIL'}] GET / → {r.status_code} 页面标记={('data-analyst web ui' in html)}")

    need = ["/analyze/async", "/jobs/", "/events", "/reports/", "/jobs?limit=", "/datasets"]
    missing = [x for x in need if x not in html]
    ok2 = not missing
    print(f"[{'PASS' if ok2 else 'FAIL'}] 页面引用关键端点 → 缺={missing}")

    # 3) 端到端：跑一条异步任务，校验前端要用的报告 markdown 与图表 SVG 可经 /reports 取到
    job = {}
    sub = c.post("/analyze/async", json={"question": "各品类销售占比怎么样", "auto_approve": True})
    if sub.status_code == 202:
        jid = sub.json()["job_id"]
        for _ in range(150):
            job = c.get(f"/jobs/{jid}").json()
            if job.get("status") in ("succeeded", "failed"):
                break
            time.sleep(0.2)
    res = job.get("result") or {}
    rp = res.get("report_path") or ""
    base = rp.replace("\\", "/").split("/")[-1]
    charts = res.get("charts") or []
    md = c.get(f"/reports/{base}") if base else None
    svg = c.get(f"/reports/{charts[0]}") if charts else None
    ok3 = (job.get("status") == "succeeded" and md is not None and md.status_code == 200
           and "# 数据分析报告" in md.text and svg is not None and svg.status_code == 200)
    print(f"[{'PASS' if ok3 else 'FAIL'}] 报告/图表可访问 → md={getattr(md, 'status_code', None)} "
          f"svg={getattr(svg, 'status_code', None)} 图数={len(charts)}")

    all_ok = ok1 and ok2 and ok3
    print(f"Web 自测：{'PASS' if all_ok else 'FAIL'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
