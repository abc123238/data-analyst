# 数据库工具：只读查询 + SQL 风险分级（危险语句一律拒绝，配合 HITL 前置确认）。
# 路径动态取 config.analytics_path()（selftest 会 monkeypatch config.DATA）。
# 双层防护：① classify 做「字符串/注释感知」的词法判断（给模型友好报错，避免误杀）；
#           ② sqlite3 authorizer 在连接层硬拒绝写操作（词法漏判也写不进去）。
import re
import sqlite3

import config

_READONLY = ("select", "with")
# 先去掉字符串常量、带引号标识符与注释，再判断关键字：
#   SELECT replace(name,'a','b')、status='deleted'、列名 created_at 都不再被误杀
_STRIP = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]|--[^\n]*|/\*.*?\*/",
                    re.S)
_DANGEROUS = re.compile(
    r"\b(insert|update|delete|drop|alter|attach|detach|pragma|create|vacuum|truncate)\b"
    r"|\breplace\s+into\b")
_INTERNAL = re.compile(r"^(sqlite_|data__|dataset_versions$)")
_BUILTINS = {"customers", "products", "orders", "order_items"}
_SAFE_TENANT = re.compile(r"^[A-Za-z0-9_-]{1,63}$")

_DENY_ACTIONS = {
    sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
    sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_CREATE_TABLE,
    sqlite3.SQLITE_CREATE_TEMP_INDEX, sqlite3.SQLITE_CREATE_TEMP_TABLE,
    sqlite3.SQLITE_CREATE_TEMP_TRIGGER, sqlite3.SQLITE_CREATE_TEMP_VIEW,
    sqlite3.SQLITE_CREATE_TRIGGER, sqlite3.SQLITE_CREATE_VIEW,
    sqlite3.SQLITE_DROP_INDEX, sqlite3.SQLITE_DROP_TABLE, sqlite3.SQLITE_DROP_TEMP_INDEX,
    sqlite3.SQLITE_DROP_TEMP_TABLE, sqlite3.SQLITE_DROP_TEMP_TRIGGER,
    sqlite3.SQLITE_DROP_TEMP_VIEW, sqlite3.SQLITE_DROP_TRIGGER, sqlite3.SQLITE_DROP_VIEW,
    sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH,
    sqlite3.SQLITE_PRAGMA, sqlite3.SQLITE_REINDEX,
}


def _authorizer(action, arg1, arg2, dbname, trigger):
    """连接级兜底：即使词法检查被绕过，写操作也会在这里被拒绝。"""
    return sqlite3.SQLITE_DENY if action in _DENY_ACTIONS else sqlite3.SQLITE_OK


def _tenant(tenant_id: str) -> str:
    t = (tenant_id or "demo").strip()
    if not _SAFE_TENANT.match(t):
        raise ValueError(f"非法租户标识：{tenant_id}")
    return t


def _allowed_tables(tenant_id: str, db_path=None) -> set[str]:
    """当前租户可读的表/视图：内置表 + 本租户逻辑视图（demo 含旧表）。

    db_path 供语义层复用同一份白名单（避免两处各写一份可见性规则导致越权），
    默认仍取内置库，query() 的行为不变。
    """
    tenant = _tenant(tenant_id)
    path = db_path or config.analytics_path()
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')")]
    finally:
        con.close()
    return set(_BUILTINS) | {n for n in names if _visible(n, tenant)}


def _tenant_authorizer(tenant: str, allowed: set[str]):
    """表级 authorizer：拒绝系统表、物理表、其它租户视图；本租户视图的底层物化表放行。"""
    materialized = f"data__{tenant}__"

    def auth(action, arg1, arg2, dbname, trigger):
        if action in _DENY_ACTIONS:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_READ:
            if arg1 in allowed or (arg1 and arg1.startswith(materialized)):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    return auth


def classify(sql: str) -> str:
    """把 SQL 分成 safe / dangerous，供 HITL 与沙箱裁决。"""
    s = _STRIP.sub(" ", sql).strip().lower()
    if not s.startswith(_READONLY) or _DANGEROUS.search(s):
        return "dangerous"
    return "safe"


def query(sql: str, params=(), limit: int = 500, tenant_id: str = "demo") -> dict:
    """只读执行查询：只读连接 + 写拦截 + 表级租户隔离 + 行数上限。"""
    if classify(sql) != "safe":
        raise PermissionError(f"仅允许只读查询：{sql[:60]}")
    tenant = _tenant(tenant_id)
    allowed = _allowed_tables(tenant)
    uri = f"file:{config.analytics_path().as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    con.set_authorizer(_tenant_authorizer(tenant, allowed))
    try:
        cur = con.execute(sql, params)
        cols = [d[0] for d in (cur.description or [])]
        rows = [dict(r) for r in cur.fetchmany(limit)]
    except sqlite3.DatabaseError as e:
        msg = str(e).lower()
        if "not authorized" in msg or "prohibited" in msg:
            raise PermissionError(f"租户 {tenant} 无权访问该 SQL 中的表") from e
        raise
    finally:
        con.close()
    return {"columns": cols, "rows": rows, "row_count": len(rows)}


def _visible(name: str, tenant_id: str) -> bool:
    if _INTERNAL.match(name):
        return False
    if name in _BUILTINS:                # 内置演示表对所有租户可见（只读）
        return True
    if tenant_id == "demo":
        return "__" not in name          # 其它租户的逻辑名带 <tenant>__ 前缀
    return name.startswith(f"{tenant_id}__")


def schema_summary(tenant_id: str = "demo") -> str:
    """返回本租户可见的表结构（内置表 + 本租户逻辑视图），供规划/子 agent 使用。"""
    tenant = _tenant(tenant_id)
    con = sqlite3.connect(f"file:{config.analytics_path().as_posix()}?mode=ro", uri=True)
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view') ORDER BY name")]
        out = []
        for t in names:
            if not _visible(t, tenant):
                continue
            cols = [r[1] for r in con.execute(f'PRAGMA table_info("{t}")')]
            out.append(f"{t}({', '.join(cols)})")
        return "\n".join(out)
    finally:
        con.close()
