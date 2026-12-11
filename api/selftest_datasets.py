# 数据接入自测：多格式(CSV/GBK/TSV/JSON/xlsx) → 建表(类型推断/中文列名)；列表可见；保护内置表；
# 非法表名/空数据/未知二进制/超限拦截。用隔离的临时库，不污染演示库。
# 运行：python -m api.selftest_datasets
import io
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

from fastapi.testclient import TestClient

import config
from api.app import app

results = []


def check(name: str, ok: bool, detail: str = ""):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" → {detail}" if detail else ""))


def post(c, table: str, name: str, content: bytes, ctype: str = "application/octet-stream"):
    return c.post("/datasets", data={"table": table},
                  files={"file": (name, content, ctype)})


def make_xlsx() -> bytes | None:
    try:
        from openpyxl import Workbook
    except ImportError:
        return None
    wb = Workbook()
    ws = wb.active
    ws.append(["城市", "销量"])
    ws.append(["北京", 10])
    ws.append(["上海", 20])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="ds_selftest_")) / "analytics.db"
    old_data = config.DATA
    config.DATA = tmp
    c = TestClient(app)
    try:
        # 1) CSV（中文 UTF-8）类型推断 + 落库值
        csv_text = "地区,金额,数量\n华东,100.5,3\n华南,200,5\n"
        r = post(c, "sales", "sales.csv", csv_text.encode("utf-8"), "text/csv")
        d = r.json() if r.status_code == 201 else {}
        types = {col["name"]: col["type"] for col in d.get("columns", [])}
        check("CSV 建表+类型推断", r.status_code == 201 and d.get("rows") == 2
              and types.get("地区") == "TEXT" and types.get("金额") == "REAL"
              and types.get("数量") == "INTEGER",
              f"{r.status_code} 行={d.get('rows')} 类型={types}")

        lst = c.get("/datasets").json()
        check("GET /datasets 含 sales", any(x["table"] == "sales" and x["rows"] == 2
              for x in lst.get("datasets", [])), f"共 {lst.get('count')} 表")

        con = sqlite3.connect(str(tmp))
        val = con.execute("SELECT 金额, 数量 FROM sales WHERE 地区='华东'").fetchone()
        con.close()
        check("落库值正确", val == (100.5, 3), f"{val}")

        # 2) GBK 编码 CSV（中文 Excel 常见导出）不乱码
        gbk = "地区,金额\n华东,100\n华南,200\n".encode("gbk")
        r = post(c, "gbk_sales", "gbk.csv", gbk, "text/csv")
        gd = r.json() if r.status_code == 201 else {}
        gcols = {col["name"] for col in gd.get("columns", [])}
        con = sqlite3.connect(str(tmp))
        gval = con.execute("SELECT 金额 FROM gbk_sales WHERE 地区='华东'").fetchone()
        con.close()
        check("GBK 编码回退不乱码", r.status_code == 201 and "地区" in gcols and gval == (100,),
              f"{r.status_code} 列={gcols} 值={gval}")

        # 3) TSV（制表符）
        tsv = "a\tb\n1\t2\n3\t4\n".encode("utf-8")
        r = post(c, "tsv_t", "t.tsv", tsv, "text/tab-separated-values")
        td = r.json() if r.status_code == 201 else {}
        ttypes = {col["name"]: col["type"] for col in td.get("columns", [])}
        check("TSV 建表", r.status_code == 201 and td.get("rows") == 2
              and ttypes.get("a") == "INTEGER", f"{r.status_code} 类型={ttypes}")

        # 4) JSON（对象数组）
        js = b'[{"name":"\xe7\x94\xb2","qty":3},{"name":"\xe4\xb9\x99","qty":5}]'
        r = post(c, "json_t", "d.json", js, "application/json")
        jd = r.json() if r.status_code == 201 else {}
        jtypes = {col["name"]: col["type"] for col in jd.get("columns", [])}
        check("JSON 对象数组建表", r.status_code == 201 and jd.get("rows") == 2
              and jtypes.get("qty") == "INTEGER", f"{r.status_code} 类型={jtypes}")

        # 5) xlsx（openpyxl 内存生成）
        xlsx = make_xlsx()
        if xlsx is None:
            check("xlsx 建表（跳过：未安装 openpyxl）", True)
        else:
            r = post(c, "xlsx_t", "d.xlsx", xlsx,
                     "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            xd = r.json() if r.status_code == 201 else {}
            xtypes = {col["name"]: col["type"] for col in xd.get("columns", [])}
            check("xlsx 建表", r.status_code == 201 and xd.get("rows") == 2
                  and xtypes.get("城市") == "TEXT" and xtypes.get("销量") == "INTEGER",
                  f"{r.status_code} 类型={xtypes}")

        # 6) 保护内置表
        rp = post(c, "orders", "x.csv", b"a\n1\n", "text/csv")
        check("覆盖内置表 orders 拦截", rp.status_code == 400, f"{rp.status_code}")

        # 7) 非法表名
        ri = post(c, "x;drop table t", "x.csv", b"a\n1\n", "text/csv")
        check("非法表名拦截", ri.status_code == 400, f"{ri.status_code}")

        # 8) 空数据（只有表头）
        re = post(c, "empty", "e.csv", b"a,b\n", "text/csv")
        check("空数据拦截", re.status_code == 400, f"{re.status_code}")

        # 9) 未知二进制（含 NUL，非已知魔数）
        rb = post(c, "blob", "x.bin", b"\x00\x01\x02\x03randombytes", "application/octet-stream")
        check("未知二进制拦截", rb.status_code == 400, f"{rb.status_code}")

        # 10) 超限 >5MB
        big = b"a\n" + b"1\n" * (3 * 1024 * 1024)
        rs = post(c, "big", "big.csv", big, "text/csv")
        check("超 5MB 拦截", rs.status_code == 400, f"{rs.status_code}")
    finally:
        config.DATA = old_data

    all_ok = all(results)
    print(f"数据接入自测：{'PASS' if all_ok else 'FAIL'}（{sum(results)}/{len(results)}）")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
