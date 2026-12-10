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
#   python -m eval.bird_bench --limit 20                  # 冒烟
#   python -m eval.bird_bench --all --workers 8           # 全量
#   python -m eval.bird_bench --all --mode repair         # 编译失败时定向重试
import json
import pathlib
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

_DATA = _ROOT / "data" / "bird"
_QUESTIONS = _DATA / "mini_dev_sqlite.jsonl"
_ARCHIVE = _DATA / "minidev.zip"
_DB_DIR = _DATA / "minidev"
_SCHEMA_CACHE = _DATA / "_schema"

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
        key = lambda r: tuple(str(v) for v in r)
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
          mode: str, use_gold: bool = False) -> tuple[bool, str, str]:
    """返回 (是否与 gold 等价, 失败归因, 实际使用的 SQL)。

    use_gold=True 时不调模型，直接把标注 SQL 当预测跑一遍：
    用来验证评测管道本身（提取/校验/执行/比对）没有 bug——
    如果 gold 自己都过不了，说明问题在管道而不在模型。
    """
    sql = item["SQL"] if use_gold else ""
    user = ""
    if not use_gold:
        q, ev = item["question"], (item.get("evidence") or "").strip()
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

    ok, rows, err = run_sql(path, sql)
    if not ok and mode == "repair":
        fix = (f"{user}\n\n刚才写的 SQL：\n{sql}\n\n执行时报错：{err}\n"
               "按报错修正后重新给出完整 SQL。")
        sql = _extract_sql(llm.chat(_SYS, fix, temperature=0.0))
        ok, rows, err = run_sql(path, sql) if sql else (False, [], "no_sql")
    if not ok:
        return False, "exec_error", sql

    gok, gold_rows, _ = run_sql(path, item["SQL"])
    if not gok:
        return False, "gold_error", sql
    return ((True, "ok", sql) if same_result(gold_rows, rows)
            else (False, "mismatch", sql))


# ---------- 主流程 ----------

def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    mode = "repair" if "--repair" in argv else "once"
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
    if limit:
        items = items[:limit]

    llm = LLM()
    use_gold = "--gold" in argv
    if not use_gold and not llm.online:
        print("未配置 LLM_API_KEY，无法评测（或加 --gold 只验评测管道）。")
        return 2

    schemas = {db: schema_of(db) for db in {i["db_id"] for i in items}}
    paths = {db: db_path(db) for db in schemas}
    print(f"BIRD Mini-Dev  {len(items)} 题 / {len(schemas)} 个库 / 模式 {mode} / 并发 {workers}",
          flush=True)

    lock = threading.Lock()
    done = [0]
    passed_n = [0]
    results: list[dict] = []
    t0 = time.time()

    def task(it: dict) -> dict:
        try:
            ok, why, sql = solve(it, llm, schemas[it["db_id"]], paths[it["db_id"]],
                                 mode, use_gold=use_gold)
        except Exception as e:
            ok, why, sql = False, f"crash:{type(e).__name__}", ""
        with lock:
            done[0] += 1
            passed_n[0] += bool(ok)
            if done[0] % 20 == 0 or done[0] == len(items):
                print(f"  {done[0]}/{len(items)}  用时 {time.time() - t0:.0f}s  "
                      f"已通过 {passed_n[0]}", flush=True)
        return {**it, "ok": ok, "why": why, "pred": sql}

    with ThreadPoolExecutor(max_workers=workers) as ex:
        results = list(ex.map(task, items))

    total = len(results)
    passed = sum(1 for r in results if r["ok"])
    print(f"\n执行准确率 EX：{passed}/{total} = {passed / total * 100:.1f}%")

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

    out = _ROOT / "reports" / f"bird_{'gold' if use_gold else mode}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"mode": mode, "ex": passed / total,
                               "n": total, "results": results},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n明细已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
