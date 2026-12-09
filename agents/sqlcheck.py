# SQL 静态校验：执行前拦住结构性错误，省一次模型往返。
#
# 生产系统的标准做法是 AST 级解析（sqlglot / sqlfluff）。本项目用 SQLite 自身的
# EXPLAIN 做等价 dry-run——**编译语句但不执行**，零依赖，能抓语法、表名、列名错。
#
# EXPLAIN 看不出的「能跑但结果爆炸」类问题，用连接条件检查补：
# 隐式笛卡尔积（FROM a, b 且无 join/连接条件）会让结果集按行数相乘。
import re
import sqlite3

import config

# 隐式笛卡尔积：FROM 里逗号列出多表却没有任何 JOIN
_FROM_CLAUSE = re.compile(r"\bfrom\b(.*?)(?:\bwhere\b|\bgroup\b|\bhaving\b|\border\b|\blimit\b|$)",
                          re.I | re.S)
_JOIN = re.compile(r"\bjoin\b", re.I)


def precheck(sql: str) -> list:
    """执行前检查；返回问题列表 [{code, detail, hint, block}]，空表示通过。

    block=True 的问题执行必然失败或结果不可用，调用方应直接返回错误；
    block=False 只是提示，不影响执行。
    """
    issues = []
    err = compile_error(sql)
    if err:
        issues.append({"code": "compile_error", "detail": err,
                       "hint": "按报错修正表名/列名/语法后再执行", "block": True})
        return issues                      # 编译都过不了，后续结构检查没有意义

    if _cartesian(sql):
        issues.append({"code": "cartesian_join",
                       "detail": "多表查询缺少连接条件，会产生笛卡尔积",
                       "hint": "用 JOIN ... ON 或等值条件关联表，避免行数相乘", "block": True})
    return issues


def compile_error(sql: str) -> str | None:
    """用后端 EXPLAIN 编译语句（不执行），返回错误信息或 None。

    仅 SQLite 后端生效：PostgreSQL 的 EXPLAIN 需要另起连接且计划格式不同，
    在 PG 模式下退回只做结构检查（不引入方言分支）。
    """
    if not _sqlite_backend():
        return None
    try:
        path = config.analytics_path()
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
    """FROM 子句里逗号列出多张表、且整条语句没有 JOIN，判定为隐式笛卡尔积。"""
    m = _FROM_CLAUSE.search(sql)
    if not m:
        return False
    from_part = m.group(1)
    if _JOIN.search(sql):
        return False
    tables = [t for t in re.split(r",", from_part) if t.strip()]
    return len(tables) > 1


def _sqlite_backend() -> bool:
    try:
        from enterprise.settings import load_settings
        return load_settings().analytics_backend != "postgres"
    except Exception:
        return True
