# API 自测：用 FastAPI TestClient 走完整请求链路（health / analyze 正常 / analyze 空问题 400）。
# 运行：python -m api.selftest_api
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import os

for _k in ("ENTERPRISE_MODE", "AUTH_MODE", "API_KEY"):
    os.environ.pop(_k, None)      # 保证在 demo 模式断言

from fastapi.testclient import TestClient

from api.app import app


def main() -> int:
    c = TestClient(app)

    h = c.get("/health")
    ok1 = h.status_code == 200 and h.json().get("status") == "ok"
    print(f"[{'PASS' if ok1 else 'FAIL'}] GET /health → {h.status_code} {h.json()}")

    r = c.post("/analyze", json={"question": "近两年营收趋势和各品类占比", "auto_approve": True})
    j = r.json() if r.status_code == 200 else {}
    ok2 = (r.status_code == 200 and j.get("metrics", {}).get("total_revenue", 0) > 0
           and len(j.get("charts", [])) > 0)
    print(f"[{'PASS' if ok2 else 'FAIL'}] POST /analyze → {r.status_code} "
          f"营收={j.get('metrics', {}).get('total_revenue')} 图={len(j.get('charts', []))}")

    e = c.post("/analyze", json={"question": "   "})
    ok3 = e.status_code == 400
    print(f"[{'PASS' if ok3 else 'FAIL'}] POST /analyze 空问题 → {e.status_code}")

    all_ok = ok1 and ok2 and ok3
    print(f"API 自测：{'PASS' if all_ok else 'FAIL'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
