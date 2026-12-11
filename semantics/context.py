# 语义层统一入口：按当前数据集自动选择口径来源。
#
# 之前主链路无论什么库都注入 metrics.json 里的零售口径——用户上传 CSV 后
# 明明没有 orders 表，提示词里却写着「营收 = SUM(orders.amount)」，是错的。
# 这里按库结构自动分流：
#
#   内置零售库（4 张内置表齐全） → metrics.json，行为与改造前完全一致
#   外部库 / 上传数据集
#     ├─ 有 database_description/ → 人工列含义与代码值（BIRD 这类）
#     └─ 没有                     → 从 SQLite 自动抽值域、外键、行数
#
# 断言用的 truth_context 也在这里分流：只有内置零售库才有「总营收」这类
# 业务真值，其它库返回空基准，verify 会自动跳过守恒校验，不至于误报。
import pathlib
import sqlite3

from semantics import auto
from semantics import loader as metrics

_BUILTIN_TABLES = {"orders", "order_items", "customers", "products"}


def _tables(db_path: pathlib.Path) -> set[str]:
    try:
        con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        try:
            return {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        finally:
            con.close()
    except sqlite3.Error:
        return set()


def is_builtin(db_path: pathlib.Path) -> bool:
    return _BUILTIN_TABLES <= _tables(db_path)


def visible_tables(db_path: pathlib.Path, tenant_id: str = "demo") -> set[str]:
    """只暴露本租户可见的表，避免把别的租户的列名/值域喂进提示词。

    直接复用 tools.db 的租户白名单：可见性规则只应存在一份，否则语义层
    另写一套判断就会和 SQL 执行层的 authorizer 产生分歧，形成信息泄露。
    """
    try:
        from tools import db
        return db._allowed_tables(tenant_id, db_path)
    except Exception:
        # db 层不可用时的保守兜底：只放行不含租户分隔符的普通表
        return {n for n in _tables(db_path) if "__" not in n}


def semantic_text(question: str, db_path: pathlib.Path, tenant_id: str = "demo",
                  span=None, evidence: str = "",
                  max_chars: int = 2600) -> tuple[str, str]:
    """返回 (口径块, 来源标识)。内置库走原路径，外部库自动生成。"""
    if is_builtin(db_path):
        return metrics.prompt_block(span), "builtin:metrics.json"

    desc = auto.load_descriptions(db_path.parent)
    if desc:
        block = auto.build_block(desc, question, evidence, max_chars=max_chars)
        if block:
            return block, "auto:database_description"

    vt = visible_tables(db_path, tenant_id)
    values = auto.auto_values(db_path, tables=vt)
    if values:
        return ("【本库自动抽取的表结构与取值（无人工口径，按列名与值域判断）】\n"
                + values[:max_chars]), "auto:sqlite_values"
    return "", "none"


def truth_context(tenant_id: str, db_path: pathlib.Path) -> dict:
    """业务真值基准只对内置零售模型有意义。"""
    if is_builtin(db_path):
        return metrics.truth_context(tenant_id)
    return {"total_revenue": 0.0, "total_count": 0, "span": (0, "", "")}
