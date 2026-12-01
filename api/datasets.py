# 数据接入：把用户上传的 CSV 解析后建表到 analytics.db，分析链据 live schema 自动可见。
# 安全：表名严格白名单；列名以双引号标识符安全引用（保留中文，转义内部引号防注入）；保护内置核心表不被覆盖。
import re
import csv
import io
import sqlite3

import config

MAX_BYTES = 5 * 1024 * 1024          # 单文件上限 5MB
MAX_ROWS = 200_000
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_PROTECTED = {"customers", "products", "orders", "order_items"}   # 内置演示表，禁止覆盖
_ALLOWED_TYPES = ("INTEGER", "REAL", "TEXT")


def _q(name: str) -> str:
    """双引号标识符转义（用于列名/已校验的表名）。"""
    return '"' + name.replace('"', '""') + '"'


def _clean_col(header: str, idx: int, seen: set) -> str:
    """保留列名原文（含中文），仅去 BOM/换行/NUL 等控制字符并去重。"""
    base = (header or "").lstrip("﻿").replace("\x00", "").replace("\r", "").replace("\n", "").strip()
    if not base:
        base = f"col_{idx}"
    name, k = base, 1
    while name in seen:
        name = f"{base}_{k}"; k += 1
    seen.add(name)
    return name


def _infer(values: list) -> str:
    vals = [v for v in values if v != ""]
    if not vals:
        return "TEXT"
    try:
        for v in vals:
            int(v)
        return "INTEGER"
    except ValueError:
        pass
    try:
        for v in vals:
            float(v)
        return "REAL"
    except ValueError:
        pass
    return "TEXT"


def _coerce(raw: str, typ: str):
    if raw == "":
        return None
    if typ == "INTEGER":
        try:
            return int(raw)
        except ValueError:
            return None
    if typ == "REAL":
        try:
            return float(raw)
        except ValueError:
            return None
    return raw


def ingest_csv(table: str, csv_text: str) -> dict:
    """解析 CSV 并在 analytics.db 建表（已存在则重建，但拒绝覆盖内置核心表）。"""
    table = (table or "").strip()
    if not _IDENT.match(table):
        raise ValueError("表名需为字母/数字/下划线，字母或下划线开头，长度≤63")
    if table in _PROTECTED:
        raise ValueError(f"'{table}' 是内置表，禁止覆盖，请换个表名")
    if len(csv_text.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"CSV 超过 {MAX_BYTES // 1024 // 1024}MB 上限")

    reader = csv.reader(io.StringIO(csv_text))
    try:
        header = next(reader)
    except StopIteration:
        raise ValueError("CSV 为空")
    seen = set()
    cols = [_clean_col(h, i + 1, seen) for i, h in enumerate(header)]
    rows = [r for r in reader if any((c or "").strip() for c in r)]
    if not rows:
        raise ValueError("CSV 没有数据行")
    if len(rows) > MAX_ROWS:
        raise ValueError(f"数据行超过 {MAX_ROWS} 上限")

    types = []
    for ci in range(len(cols)):
        vals = [(r[ci].strip() if ci < len(r) and r[ci] is not None else "") for r in rows]
        types.append(_infer(vals))

    data = []
    for r in rows:
        vals = []
        for ci, t in enumerate(types):
            raw = r[ci].strip() if ci < len(r) and r[ci] is not None else ""
            vals.append(_coerce(raw, t))
        data.append(vals)

    con = sqlite3.connect(config.DATA)
    try:
        cur = con.cursor()
        cur.execute(f"DROP TABLE IF EXISTS {_q(table)}")
        coldef = ", ".join(f"{_q(c)} {t}" for c, t in zip(cols, types))
        cur.execute(f"CREATE TABLE {_q(table)} ({coldef})")
        ph = ",".join("?" * len(cols))
        cur.executemany(f"INSERT INTO {_q(table)} VALUES ({ph})", data)
        con.commit()
        n = cur.execute(f"SELECT COUNT(*) FROM {_q(table)}").fetchone()[0]
    finally:
        con.close()
    return {"table": table, "rows": n,
            "columns": [{"name": c, "type": t} for c, t in zip(cols, types)]}


def list_datasets() -> list:
    """列出库中用户表：表名 + 行数 + 列（含类型）。"""
    con = sqlite3.connect(config.DATA)
    con.row_factory = sqlite3.Row
    try:
        tables = [r["name"] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        out = []
        for t in tables:
            cnt = con.execute(f"SELECT COUNT(*) FROM {_q(t)}").fetchone()[0]
            cols = [{"name": r["name"], "type": r["type"]}
                    for r in con.execute(f"PRAGMA table_info({_q(t)})")]
            out.append({"table": t, "rows": cnt, "protected": t in _PROTECTED, "columns": cols})
        return out
    finally:
        con.close()
