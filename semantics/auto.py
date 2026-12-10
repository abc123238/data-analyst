# 自动语义层：让「语义模型」不再只能手工写一份。
#
# 内置零售库用 semantics/metrics.json（人工定义的指标口径）。但外部库、
# 上传数据集没有这份定义，模型只能看列名瞎猜——这正是陌生库上准确率
# 掉到四成的主要原因。本模块补上两条自动来源：
#
#   1. database_description/*.csv —— 数据库自带的列含义、枚举值、代码值、
#      计算口径（如 `+`: positive、`c`: carbon、`eligible free rate = A / B`）。
#      这是人工标注的语义信息，质量远高于从数据值里做子串检索。
#   2. 从 SQLite 直接抽值域与外键 —— 连描述文件都没有的库也能得到一份
#      最小语义块（低基数列的全部取值 + 外键关系）。
#
# 输出按题目相关性裁剪，控制上下文开销；同一份定义既给 SQL 生成用，
# 也给结果断言用（值域可作为取值范围校验的基准）。
import csv
import json
import pathlib
import re
import sqlite3

_STOP = frozenset("""
a an the and or but for with from by in on at of to as is are was were be been being
do does did doing have has had having this that these those it its they them their
what which who whom whose how when where why can could would should will shall may
might must not no nor if then than so such very more most less least many much few
each every any all some one two three first last there here about into over under
between among per via using use used want need tell me please give list show find
get i'm i we you he she his her your our my me us return returns please
give me the of in for with
""".split())
# 注意：total / number / count / value / average 故意**不**列为停用词——
# 它们在数据库列名里是有区分度的实义词（NumTstTakr、total price、AvgScrWrite）。

_TERM = re.compile(r"[A-Za-z][A-Za-z0-9_'-]{2,}")
# 值定义里出现这些符号，通常意味着「代码值 / 枚举 / 计算口径」，无条件保留
_CODE = re.compile(r'[:=]|"[^"]+"|\+\s*:|\d\s*:|[・•]')


def _read_csv(path: pathlib.Path) -> list[dict]:
    """描述文件编码不统一（BOM / UTF-8 / 部分 latin-1 字节），逐个尝试。"""
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            with path.open(encoding=enc, errors="replace", newline="") as f:
                return list(csv.DictReader(f))
        except (UnicodeDecodeError, csv.Error):
            continue
    return []


def _clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\ufeff", "")).strip()


def _informative(col: str, desc: str) -> bool:
    """丢掉「描述就是列名重写一遍」的噪音行（BIRD 里相当多）。"""
    if not desc:
        return False
    d = desc.lower().replace("_", " ").replace("-", " ")
    c = col.lower().replace("_", " ").replace("-", " ")
    if d == c or d in (f"the {c}", f"{c} of the", f"{c} name"):
        return False
    return len(desc) > 3


def load_descriptions(db_dir: pathlib.Path) -> dict:
    """读取 {db_dir}/database_description/{table}.csv → {表名: [列定义]}。

    CSV 约定列：original_column_name / column_name / column_description /
    data_format / value_description。用 original_column_name 对齐真实列名。
    """
    desc_dir = db_dir / "database_description"
    if not desc_dir.exists():
        return {}
    out: dict[str, list[dict]] = {}
    for f in sorted(desc_dir.glob("*.csv")):
        rows = []
        for r in _read_csv(f):
            col = _clean(r.get("original_column_name"))
            if not col:
                continue
            desc = _clean(r.get("column_description"))
            val = _clean(r.get("value_description"))
            # 有些表用 column_name 写人话、column_description 留空
            alt = _clean(r.get("column_name"))
            if not _informative(col, desc) and _informative(col, alt):
                desc = alt
            # 大量行的 value_description 只是把 column_description 复述一遍。
            # 重复内容不会增加信息，只会挤占上下文，去掉后再保留额外口径。
            if desc and val:
                if val.lower() == desc.lower():
                    val = ""
                elif val.lower().startswith(desc.lower()):
                    val = val[len(desc):].lstrip(" :;：，,")
            if not desc and not val:
                continue
            rows.append({"col": col, "desc": desc, "value": val,
                         "fmt": _clean(r.get("data_format"))})
        if rows:
            out[f.stem] = rows
    return out


def _terms(text: str) -> set[str]:
    out = set()
    for w in _TERM.findall(text or ""):
        w = w.strip("'-_").lower()
        if len(w) >= 3 and w not in _STOP:
            out.add(w)
    return out


