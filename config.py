# 全局配置：路径与运行时开关
# 保持零依赖：默认 demo 用本地 SQLite + 本地文件；企业模式由 enterprise.settings 校验并切换后端。
import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent
DATA = ROOT / "data" / "analytics.db"
REPORTS = ROOT / "reports"
JOBS = ROOT / "data" / "jobs.db"       # 异步任务与事件日志（运行历史）
APP_DB = ROOT / "data" / "app.db"      # 身份/Token/审计/配额（独立于任务库，减少写锁争用）


def analytics_path() -> pathlib.Path:
    """动态返回分析库路径（selftest 会 monkeypatch config.DATA）。"""
    return DATA


def reports_dir(tenant_id: str = "demo", enterprise: bool | None = None) -> pathlib.Path:
    """报告目录：demo 留在根目录兼容旧路径；企业租户写入独立子目录。"""
    base = REPORTS
    if enterprise is None:
        enterprise = os.environ.get("ENTERPRISE_MODE", "0") not in ("0", "", "false", "False")
    if enterprise and tenant_id and tenant_id != "demo":
        base = REPORTS / tenant_id
    base.mkdir(parents=True, exist_ok=True)
    return base


def ensure_db():
    """演示库不存在时，用标准库本地生成（不下载任何外部数据）。"""
    if not analytics_path().exists():
        from data import seed
        seed.build()
