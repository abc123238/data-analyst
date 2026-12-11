# 外部基准评测：BIRD Mini-Dev（500 题 / 11 个真实跨领域库 / 官方标注）。
#
# 为什么要有这一层：项目内置库是自造的 434 单合成数据、题库也是自己出的，
# 再大的自造数据集也改变不了「自己出题自己判卷」。BIRD 的库是别人建的、
# 题是别人标的、列名是真实系统里的怪名字（含空格、缩写、多语言），
# 在这里跑出来的数字才具备外部效度。
#
# 指标：Execution Accuracy（EX）——预测 SQL 与 gold SQL 在真库上的执行结果
# 是否等价。不做字符串比对：同一语义有无数种写法，只有结果能判定。
#
# 运行：
#   python -m eval.bird_bench --gold --mini               # 10 题冒烟，自检管道（无需 API）
#   python -m eval.bird_bench --mini                      # 10 题快速试跑
#   python -m eval.bird_bench --all --workers 8           # 全量（单次生成基线）
#   python -m eval.bird_bench --all --repair              # 编译失败时定向重试
#   python -m eval.bird_bench --all --probe               # 按题检索库内真实值后再生成
#   python -m eval.bird_bench --all --probe-empty         # 消融：同措辞但不给线索
#   python -m eval.bird_bench --all --vote                # 3 候选按执行结果投票
#
# 注意：probe / probe-empty / vote 都是消融实验模式，实测增益落在提示词波动
# 范围内（41.4%~43.4%），不要当成生产能力；详见 docs/07-evaluation.md 6.9 节。
import json
import pathlib
import re
import sqlite3
import sys
import threading
import time
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from agents import sqlcheck
from llm.client import LLM
from semantics import auto as auto_sem

_DATA = _ROOT / "data" / "bird"
_QUESTIONS = _DATA / "mini_dev_sqlite.jsonl"
_ARCHIVE = _DATA / "minidev.zip"
_DB_DIR = _DATA / "minidev"
_SCHEMA_CACHE = _DATA / "_schema"

# 10 题冒烟子集：11 个库各取首题，去掉题量最小的 debit_card_specializing（14 题）。
# 固定 question_id，保证任何人任何次跑的都是同一组题，便于低成本对比改动。
_MINI_IDS = (0, 49, 118, 163, 194, 240, 295, 332, 382, 468)

_SYS = ("你是 SQLite 专家。根据给定的表结构和问题，写一条只读查询。"
        '只输出 JSON：{"sql":"..."}，不要任何解释。')

_PROMPT = """数据库表结构（列出每张表的行数、各列取值、外键关系）：
{schema}

问题：{question}
{evidence}要求：
- 只写一条只读 SQLite 查询
- 列名可能含空格、括号、大小写混合，引用时必须用双引号，例如 "Free Meal Count (Ages 5-17)"
- 问题里提到的类别描述（如 Unified School District、female），先在「取值」里找对应的代码值再用
- 跨表时按外键关系连接，不要臆造关联列
- 只返回问题要求的那几列，不要附带没被问到的描述性列
- 结果列顺序按问题要求的顺序排列
- 问题没有明确要求时不要加 LIMIT"""

_SEMANTIC_PROMPT = """数据库表结构（列出每张表的行数、各列取值、外键关系）：
{schema}

{semantic}

问题：{question}
{evidence}要求：
- 只写一条只读 SQLite 查询
- 列名可能含空格、括号、大小写混合，引用时必须用双引号，例如 "Free Meal Count (Ages 5-17)"
- 列含义与取值口径段是数据库自带的人工说明，优先级高于你自己对列名的猜测
- 问「没有 / 未列出 / 未知」时，按取值口径里给出的代码值或 NULL 处理，不要凭字面猜
- 涉及比率、年龄、金额时，若口径段给出了公式（如 Excellence Rate = A / B），必须照公式算
- 跨表时按外键关系连接，不要臆造关联列
- 只返回问题要求的那几列，不要附带没被问到的描述性列
- 结果列顺序按问题要求的顺序排列
- 问题没有明确要求时不要加 LIMIT"""

_SEMANTIC_EMPTY = "（本库没有额外列含义说明，按表结构写查询）"

