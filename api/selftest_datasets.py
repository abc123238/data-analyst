# 数据接入自测：CSV→建表(类型推断/中文列名) / 列表可见 / 保护内置表 / 非法表名与空数据拦截。
# 用隔离的临时库，不污染演示库。运行：python -m api.selftest_datasets
import sys
import sqlite3
import tempfile
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from fastapi.testclient import TestClient
import config
from api.app import app


def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="ds_selftest_")) / "analytics.db"
    old_data = config.DATA
    config.DATA = tmp
    c = TestClient(app)
    try:
        csv_text = "地区,金额,数量\n华东,100.5,3\n华南,200,5\n"
        r = c.post("/datasets", json={"table": "sales", "csv": csv_text})
        d = r.json() if r.status_code == 201 else {}
        types = {col["name"]: col["type"] for col in d.get("columns", [])}
        ok1 = (r.status_code == 201 and d.get("rows") == 2
               and types.get("地区") == "TEXT" and types.get("金额") == "REAL"
               and types.get("数量") == "INTEGER")
        print(f"[{'PASS' if ok1 else 'FAIL'}] POST /datasets 建表 → {r.status_code} "
              f"行={d.get('rows')} 类型={types}")

        lst = c.get("/datasets").json()
        ok2 = any(x["table"] == "sales" and x["rows"] == 2 for x in lst.get("datasets", []))
        print(f"[{'PASS' if ok2 else 'FAIL'}] GET /datasets → 共 {lst.get('count')} 表，含 sales={ok2}")

        # 数据真的落库且类型正确
        con = sqlite3.connect(str(tmp))
        val = con.execute("SELECT 金额, 数量 FROM sales WHERE 地区='华东'").fetchone()
        con.close()
        ok3 = val == (100.5, 3)
        print(f"[{'PASS' if ok3 else 'FAIL'}] 落库值正确 → {val}")

        # 保护内置表
        rp = c.post("/datasets", json={"table": "orders", "csv": "a\n1\n"})
        ok4 = rp.status_code == 400
        print(f"[{'PASS' if ok4 else 'FAIL'}] 覆盖内置表 orders → {rp.status_code}")

        # 非法表名 / 空数据
        ri = c.post("/datasets", json={"table": "x;drop table t", "csv": "a\n1\n"})
        re = c.post("/datasets", json={"table": "empty", "csv": "a,b\n"})
        ok5 = ri.status_code == 400 and re.status_code == 400
        print(f"[{'PASS' if ok5 else 'FAIL'}] 非法表名/空数据 → {ri.status_code}/{re.status_code}")
    finally:
        config.DATA = old_data

    all_ok = ok1 and ok2 and ok3 and ok4 and ok5
    print(f"数据接入自测：{'PASS' if all_ok else 'FAIL'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