def _score(row: dict, terms: set[str]) -> int:
    """列与当前问题的相关度：列名命中权重最高，其次是描述与值定义。"""
    col = row["col"].lower().replace("_", " ")
    s = 3 * sum(1 for t in terms if t in col)
    s += min(3, sum(1 for t in terms if t in row["desc"].lower()))
    s += min(2, sum(1 for t in terms if t in row["value"].lower()))
    if row["value"] and _CODE.search(row["value"]):
        s += 4                                  # 代码值/枚举：模型最容易猜错
    return s


def build_block(descriptions: dict, question: str, evidence: str = "",
                max_chars: int = 2600) -> str:
    """生成按题目裁剪的语义块。相关列优先，代码值列无条件保留。

    裁剪是必须的：单库描述最多上万字符，全塞进每题提示词既贵又淹没信号。
    """
    if not descriptions:
        return ""
    terms = _terms(f"{question} {evidence}")
    lines: list[tuple[int, str, str]] = []
    for table, rows in descriptions.items():
        for r in rows:
            s = _score(r, terms)
            if s == 0:
                continue
            parts = []
            if _informative(r["col"], r["desc"]):
                parts.append(r["desc"][:110])
            if r["value"]:
                parts.append("取值/口径: " + r["value"][:190])
            if not parts:
                continue
            lines.append((s, table, f'  "{r["col"]}" — ' + "；".join(parts)))

    if not lines:
        return ""
    lines.sort(key=lambda x: (-x[0], x[1]))
    by_table: dict[str, list[str]] = {}
    for _, t, line in lines:
        by_table.setdefault(t, []).append(line)
    out = "【列含义与取值口径（来自数据库描述，优先采信）】\n"
    for t, ls in by_table.items():
        out += f'表 "{t}"：\n' + "\n".join(ls) + "\n"
        if len(out) > max_chars:
            break
    if len(out) > max_chars:
        out = out[:max_chars].rsplit("\n", 1)[0] + "\n"
    return out.rstrip()


def auto_values(db_path: pathlib.Path, max_distinct: int = 12,
                max_tables: int = 40, tables: set[str] | None = None) -> str:
    """没有描述文件时的兜底：直接从 SQLite 抽值域、外键、行数。

    低基数列给全部取值（代码值映射），高基数列只标种数，外键单独列出。
    这样任意上传的 CSV/Excel 入库后也能立即得到一份最小语义块。
    tables 用于多租户隔离：只暴露调用方确认可见的表。
    """
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        if tables is not None:
            names = [n for n in names if n in tables]
        tables = names[:max_tables]
        blocks, fks = [], []
        for t in tables:
            q = f'"{t}"'
            try:
                nrows = con.execute(f"SELECT COUNT(*) FROM {q}").fetchone()[0]
            except sqlite3.Error:
                continue
            cols = list(con.execute(f"PRAGMA table_info({q})"))
            lines = [f'表 "{t}"（{nrows} 行）']
            for c in cols:
                name, typ = c[1], (c[2] or "").strip()
                cq = f'"{name}"'
                try:
                    n = con.execute(
                        f"SELECT COUNT(DISTINCT {cq}) FROM {q}").fetchone()[0]
                except sqlite3.Error:
                    continue
                hint = ""
                if 0 < n <= max_distinct:
                    vals = [r[0] for r in con.execute(
                        f"SELECT DISTINCT {cq} FROM {q} WHERE {cq} IS NOT NULL "
                        f"LIMIT {max_distinct}")]
                    hint = "  取值: " + ", ".join(str(v)[:24] for v in vals)
                elif n:
                    hint = f"  （{n} 种取值）"
                lines.append(f"  {name} {typ}{hint}")
            for r in con.execute(f"PRAGMA foreign_key_list({q})"):
                fks.append(f'  "{t}"."{r[3]}" = "{r[2]}"."{r[4]}"')
            blocks.append("\n".join(lines))
        text = "\n\n".join(blocks)
        if fks:
            text += "\n\n外键关系（连接用）：\n" + "\n".join(sorted(set(fks)))
        return text
    finally:
        con.close()


def describe_db(db_dir: pathlib.Path, db_path: pathlib.Path | None = None) -> dict:
    """把一个库的全部描述读成可序列化结构，便于缓存与复用。"""
    d = load_descriptions(db_dir)
    return {"tables": d,
            "columns": sum(len(v) for v in d.values()),
            "source": str(db_dir / "database_description")}


if __name__ == "__main__":            # 自检：python -m semantics.auto <db_dir>
    import sys
    root = pathlib.Path(sys.argv[1])
    desc = load_descriptions(root)
    print(f"解析 {len(desc)} 张表 / {sum(len(v) for v in desc.values())} 列")
    print(build_block(desc, "closed schools with highest SAT writing score",
                      "SAT writing score: average writing score")[:900])