_PROBE_PROMPT = """数据库表结构（列出每张表的行数、各列取值、外键关系）：
{schema}

以下线索是从这个数据库里**实际检索**出来的，优先采用其中出现的值与写法：
{probe}

问题：{question}
{evidence}要求：
- 只写一条只读 SQLite 查询
- 列名可能含空格、括号、大小写混合，引用时必须用双引号
- 线索里的大小写、代码值、占位符就是库里真实存法，必须照抄，不要按问题里的写法猜
- 问「没有 / 未列出 / 未知」时，先看清线索里 NULL 与占位符各有多少，再决定用哪种
- 只返回问题要求的那几列，顺序按问题要求；没有明确要求时不要加 LIMIT"""

# 停用词：这些词在库里到处都是，检索出来只会挤占上下文
_STOP = frozenset("""
a an the and or but for with from by in on at of to as is are was were be been being
do does did doing have has had having this that these those it its they them their
what which who whom whose how when where why can could would should will shall may
might must not no nor if then than so such very more most less least many much few
each every any all some one two three first last there here about into over under
between among per via using use used want need tell me please give list show find
get please would like i'm i we you he she his her your our my me us them
""".split())

# 「没有某属性」类问题：这时候 NULL/占位符的分布比取值本身更重要
_MISSING_RE = re.compile(
    r"\b(no|without|not\s+(listed|recorded|specified|available|known)|"
    r"null|missing|unknown|unspecified|none|never|lack|lacks|lacking|"
    r"blank|empty|n/?a)\b", re.I)


# ---------- 数据准备 ----------

def ensure_unpacked() -> None:
    """解压官方库包（约 800MB，只做一次）。"""
    if _DB_DIR.exists() and any(_DB_DIR.rglob("*.sqlite")):
        return
    if not _ARCHIVE.exists():
        raise SystemExit(f"缺少数据库包：{_ARCHIVE}\n"
                         f"下载：https://hf-mirror.com/datasets/egtimer/bird-minidev-databases"
                         f"/resolve/main/minidev.zip")
    _DB_DIR.mkdir(parents=True, exist_ok=True)
    print(f"解压 {_ARCHIVE.name} …", flush=True)
    with zipfile.ZipFile(_ARCHIVE) as z:
        z.extractall(_DB_DIR)
    print("解压完成", flush=True)


def db_path(db_id: str) -> pathlib.Path:
    hits = sorted(_DB_DIR.rglob(f"{db_id}.sqlite"))
    if not hits:
        raise FileNotFoundError(f"找不到库文件：{db_id}")
    return hits[0]


def load_questions() -> list[dict]:
    return [json.loads(line) for line in _QUESTIONS.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------- 表结构与访问 ----------

def _connect(path: pathlib.Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=30)


def schema_of(db_id: str) -> str:
    """表名 + 列名 + 类型 + 取值提示 + 外键关系；结果按库缓存。

    两件事决定模型能不能猜对：
      1. 外键——库本身定义了关联关系，不给它，模型只能瞎猜哪两列能连；
      2. 值域——BIRD 的题常问「某类学校 / 某状态」，而 gold 用的是代码值
         （DOC=54 表示 Unified）。只给一个样例值时模型根本看不出映射，
         低基数列直接给全部取值，它才能自己反推出来。
    """
    cache = _SCHEMA_CACHE / f"{db_id}.txt"
    if cache.exists():
        return cache.read_text(encoding="utf-8")
    con = _connect(db_path(db_id))
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            " ORDER BY name")]
        blocks = []
        for t in tables:
            try:
                nrows = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            except sqlite3.Error:
                nrows = 0
            cols = list(con.execute(f'PRAGMA table_info("{t}")'))
            lines = [f'表 "{t}"（{len(cols)} 列，{nrows} 行）']
            for c in cols:
                name, typ = c[1], (c[2] or "").strip()
                pk = " PK" if c[5] else ""
                lines.append(f'  "{name}" {typ}{pk}{_value_hint(con, t, name, nrows)}')
            blocks.append("\n".join(lines))

        fks = []
        for t in tables:
            for r in con.execute(f'PRAGMA foreign_key_list("{t}")'):
                fks.append(f'  "{t}"."{r[3]}" = "{r[2]}"."{r[4]}"')
        text = "\n\n".join(blocks)
        if fks:
            text += "\n\n外键关系（连接用）：\n" + "\n".join(sorted(set(fks)))
    finally:
        con.close()
    _SCHEMA_CACHE.mkdir(parents=True, exist_ok=True)
    cache.write_text(text, encoding="utf-8")
    return text


