# 最小 RBAC：admin 全权；analyst 可分析/上传/读；viewer 只读。
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Principal:
    user_id: str
    tenant_id: str
    role: str
    username: str = ""


ROLE_PERMS = {
    "admin": {"*"},
    "analyst": {"read", "analyze", "upload", "download"},
    "viewer": {"read", "download"},
}


def can(principal: Principal, action: str) -> bool:
    perms = ROLE_PERMS.get(principal.role, set())
    return "*" in perms or action in perms


def demo_principal() -> Principal:
    return Principal("demo", "demo", "admin", "demo")
