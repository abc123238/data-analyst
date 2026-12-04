# 数据接入：把用户上传的数据文件(CSV/TSV/TXT/JSON/Excel)解析后建表到 analytics.db，分析链据 live schema 自动可见。
# 安全：表名严格白名单；列名以双引号标识符安全引用（保留中文，转义内部引号防注入）；保护内置核心表不被覆盖。
import re
import csv
import io
import json
import sqlite3
import datetime
import pathlib

import config

MAX_BYTES = 5 * 1024 * 1024          # 单文件上限 5MB
MAX_ROWS = 200_000
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_PROTECTED = {"customers", "products", "orders", "order_items"}   # 内置演示表，禁止覆盖
_ALLOWED_TYPES = ("INTEGER", "REAL", "TEXT")

_XLSX_MAGIC = b"PK\x03\x04"                        # zip 容器 → xlsx
_XLS_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"   # OLE2 → xls
_BOM_UTF16 = (b"\xff\xfe", b"\xfe\xff")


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


def _cell_str(v) -> str:
    """Excel/JSON 单元格统一转字符串，供 _infer/_coerce 复用。"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.isoformat()
    return str(v)


def _decode_text(raw: bytes) -> str:
    if raw.startswith(_BOM_UTF16):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("gb18030")
    except UnicodeError:
        raise ValueError("无法识别文件编码（支持 UTF-8 / GBK / UTF-16）")


def _detect(filename: str, raw: bytes) -> str:
    """按魔数优先、扩展名次要判定格式。"""
    if raw.startswith(_XLSX_MAGIC):
        return "xlsx"
    if raw.startswith(_XLS_MAGIC):
        return "xls"
    if raw.startswith(_BOM_UTF16):
        return "text"
    suffix = pathlib.Path(filename or "").suffix.lower()
    if suffix == ".json":
        return "json"
    if suffix in (".tsv", ".tab"):
        return "tsv"
    if suffix == ".xlsx":
        return "xlsx"
    if suffix == ".xls":
        return "xls"
    if suffix in (".csv", ".txt", ".text"):
        return "text"
    if b"\x00" in raw[:4096]:
        raise ValueError("不支持的文件类型（支持 CSV / TSV / TXT / JSON / Excel）")
    return "text"


def _split_header(rows: list) -> tuple:
    """首行为表头，其余为数据行（去掉全空行）。"""
    if not rows:
        raise ValueError("文件为空")
    header = rows[0]
    body = [r for r in rows[1:] if any((c or "").strip() for c in r)]
    return list(header), body


def _parse_delimited(raw: bytes, delim: str | None = None) -> tuple:
    text = _decode_text(raw)
    if delim is None:
        try:
            delim = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|").delimiter
        except csv.Error:
            delim = ","
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    return _split_header(list(reader))


def _json_val(v) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float, bool, datetime.datetime, datetime.date)):
        return _cell_str(v)
    return json.dumps(v, ensure_ascii=False)   # 嵌套结构折叠成 JSON 文本


def _parse_json(raw: bytes) -> tuple:
    try:
        obj = json.loads(_decode_text(raw))
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON 解析失败：{e}")
    if isinstance(obj, dict):
        obj = [obj]
    if not isinstance(obj, list) or not obj:
        raise ValueError("JSON 需为非空数组")
    if all(isinstance(x, dict) for x in obj):
        headers: list = []
        for row in obj:
            for k in row.keys():
                if str(k) not in headers:
                    headers.append(str(k))
        rows = [[_json_val(row.get(h)) for h in headers] for row in obj]
        return headers, rows
    if all(isinstance(x, list) for x in obj):
        rows = [[_json_val(c) for c in r] for r in obj]
        return _split_header(rows)
    raise ValueError("JSON 需为对象数组或二维数组")


def _parse_xlsx(raw: bytes) -> tuple:
    try:
        import openpyxl
    except ImportError:
        raise ValueError("未安装 openpyxl，无法解析 .xlsx（pip install openpyxl）")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as e:
        raise ValueError(f"Excel(.xlsx) 解析失败：{e}")
    try:
        ws = wb.worksheets[0]
        rows = [[_cell_str(c) for c in r] for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()
    return _split_header(rows)


def _parse_xls(raw: bytes) -> tuple:
    try:
        import xlrd
    except ImportError:
        raise ValueError("未安装 xlrd，无法解析 .xls（pip install xlrd）")
    try:
        wb = xlrd.open_workbook(file_contents=raw)
    except Exception as e:
        raise ValueError(f"Excel(.xls) 解析失败：{e}")
    sh = wb.sheet_by_index(0)
    rows = [[_cell_str(sh.cell_value(r, c)) for c in range(sh.ncols)] for r in range(sh.nrows)]
    return _split_header(rows)


def _build_table(table: str, header: list, rows: list) -> dict:
    """把「表头 + 字符串行」落成 SQLite 表（存在则重建），返回 {table, rows, columns}。"""
    if not rows:
        raise ValueError("没有数据行")
    if len(rows) > MAX_ROWS:
        raise ValueError(f"数据行超过 {MAX_ROWS} 上限")
    if not header:
        raise ValueError("缺少表头")

    seen = set()
    cols = [_clean_col(h, i + 1, seen) for i, h in enumerate(header)]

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


def ingest(table: str, filename: str, raw: bytes) -> dict:
    """解析上传文件（按魔数/扩展名分流）并在 analytics.db 建表，拒绝覆盖内置表。"""
    table = (table or "").strip()
    if not _IDENT.match(table):
        raise ValueError("表名需为字母/数字/下划线，字母或下划线开头，长度≤63")
    if table in _PROTECTED:
        raise ValueError(f"'{table}' 是内置表，禁止覆盖，请换个表名")
    if not raw:
        raise ValueError("文件为空")
    if len(raw) > MAX_BYTES:
        raise ValueError(f"文件超过 {MAX_BYTES // 1024 // 1024}MB 上限")

    kind = _detect(filename, raw)
    if kind == "xlsx":
        header, rows = _parse_xlsx(raw)
    elif kind == "xls":
        header, rows = _parse_xls(raw)
    elif kind == "json":
        header, rows = _parse_json(raw)
    elif kind == "tsv":
        header, rows = _parse_delimited(raw, "\t")
    else:
        header, rows = _parse_delimited(raw)
    return _build_table(table, header, rows)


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