def _value_hint(con: sqlite3.Connection, table: str, col: str, nrows: int) -> str:
    """低基数列给全部取值（≤8 个），中基数给一个样例，高基数（邮箱、人名、日期）不给——
    那些值对判断语义沒有帮助，只会挤占上下文。"""
    try:
        n = con.execute(f'SELECT COUNT(DISTINCT "{col}") FROM "{table}"').fetchone()[0]
        if not n:
            return ""
        if n <= 8 and nrows <= 500_000:
            vals = [r[0] for r in con.execute(
                f'SELECT DISTINCT "{col}" FROM "{table}" WHERE "{col}" IS NOT NULL LIMIT 8')]
            shown = ", ".join(str(v).replace("\n", " ")[:20] for v in vals)
            return f"  取值: {shown}"
        if n > 200:
            return f"  （{n} 种取值）"
        row = con.execute(
            f'SELECT "{col}" FROM "{table}" WHERE "{col}" IS NOT NULL LIMIT 1').fetchone()
        if row and row[0] is not None:
            return f"  例: {str(row[0]).replace(chr(10), ' ')[:24]}（{n} 种）"
    except sqlite3.Error:
        pass
    return ""


_PLACEHOLDERS = frozenset(
    {"", "-", "--", "n/a", "na", "none", "null", "nil", "unknown",
     "unspecified", "not available", "missing", "?", "-99", "0"})


_DESC_CACHE: dict[str, dict] = {}


def descriptions_of(db_id: str) -> dict:
    """库自带的人工列描述（database_description/*.csv），按库缓存。"""
    if db_id not in _DESC_CACHE:
        _DESC_CACHE[db_id] = auto_sem.load_descriptions(db_path(db_id).parent)
    return _DESC_CACHE[db_id]


def semantic_of(item: dict, db_id: str) -> str:
    return auto_sem.build_block(descriptions_of(db_id), item["question"],
                                item.get("evidence") or "")


