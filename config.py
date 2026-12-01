# 全局配置：路径与运行时开关
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent
DATA = ROOT / "data" / "analytics.db"
REPORTS = ROOT / "reports"
JOBS = ROOT / "data" / "jobs.db"       # 异步任务与事件日志（运行历史）


def ensure_db():
    """演示库不存在时，用标准库本地生成（不下载任何外部数据）。"""
    if not DATA.exists():
        from data import seed
        seed.build()
