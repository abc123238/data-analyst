# 鉴权依赖：Bearer Token / demo API_KEY 兼容 → Principal；RBAC 与限流校验。
# demo（AUTH_MODE=off）返回 demo 管理员，保持既有自测无鉴权可用；enforce 缺失即 401。
import os

from fastapi import Depends, Header, HTTPException, Request

from enterprise import auth
from enterprise.rbac import Principal, can, demo_principal
from enterprise.settings import load_settings


def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def _principal_from(info: dict) -> Principal:
    return Principal(info["user_id"], info["tenant_id"], info["role"], info.get("username", ""))


def get_principal(request: Request,
                  authorization: str | None = Header(default=None)) -> Principal:
    s = load_settings()
    token = _bearer(authorization)
    if s.auth_mode != "enforce":
        key = os.environ.get("API_KEY")
        if key and token != key:
            raise HTTPException(status_code=401, detail="unauthorized")
        info = auth.verify_token(token) if token else None
        p = _principal_from(info) if info else demo_principal()
    else:
        info = auth.verify_token(token)
        if not info:
            raise HTTPException(status_code=401, detail="unauthorized",
                                headers={"WWW-Authenticate": "Bearer"})
        p = _principal_from(info)
    request.state.tenant_id, request.state.actor_id = p.tenant_id, p.user_id
    return p


def require_perm(action: str):
    def dep(p: Principal = Depends(get_principal)) -> Principal:
        if not can(p, action):
            raise HTTPException(status_code=403, detail="forbidden")
        return p
    return dep


def resolve_sse(job_id: str, authorization: str | None = None, token: str | None = None,
                ticket: str | None = None) -> Principal:
    """SSE（EventSource 不能带 header）：优先短时 ticket，其次 Bearer，最后 demo 兼容 ?token=。"""
    s = load_settings()
    if ticket:
        info = auth.verify_sse_ticket(ticket, job_id)
        if not info:
            raise HTTPException(status_code=401, detail="ticket 无效或过期")
        return Principal(info["user_id"], info["tenant_id"], "viewer")
    if s.auth_mode != "enforce":
        key = os.environ.get("API_KEY")
        if key and token != key and _bearer(authorization) != key:
            raise HTTPException(status_code=401, detail="unauthorized")
        info = auth.verify_token(_bearer(authorization) or token)
        return _principal_from(info) if info else demo_principal()
    info = auth.verify_token(_bearer(authorization) or token)
    if not info:
        raise HTTPException(status_code=401, detail="unauthorized")
    return _principal_from(info)


def check_rate(tenant_id: str, bucket: str = "analyze") -> None:
    from enterprise import ratelimit
    if not ratelimit.allow(tenant_id, bucket):
        raise HTTPException(status_code=429, detail="请求过于频繁，请稍后再试")
