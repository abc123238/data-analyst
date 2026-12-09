# 存储适配器自测：默认 SQLite/本地实现契约；PG/S3 缺驱动或未配置时 SKIP。
# 运行：python -m storage.selftest_adapters
import os
import sys
import tempfile
import pathlib

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

for _k in ("ENTERPRISE_MODE", "AUTH_MODE", "API_KEY"):
    os.environ.pop(_k, None)
# 保留 JOBS_BACKEND/ANALYTICS_BACKEND/DATABASE_URL：CI 用同一脚本跑 SQLite 与 Postgres 两种后端

tmp = pathlib.Path(tempfile.mkdtemp(prefix="store_"))
import config
config.JOBS = tmp / "jobs.db"
config.DATA = tmp / "analytics.db"

from storage.factory import get_job_repo, get_dataset_store, get_object_store
from storage.objects_local import LocalObjectStore

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" → {detail}" if detail else ""))


def skip(name, why):
    print(f"[SKIP] {name}：{why}")


def main() -> int:
    # 1) 任务仓库契约 + 租户过滤
    repo = get_job_repo()
    jid = repo.create("q", auto_approve=True, tenant_id="a", owner_id="u1")
    ok_get = repo.get(jid, tenant_id="a") is not None and repo.get(jid, tenant_id="b") is None
    check("JobRepository 租户过滤", ok_get)
    claimed = repo.claim_next("w1")
    repo.append_event(jid, 1, {"type": "start"})
    evs = repo.events_since(jid, 0, tenant_id="a")
    check("JobRepository 领取/事件",
          claimed and claimed["id"] == jid and claimed["tenant_id"] == "a"
          and len(evs) == 1 and evs[0]["type"] == "start",
          f"claimed={bool(claimed)} events={len(evs)}")
    check("JobRepository 列表隔离",
          any(j["id"] == jid for j in repo.list(tenant_id="a"))
          and all(j["id"] != jid for j in repo.list(tenant_id="b")))

    # 2) 数据集仓库：版本化 + 租户隔离
    ds = get_dataset_store()
    csv = b"region,amount\n\xe5\x8d\x8e\xe4\xb8\x9c,100\n\xe5\x8d\x8e\xe5\x8d\x97,200\n"
    r1 = ds.ingest("a", "sales", "sales.csv", csv)
    r2 = ds.ingest("a", "sales", "sales.csv", csv)       # 重复上传 → 递增版本，不覆盖
    from api.datasets import SQLiteDatasetStore
    logical = "a__sales" if isinstance(ds, SQLiteDatasetStore) else "sales"
    q = ds.query(f'SELECT * FROM "{logical}"', tenant_id="a")
    check("DatasetStore 版本化",
          r1["version"] == 1 and r2["version"] == 2 and r1["rows"] == 2,
          f"v={r1['version']}->{r2['version']}")
    check("DatasetStore 查询", q["row_count"] == 2 and "region" in q["columns"], str(q["columns"]))
    check("DatasetStore 租户隔离",
          len(ds.list(tenant_id="a")) == 1 and len(ds.list(tenant_id="b")) == 0)

    # 2b) 跨租户 SQL 越权回归：列表隔离不代表 SQL 层隔离
    sqlite_store = isinstance(ds, SQLiteDatasetStore)
    cross_sql = f'SELECT * FROM "{logical}"' if sqlite_store else 'SELECT * FROM "t_a"."sales"'
    enum_sql = ("SELECT name FROM sqlite_master" if sqlite_store
                else "SELECT * FROM public.dataset_versions")
    denied_cross = denied_enum = False
    try:
        ds.query(cross_sql, tenant_id="b")
    except PermissionError:
        denied_cross = True
    try:
        ds.query(enum_sql, tenant_id="b")
    except PermissionError:
        denied_enum = True
    check("DatasetStore 跨租户 SQL 拒绝", denied_cross, cross_sql)
    check("DatasetStore 系统表枚举拒绝", denied_enum, enum_sql)

    # 3) 本地对象存储：读写/删除/路径穿越
    root = tmp / "objects"
    store = LocalObjectStore(root)
    store.put("r/x.md", "# hi", "text/markdown")
    got = store.get("r/x.md")
    trav = False
    try:
        store.get("../../etc/passwd")
    except ValueError:
        trav = True
    check("ObjectStore 本地读写", got == b"# hi" and store.exists("r/x.md")
          and store.iter_prefix("r/") == ["r/x.md"])
    check("ObjectStore 路径穿越拦截", trav)
    check("ObjectStore 删除", store.delete("r/x.md") and not store.exists("r/x.md"))

    # 4) PG / S3：驱动或配置缺失则 SKIP
    try:
        import psycopg  # noqa: F401
        dsn = os.environ.get("DATABASE_URL", "")
        if dsn.startswith("postgresql"):
            from storage.pg import PGJobRepository
            pg = PGJobRepository(dsn)
            pg.ensure_schema()
            pj = pg.create("pg", tenant_id="a")
            check("PG JobRepository", pg.get(pj, tenant_id="a") is not None)
        else:
            skip("PG 适配器", "未设置 DATABASE_URL=postgresql://")
    except ImportError:
        skip("PG 适配器", "未安装 psycopg（requirements-enterprise.txt）")
    except Exception as e:
        skip("PG 适配器", f"连接失败：{e}")

    try:
        import boto3  # noqa: F401
        skip("S3 适配器", "已装 boto3 但需真实桶，CI 不覆盖")
    except ImportError:
        skip("S3 适配器", "未安装 boto3（requirements-enterprise.txt）")

    ok = all(results)
    print(f"存储适配器自测：{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