def probe_index(db_id: str) -> dict:
    """按库缓存「可探查列」：低基数列的真实取值 + NULL/占位符频次。

    只扫一次，之后 500 题共用。只收 ≤500 种取值的列：低基数给全量，
    中等基数（如 card_games.watermark 有 161 种）也必须收——业务代码值
    往往就藏在这里。再高的基数（姓名、日期、编号）匹配没有语义价值。
    """
    cache = _SCHEMA_CACHE / f"{db_id}_probe.json"
    if cache.exists():
        try:
            return json.loads(cache.read_text(encoding="utf-8"))
        except Exception:
            pass
    con = _connect(db_path(db_id))
    cols = []
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for t in tables:
            try:
                nrows = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            except sqlite3.Error:
                continue
            if nrows == 0:
                continue
            for c in con.execute(f'PRAGMA table_info("{t}")'):
                name, typ = c[1], (c[2] or "").upper()
                try:
                    n = con.execute(
                        f'SELECT COUNT(DISTINCT "{name}") FROM "{t}"').fetchone()[0]
                except sqlite3.Error:
                    continue
                if n == 0 or n > 500:
                    continue                       # 超高基数列不进索引
                vals = []
                if "CHAR" in typ or "TEXT" in typ or "CLOB" in typ or not typ:
                    try:
                        vals = [str(r[0]).replace("\n", " ").strip()[:40]
                                for r in con.execute(
                                    f'SELECT DISTINCT "{name}" FROM "{t}" '
                                    f'WHERE "{name}" IS NOT NULL LIMIT 500')]
                    except sqlite3.Error:
                        pass
                nulls = 0
                ph = {}
                if nrows <= 200_000:               # 全表分组只在中等规模表上做
                    try:
                        for v, cnt in con.execute(
                                f'SELECT "{name}", COUNT(*) FROM "{t}" '
                                f'GROUP BY "{name}"'):
                            if v is None:
                                nulls = cnt
                            else:
                                s = str(v).strip().lower()
                                if s in _PLACEHOLDERS:
                                    ph[s] = ph.get(s, 0) + cnt
                    except sqlite3.Error:
                        pass
                if vals or nulls or ph:
                    cols.append({"t": t, "c": name, "n": n,
                                 "vals": vals, "nulls": nulls, "ph": ph})
    finally:
        con.close()
    data = {"db_id": db_id, "cols": cols}
    _SCHEMA_CACHE.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def probe_of(db_id: str, question: str, evidence: str = "",
             max_chars: int = 1700) -> str:
    """按题目关键词检索真实库值，生成可回填提示词的线索。

    严格只用「问题文本 + 库内容」，绝不接触 gold SQL 与 gold 结果——
    否则探查就变成了偷看答案。
    """
    text = f"{question} {evidence}"
    terms = []
    for raw in re.findall(r"[A-Za-z][A-Za-z'-]{2,}", text):
        w = raw.strip("'-")
        if len(w) < 4 or w.lower() in _STOP or w in terms:
            continue
        terms.append(w)
    terms = terms[:12]
    if not terms:
        return ""

    idx = probe_index(db_id)
    hits = []
    for ti, term in enumerate(terms):
        low = term.lower()
        exact, loose = [], []
        for col in idx["cols"]:
            vals = col.get("vals") or []
            name = f'"{col["t"]}"."{col["c"]}"'
            same = [v for v in vals if v.lower() == low]
            if same:
                exact.append(f"{name} → {', '.join(repr(v) for v in same[:3])}")
                continue
            # 子串匹配最容易制造噪声（"line" 命中一长串邮箱/乱码），
            # 只保留长度接近关键词、且不像邮箱/网址的值
            inside = [v for v in vals
                      if low in v.lower() and "@" not in v and "http" not in v.lower()
                      and len(low) >= 5 and len(v) <= 2 * len(low) + 5]
            if inside:
                loose.append((len(inside),
                              f"{name} → {', '.join(repr(v) for v in inside[:3])}"))
        # 完全匹配（含大小写差异）远比子串匹配可信：后者常命中无关长文本
        chosen = [f"完全匹配 {s}" for s in exact[:3]]
        loose.sort(key=lambda x: -x[0])
        chosen += [s for _, s in loose[:max(0, 3 - len(chosen))]]
        if chosen:
            hits.append((ti, f'  · 问题里的 "{term}"：' + "；".join(chosen)))

    if _MISSING_RE.search(text):                   # 缺失语义题：额外给 NULL/占位分布
        lines = []
        for col in idx["cols"]:
            nulls, ph = col.get("nulls", 0), col.get("ph") or {}
            if nulls or ph:
                parts = []
                if nulls:
                    parts.append(f"NULL {nulls} 行")
                for k, v in sorted(ph.items(), key=lambda kv: -kv[1])[:2]:
                    parts.append(f'"{k}" {v} 行')
                lines.append(f'    "{col["t"]}"."{col["c"]}"：' + "，".join(parts))
            if len(lines) >= 8:
                break
        if lines:
            hits.append((99, "  · 题目问到「没有/未知」时，库里缺失值的真实分布：\n"
                         + "\n".join(lines)))

    if not hits:
        return ""
    hits.sort(key=lambda x: x[0])
    out = "\n".join(h[1] for h in hits)
    if len(out) > max_chars:                       # 宁可截断线索，也不要挤爆上下文
        out = out[:max_chars].rsplit("\n", 1)[0] + "\n  …（线索已截断）"
    return out


def run_sql(path: pathlib.Path, sql: str, cap: int = 5000,
            timeout: float = 20.0) -> tuple[bool, list, str | None]:
    """执行查询；超时用 progress handler 中断。

    没有超时保护时，一条误写的大表连接会让整个并发队列停在那里——
    评测跑不完，且失败原因会被记成「卡住」而不是「答错」。
    """
    con = _connect(path)
    deadline = time.time() + timeout

    def _guard():
        return 1 if time.time() > deadline else 0

    con.set_progress_handler(_guard, 20000)      # 每 2 万条虚拟机指令检查一次
    try:
        cur = con.execute(sql)
        rows = cur.fetchmany(cap)
        return True, [tuple(r) for r in rows], None
    except sqlite3.OperationalError as e:
        why = "timeout" if "interrupt" in str(e).lower() else str(e)
        return False, [], why
    except sqlite3.Error as e:
        return False, [], str(e)
    except Exception as e:                       # 非法语句等
        return False, [], f"{type(e).__name__}: {e}"
    finally:
        con.close()


