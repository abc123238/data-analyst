# 双模式配置：demo 默认零依赖；ENTERPRISE_MODE=1 时强制身份/强隔离/外部存储，缺失即拒绝启动。
from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() not in ("0", "", "false", "no", "off")


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Settings:
    enterprise: bool
    auth_mode: str
    auth_secret: str
    bootstrap_tenant: str
    admin_user: str
    admin_password: str
    token_ttl_hours: int
    sse_ticket_ttl: int
    identity_db: str
    jobs_backend: str
    analytics_backend: str
    database_url: str
    object_store: str
    object_bucket: str
    object_root: str
    pii_redaction: bool
    token_cap: int
    cost_cap: float
    rate_per_min: int
    max_jobs: int
    retention_report_days: int
    retention_event_days: int
    demo_allow_remote: bool
    migrate_on_start: bool


def load_settings() -> Settings:
    enterprise = _bool("ENTERPRISE_MODE", False)
    auth_mode = "enforce" if enterprise else os.environ.get("AUTH_MODE", "off").strip().lower()
    return Settings(
        enterprise=enterprise,
        auth_mode=auth_mode,
        auth_secret=os.environ.get("AUTH_SECRET", ""),
        bootstrap_tenant=os.environ.get("BOOTSTRAP_TENANT", "demo"),
        admin_user=os.environ.get("ADMIN_USER", ""),
        admin_password=os.environ.get("ADMIN_PASSWORD", ""),
        token_ttl_hours=_int("TOKEN_TTL_HOURS", 720),
        sse_ticket_ttl=_int("SSE_TICKET_TTL_SEC", 60),
        identity_db=os.environ.get("IDENTITY_DB", ""),
        jobs_backend=os.environ.get("JOBS_BACKEND", "sqlite").strip().lower(),
        analytics_backend=os.environ.get("ANALYTICS_BACKEND", "sqlite").strip().lower(),
        database_url=os.environ.get("DATABASE_URL", ""),
        object_store=os.environ.get("OBJECT_STORE", "file").strip().lower(),
        object_bucket=os.environ.get("OBJECT_STORE_BUCKET", ""),
        object_root=os.environ.get("OBJECT_STORE_ROOT", "reports"),
        pii_redaction=_bool("PII_REDACTION", True),
        token_cap=_int("TENANT_TOKEN_CAP", 0),
        cost_cap=_float("TENANT_COST_CAP_USD", 0.0),
        rate_per_min=_int("TENANT_RATE_PER_MIN", 0),
        max_jobs=_int("TENANT_MAX_JOBS", 0),
        retention_report_days=_int("RETENTION_REPORT_DAYS", 30),
        retention_event_days=_int("RETENTION_EVENT_DAYS", 30),
        demo_allow_remote=_bool("DEMO_ALLOW_REMOTE", False),
        migrate_on_start=_bool("MIGRATE_ON_START", True),
    )


def validate_enterprise(s: Settings) -> list[str]:
    """返回企业模式缺失项；空列表表示可启动。"""
    if not s.enterprise:
        return []
    errors: list[str] = []
    if s.auth_mode != "enforce":
        errors.append("AUTH_MODE 必须为 enforce")
    if not s.auth_secret:
        errors.append("AUTH_SECRET 必填（SSE ticket 签名）")
    if s.jobs_backend != "postgres" or not s.database_url:
        errors.append("JOBS_BACKEND=postgres 且 DATABASE_URL=postgresql://... 必填")
    if s.analytics_backend != "postgres":
        errors.append("ANALYTICS_BACKEND=postgres 必填")
    if s.object_store != "s3" or not s.object_bucket:
        errors.append("OBJECT_STORE=s3 且 OBJECT_STORE_BUCKET 必填")
    if not s.pii_redaction:
        errors.append("PII_REDACTION 在企业模式必须开启")
    return errors


def fail_fast(settings: Settings | None = None) -> Settings:
    """企业模式缺配置直接退出；demo 原样返回。"""
    s = settings or load_settings()
    errors = validate_enterprise(s)
    if errors:
        raise SystemExit("企业模式配置缺失：\n - " + "\n - ".join(errors))
    return s
