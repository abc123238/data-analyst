# 全局配置：路径与运行时开关
# 保持零依赖：默认 demo 用本地 SQLite + 本地文件；企业模式由 enterprise.settings 校验并切换后端。
import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent


def _load_dotenv(path: pathlib.Path | None = None) -> None:
    """把项目根的 .env 灌进进程环境；已在 shell 里设置的变量优先，不被覆盖。

    零依赖实现：只认 KEY=VALUE，# 开头为注释。文件缺失或某行格式不对就跳过，
    本地配置问题不该阻断启动。放在这里而不是各入口，是因为所有模块都会先 import config。
    """
    p = path or (ROOT / ".env")
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v


_load_dotenv()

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