# ---------- 结果等价判定 ----------

def _close(x, y) -> bool:
    if x == y:
        return True
    if x is None or y is None:
        return False
    try:
        fx, fy = float(x), float(y)
    except (TypeError, ValueError):
        return str(x).strip() == str(y).strip()
    if fx != fx or fy != fy:                     # NaN
        return False
    return abs(fx - fy) <= max(1e-6, 1e-4 * max(abs(fx), abs(fy)))


def same_result(gold: list, pred: list) -> bool:
    """结果集等价：行数相同、逐行可配对上（顺序无关）、单元格数值容差比较。"""
    if len(gold) != len(pred):
        return False
    if not gold:
        return True
    if any(len(g) != len(p) for g, p in zip(gold, pred)):
        return False
    if len(gold) > 2000:                         # 大结果集：排序后逐行比，避免 O(n²)
        def key(r):
            return tuple(str(v) for v in r)
        return all(all(_close(a, b) for a, b in zip(g, p))
                   for g, p in zip(sorted(gold, key=key), sorted(pred, key=key)))
    used = [False] * len(gold)
    for p in pred:
        for i, g in enumerate(gold):
            if not used[i] and all(_close(a, b) for a, b in zip(g, p)):
                used[i] = True
                break
        else:
            return False
    return True


# ---------- 单题流程 ----------

def _extract_sql(text: str | None) -> str:
    if not text:
        return ""
    s = text.strip()
    if s.startswith("```"):
        s = s.split("```")[1] if "```" in s[3:] else s.strip("`")
        s = s.split("\n", 1)[-1] if s.lstrip().lower().startswith("sql") is False else s
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return str(obj.get("sql") or "").strip().rstrip(";")
    except Exception:
        pass
    i, j = s.find("{"), s.rfind("}")
    if i >= 0 and j > i:
        try:
            obj = json.loads(s[i:j + 1])
            if isinstance(obj, dict):
                return str(obj.get("sql") or "").strip().rstrip(";")
        except Exception:
            pass
    m = s.lower().find("select")
    return s[m:].strip().rstrip(";") if m >= 0 else ""


def solve(item: dict, llm: LLM, schema: str, path: pathlib.Path,
          mode: str, use_gold: bool = False,
          timeout: float = 20.0) -> tuple[bool, str, str]:
    """返回 (是否与 gold 等价, 失败归因, 实际使用的 SQL)。

    use_gold=True 时不调模型，直接把标注 SQL 当预测跑一遍：
    用来验证评测管道本身（提取/校验/执行/比对）没有 bug——
    如果 gold 自己都过不了，说明问题在管道而不在模型。
    gold 自检用更宽的超时：管道自检不该被并发争抢误伤（实测 8 并发下
    3 条重查询会撞 20s 墙，单独跑只需 6~15s）。
    """
    sql = item["SQL"] if use_gold else ""
    user = ""
    if not use_gold:
        q, ev = item["question"], (item.get("evidence") or "").strip()
        if mode in ("semantic", "semantic_empty"):
            # semantic_empty 用完全相同的模板、只把语义块换成占位文本，
            # 这样两者之差才是「语义块」本身的净贡献，不含措辞波动。
            sem = (semantic_of(item, item["db_id"]) or _SEMANTIC_EMPTY
                   if mode == "semantic" else _SEMANTIC_EMPTY)
            user = _SEMANTIC_PROMPT.format(
                schema=schema, semantic=sem, question=q,
                evidence=f"业务定义：{ev}\n" if ev else "")
        elif mode in ("probe", "probe_empty"):
            # probe_empty 是消融对照：提示词措辞完全相同，只是不注入线索。
            # 用来分离「线索带来的收益」与「改提示词本身带来的波动」。
            probe = probe_of(item["db_id"], q, ev) if mode == "probe" else ""
            user = _PROBE_PROMPT.format(
                schema=schema,
                probe=probe or "（未检索到相关线索，按表结构写查询）",
                question=q, evidence=f"业务定义：{ev}\n" if ev else "")
        else:
            user = _PROMPT.format(schema=schema, question=q,
                                  evidence=f"业务定义：{ev}\n" if ev else "")
        sql = _extract_sql(llm.chat(_SYS, user, temperature=0.0))
    if not sql:
        return False, "no_sql", ""

    issues = [i for i in sqlcheck.precheck(sql, db_path=path) if i.get("block")]
    if issues and mode == "repair":
        fix = (f"{user}\n\n刚才写的 SQL：\n{sql}\n\n执行时报错：{issues[0]['detail']}\n"
               "按报错修正后重新给出完整 SQL。")
        sql = _extract_sql(llm.chat(_SYS, fix, temperature=0.0))
        if not sql:
            return False, "repair_no_sql", ""
        issues = [i for i in sqlcheck.precheck(sql, db_path=path) if i.get("block")]
    if issues:
        return False, "compile_error", sql

    ok, rows, err = run_sql(path, sql, timeout=timeout)
    if not ok and mode == "repair":
        fix = (f"{user}\n\n刚才写的 SQL：\n{sql}\n\n执行时报错：{err}\n"
               "按报错修正后重新给出完整 SQL。")
        sql = _extract_sql(llm.chat(_SYS, fix, temperature=0.0))
        ok, rows, err = run_sql(path, sql) if sql else (False, [], "no_sql")
    if not ok:
        return False, "exec_error", sql

    gok, gold_rows, _ = run_sql(path, item["SQL"], timeout=timeout)
    if not gok:
        return False, "gold_error", sql
    return ((True, "ok", sql) if same_result(gold_rows, rows)
            else (False, "mismatch", sql))


