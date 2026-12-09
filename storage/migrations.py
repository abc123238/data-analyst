# 启动迁移：身份库建表；按后端初始化任务库（SQLite 自带 ALTER 补齐；PG 建 schema）。
from enterprise import db as idb
from enterprise.settings import load_settings


def migrate_all() -> dict:
    s = load_settings()
    info = {"identity": idb.ensure_schema()}
    if not s.migrate_on_start:
        info["skipped"] = True
        return info
    if s.jobs_backend == "postgres":
        from storage.pg import PGJobRepository
        repo = PGJobRepository(s.database_url)
        repo.ensure_schema()
        info["jobs"] = "postgres"
    else:
        from api.jobs import JobStore
        JobStore()  # 构造时执行 CREATE/ALTER/WAL
        info["jobs"] = "sqlite"
    if s.analytics_backend == "postgres":
        from storage.pg import PGDatasetStore
        PGDatasetStore(s.database_url).ensure_schema()
        info["analytics"] = "postgres"
    else:
        info["analytics"] = "sqlite"
    return info
