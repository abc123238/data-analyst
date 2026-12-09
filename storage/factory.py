# 存储工厂：按 env 选择后端；缺驱动抛 StorageUnavailable，核心链路不 import 重型依赖。
import re

import config
from enterprise.settings import load_settings
from storage.interfaces import StorageUnavailable

_TENANT = re.compile(r"^[A-Za-z0-9_-]{1,63}$")


def safe_tenant(tenant_id: str | None) -> str:
    t = (tenant_id or "demo").strip()
    if not _TENANT.match(t):
        raise ValueError(f"非法租户标识：{tenant_id}")
    return t


def get_job_repo():
    s = load_settings()
    if s.jobs_backend == "postgres":
        from storage.pg import PGJobRepository
        return PGJobRepository(s.database_url)
    from api.jobs import JobStore
    return JobStore()


def get_dataset_store():
    s = load_settings()
    if s.analytics_backend == "postgres":
        from storage.pg import PGDatasetStore
        return PGDatasetStore(s.database_url)
    from api.datasets import SQLiteDatasetStore
    return SQLiteDatasetStore()


def get_object_store(tenant_id: str = "demo"):
    s = load_settings()
    tenant = safe_tenant(tenant_id)
    if s.object_store == "s3":
        from storage.objects_s3 import S3ObjectStore
        return S3ObjectStore(s.object_bucket, prefix=f"tenant/{tenant}/reports/")
    from storage.objects_local import LocalObjectStore
    # 启用鉴权（enforce）即按租户隔离报告目录，避免跨租户文件系统越权
    isolated = s.enterprise or s.auth_mode == "enforce"
    return LocalObjectStore(config.reports_dir(tenant, enterprise=isolated))