_VERIFY_SYS = ("你是 SQL 结果验证器。根据问题、数据库口径说明、以及各候选 SQL 的"
               "实际执行结果，选出最可能正确的一条。只输出 JSON：{\"choice\": 1}，不要解释。")
_VERIFY_TMPL = """问题：{question}
{evidence}
数据库口径说明（节选）：
{semantic}

以下是 {n} 条候选 SQL 及其在真实库上的执行结果，请判断哪条真正回答了问题：
{cands}

判断要点：
- 结果的行数、列名、取值是否符合问题所问（要单值却返回多行、问 A 却返回 B，都不对）
- 结果为空、全是 NULL、量级明显异常，通常是过滤条件或关联写错
- 口径说明里的代码值、比率公式、枚举含义是否被正确采用
- 不要只看 SQL 写得漂不漂亮，以执行结果为准

只输出 JSON：{{"choice": 编号}}"""


def _result_brief(rows: list, cap: int = 3) -> str:
    if not rows:
        return "（空结果）"
    out = []
    for r in rows[:cap]:
        out.append("(" + ", ".join(str(v).replace("\n", " ")[:48] for v in r) + ")")
    return f"{len(rows)} 行；前 {min(cap, len(rows))} 行: " + " ".join(out)


def solve_verified(item: dict, llm: LLM, schema: str,
                   path: pathlib.Path) -> tuple[bool, str, str, bool, bool]:
    """语义块 + 多候选 + LLM 验证器选择。

    一次运行同时产出三个可比数字：oracle（候选里有没有对的）、
    多数投票（无验证器时选谁）、验证器（模型看结果后选谁）。
    返回 (验证器是否等价, 归因, SQL, oracle, majority_ok)。
    """
    q, ev = item["question"], (item.get("evidence") or "").strip()
    sem = semantic_of(item, item["db_id"]) or _SEMANTIC_EMPTY
    user = _SEMANTIC_PROMPT.format(
        schema=schema, semantic=sem, question=q,
        evidence=f"业务定义：{ev}\n" if ev else "")

    cands: list[tuple[str, list]] = []
    for temp in (0.0, 0.7, 0.7, 0.9):
        sql = _extract_sql(llm.chat(_SYS, user, temperature=temp))
        if not sql:
            continue
        if any(i.get("block") for i in sqlcheck.precheck(sql, db_path=path)):
            continue
        ok, rows, _ = run_sql(path, sql)
        if ok:
            cands.append((sql, rows))

    gok, gold, _ = run_sql(path, item["SQL"])
    if not gok:
        return False, "gold_error", "", False, False
    oracle = any(same_result(gold, rows) for _, rows in cands)
    if not cands:
        return False, "no_candidate", "", oracle, False

    # 多数投票：按执行结果聚类，与 solve_vote 同一套规则
    clusters: list[tuple[list, list[tuple[str, list]]]] = []
    for sql, rows in cands:
        for cl in clusters:
            if same_result(cl[0], rows):
                cl[1].append((sql, rows))
                break
        else:
            clusters.append((rows, [(sql, rows)]))
    majority = max(clusters, key=lambda c: len(c[1]))[1][0]
    majority_ok = same_result(gold, majority[1])

    # 验证器：只给候选自己的结果，绝不接触 gold
    lines = []
    for i, (sql, rows) in enumerate(cands, 1):
        lines.append(f"[{i}] SQL: {sql[:400]}\n    结果: {_result_brief(rows)}")
    vuser = _VERIFY_TMPL.format(question=q,
                                evidence=f"业务定义：{ev}" if ev else "",
                                semantic=sem[:1200], n=len(cands),
                                cands="\n\n".join(lines))
    try:
        txt = llm.chat(_VERIFY_SYS, vuser, temperature=0.0)
        obj = json.loads(txt.strip().split("```")[0]) if txt else {}
        idx = int(obj.get("choice", 0)) if isinstance(obj, dict) else 0
    except Exception:
        idx = 0
    if not (1 <= idx <= len(cands)):
        idx = cands.index(majority) + 1       # 验证器答非所问 → 退回多数投票
        why = "verify_fallback"
    else:
        why = "mismatch"                      # 选了但选错，别再标成 ok
    chosen_sql, chosen_rows = cands[idx - 1]
    ok = same_result(gold, chosen_rows)
    return ok, "ok" if ok else why, chosen_sql, oracle, majority_ok


