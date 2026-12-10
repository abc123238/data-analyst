# SQL 静态校验：执行前拦住结构性错误，省一次模型往返。
#
# 生产系统的标准做法是 AST 级解析（sqlglot / sqlfluff）。本项目用 SQLite 自身的
# EXPLAIN 做等价 dry-run——**编译语句但不执行**，零依赖，能抓语法、表名、列名错。
#
# EXPLAIN 看不出的「能跑但结果爆炸」类问题，用连接条件检查补：
# 隐式笛卡尔积（FROM a, b 且无 join/连接条件）会让结果集按行数相乘。
#
# 但这只能提示、不能阻断：静态文本无法知道表有多大，
# 「单行 CTE 与事实表逗号并列」是真实基准里的合法广播写法（BIRD Mini-Dev 有实例）。
# 误拦一条正确答案，比放过一条可疑查询更伤可用性。
import pathlib
import re
import sqlite3

import config

# 隐式笛卡尔积：同一个 FROM 子句里逗号列出多表却没有任何连接条件。
# 不能用「from 到下一个 where」这种粗略切片：CTE、子查询里还有 FROM，
# 一刀切下去会把 SELECT 列表的逗号当成表分隔符（真实误报来源）。
_CLAUSE_END = re.compile(
    r"\b(where|group|having|order|limit|union|except|intersect)\b|\)", re.I)
# 跨表等值条件：a.col = b.col（老式逗号连接靠它表达关联，不能当笛卡尔积）
_CROSS_EQ = re.compile(r"\b([A-Za-z_]\w*)\.\w+\s*=\s*([A-Za-z_]\w*)\.\w+")


def precheck(sql: str, db_path=None) -> list:
    """执行前检查；返回问题列表 [{code, detail, hint, block}]，空表示通过。

    block=True 的问题执行必然失败或结果不可用，调用方应直接返回错误；
    block=False 只是提示，不影响执行。
    db_path：编译校验针对的库；默认当前分析库（外部基准评测需要指向别的库）。
    """
    issues = []
    err = compile_error(sql, db_path)
    if err:
        issues.append({"code": "compile_error", "detail": err,
                       "hint": "按报错修正表名/列名/语法后再执行", "block": True})
        return issues                      # 编译都过不了，后续结构检查没有意义

    if _cartesian(sql):
        issues.append({"code": "cartesian_join",
                       "detail": "多表查询缺少连接条件，可能产生笛卡尔积",
                       "hint": "确认是否有意为之；若是关联查询，补 JOIN ... ON 或等值条件",
                       "block": False})
    return issues


def compile_error(sql: str, db_path=None) -> str | None:
    """用后端 EXPLAIN 编译语句（不执行），返回错误信息或 None。

    仅 SQLite 后端生效：PostgreSQL 的 EXPLAIN 需要另起连接且计划格式不同，
    在 PG 模式下退回只做结构检查（不引入方言分支）。
    """
    if not _sqlite_backend():
        return None
    try:
        path = pathlib.Path(db_path) if db_path else config.analytics_path()
        uri = f"file:{path.as_posix()}?mode=ro"
        con = sqlite3.connect(uri, uri=True)
        try:
            con.execute("EXPLAIN " + sql)
            return None
        finally:
            con.close()
    except sqlite3.Error as e:
        return str(e)
    except OSError as e:
        return f"无法打开分析库：{e}"


def _cartesian(sql: str) -> bool:
    """逐个子句判断：某个 FROM 里逗号列出多表、且没有任何连接条件，即为隐式笛卡尔积。

    两个不拦的例外，都是真实基准里出现过的合法写法：
      - 老式逗号连接 `FROM a, b WHERE a.id = b.id`：有跨表等值条件，是显式关联；
      - `CROSS JOIN`：显式笛卡尔积，常用于把单行 CTE 广播到每一行，不能当错误。
    真正危险的是「逗号列了多表却忘了写条件」，它在执行时会静默放大行数。
    """
    for m in re.finditer(r"\bfrom\b", sql, re.I):
        start = m.end()
        nxt = _CLAUSE_END.search(sql, start)
        seg = sql[start:nxt.start() if nxt else len(sql)]
        if "(" in seg or re.search(r"\bselect\b", seg, re.I):
            continue                       # 切到了子查询内部，这段不是完整 FROM 子句
        tables = [t for t in seg.split(",") if t.strip()]
        if len(tables) > 1 and not _has_cross_eq(sql, seg):
            return True
    return False


def _has_cross_eq(sql: str, from_part: str) -> bool:
    """WHERE/ON 里存在 `别名a.列 = 别名b.列` 且 a≠b，即为跨表连接条件。"""
    names = set()
    for t in re.split(r",", from_part):
        parts = t.strip().split()
        if not parts:
            continue
        names.add(parts[0].strip('"`[]'))
        rest = [p for p in parts[1:] if p.lower() not in ("on", "where", "as")]
        if rest:
            names.add(rest[0].strip('"`[]'))
    for a, b in _CROSS_EQ.findall(sql):
        if a != b and a in names and b in names:
            return True
    return False


def _sqlite_backend() -> bool:
    try:
        from enterprise.settings import load_settings
        return load_settings().analytics_backend != "postgres"
    except Exception:
        return True