def solve_vote(item: dict, llm: LLM, schema: str, path: pathlib.Path) -> tuple[bool, str, str, bool]:
    """自一致性投票：3 条候选按执行结果聚类，取最大簇。

    第一条用 temperature=0，与基线完全同条件；后两条用 0.7 提供多样性——
    全用 0 会返回三条一样的 SQL，投票就失去意义。
    返回 (是否等价, 归因, 选中的SQL, 任一候选命中即真的 oracle)。
    """
    q, ev = item["question"], (item.get("evidence") or "").strip()
    user = _PROMPT.format(schema=schema, question=q,
                          evidence=f"业务定义：{ev}\n" if ev else "")
    candidates = []
    for temp in (0.0, 0.7, 0.7):
        sql = _extract_sql(llm.chat(_SYS, user, temperature=temp))
        if not sql:
            continue
        if any(i.get("block") for i in sqlcheck.precheck(sql, db_path=path)):
            continue
        ok, rows, _ = run_sql(path, sql)
        if ok:
            candidates.append((sql, rows))

    gok, gold_rows, _ = run_sql(path, item["SQL"])
    if not gok:
        return False, "gold_error", "", False
    oracle = any(same_result(gold_rows, rows) for _, rows in candidates)
    if not candidates:
        return False, "no_candidate", "", oracle

    clusters: list[tuple[list, list[tuple[str, list]]]] = []
    for sql, rows in candidates:
        for cl in clusters:
            if same_result(cl[0], rows):
                cl[1].append((sql, rows))
                break
        else:
            clusters.append((rows, [(sql, rows)]))
    best = max(clusters, key=lambda c: len(c[1]))   # 平局取最早出现的（即 temp=0 那条）
    chosen_sql, chosen_rows = best[1][0]
    ok = same_result(gold_rows, chosen_rows)
    return ok, "ok" if ok else "vote_wrong", chosen_sql, oracle


# ---------- 主流程 ----------

def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    mode = ("verify" if "--verify" in argv else
            "vote" if "--vote" in argv else
            "semantic" if "--semantic" in argv else
            "semantic_empty" if "--semantic-empty" in argv else
            "repair" if "--repair" in argv else
            "probe" if "--probe" in argv else
            "probe_empty" if "--probe-empty" in argv else "once")
    workers = 8
    if "--workers" in argv:
        workers = max(1, int(argv[argv.index("--workers") + 1]))
    limit = None
    if "--limit" in argv:
        limit = int(argv[argv.index("--limit") + 1])
    only_db = argv[argv.index("--db") + 1] if "--db" in argv else None

    ensure_unpacked()
    items = load_questions()
    if only_db:
        items = [i for i in items if i["db_id"] == only_db]
    if "--mini" in argv:
        mini = set(_MINI_IDS)
        items = [i for i in items if i["question_id"] in mini]
    if limit:
        items = items[:limit]

    llm = LLM()
    use_gold = "--gold" in argv
    if not use_gold and not llm.online:
        print("未配置 LLM_API_KEY，无法评测（或加 --gold 只验评测管道）。")
        return 2

    schemas = {db: schema_of(db) for db in {i["db_id"] for i in items}}
    paths = {db: db_path(db) for db in schemas}
    tag = "mini-" if "--mini" in argv else ""
    print(f"BIRD Mini-Dev  {len(items)} 题 / {len(schemas)} 个库 / 模式 {tag}{mode} / 并发 {workers}",
          flush=True)

    lock = threading.Lock()
    done = [0]
    passed_n = [0]
    results: list[dict] = []
    t0 = time.time()

    def task(it: dict) -> dict:
        oracle = majority_ok = False
        try:
            if mode == "verify":
                ok, why, sql, oracle, majority_ok = solve_verified(
                    it, llm, schemas[it["db_id"]], paths[it["db_id"]])
            elif mode == "vote":
                ok, why, sql, oracle = solve_vote(
                    it, llm, schemas[it["db_id"]], paths[it["db_id"]])
            else:
                ok, why, sql = solve(it, llm, schemas[it["db_id"]],
                                     paths[it["db_id"]], mode, use_gold=use_gold,
                                     timeout=90.0 if use_gold else 20.0)
        except Exception as e:
            ok, why, sql = False, f"crash:{type(e).__name__}", ""
        with lock:
            done[0] += 1
            passed_n[0] += bool(ok)
            if done[0] % 20 == 0 or done[0] == len(items):
                print(f"  {done[0]}/{len(items)}  用时 {time.time() - t0:.0f}s  "
                      f"已通过 {passed_n[0]}", flush=True)
        out = {**it, "ok": ok, "why": why, "pred": sql}
        if mode in ("vote", "verify"):
            out["oracle"] = oracle
        if mode == "verify":
            out["majority_ok"] = majority_ok
        return out

    with ThreadPoolExecutor(max_workers=workers) as ex:
        results = list(ex.map(task, items))

    total = len(results)
    passed = sum(1 for r in results if r["ok"])
    print(f"\n执行准确率 EX：{passed}/{total} = {passed / total * 100:.1f}%")
    if mode in ("vote", "verify"):
        oracle = sum(1 for r in results if r.get("oracle"))
        print(f"候选集 oracle（任一候选答对）：{oracle}/{total} = {oracle / total * 100:.1f}%")
    if mode == "verify":
        maj = sum(1 for r in results if r.get("majority_ok"))
        print(f"同批候选的多数投票：{maj}/{total} = {maj / total * 100:.1f}%")

    why = Counter(r["why"] for r in results if not r["ok"])
    if why:
        print("\n失败归因：")
        for k, v in why.most_common():
            print(f"  {k:16s} {v}")

    print("\n按库：")
    by_db = defaultdict(lambda: [0, 0])
    for r in results:
        by_db[r["db_id"]][1] += 1
        by_db[r["db_id"]][0] += bool(r["ok"])
    for db, (p, n) in sorted(by_db.items(), key=lambda kv: -kv[1][1]):
        print(f"  {db:26s} {p:3d}/{n:3d}  {p / n * 100:5.1f}%")

    print("\n按难度：")
    by_diff = defaultdict(lambda: [0, 0])
    for r in results:
        by_diff[r["difficulty"]][1] += 1
        by_diff[r["difficulty"]][0] += bool(r["ok"])
    for d, (p, n) in by_diff.items():
        print(f"  {d:12s} {p:3d}/{n:3d}  {p / n * 100:5.1f}%")

    stem = f"bird_{'gold' if use_gold else mode}"
    if "--mini" in argv:
        stem += "_mini"                     # 冒烟产物不覆盖全量工件
    out = _ROOT / "reports" / f"{stem}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"mode": mode, "ex": passed / total,
                               "n": total, "results": results},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n明细已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
