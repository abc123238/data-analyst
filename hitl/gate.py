# 人在回路(HITL)闸门：危险动作/对外发布前，必须经过人工批准。
# 安全策略：非交互环境默认「拒绝」而不是放行；确需自动通过请显式设置 HITL=auto。
import os
import sys


class ApprovalDenied(PermissionError):
    """人工确认未通过：调用方应中断当前动作。"""


def _auto_env() -> bool:
    return os.environ.get("HITL", "").strip().lower() in ("auto", "1", "true", "yes")


def require_approval(action: str, detail: str = "", auto: bool = False,
                     verbose: bool = True) -> bool:
    """返回 True 表示批准；未批准时抛 ApprovalDenied，避免调用方忽略返回值。

    - auto=True 或 HITL=auto：自动批准（测试/显式放行）
    - 交互终端：询问 y/N，非 y 一律拒绝
    - 非交互环境：默认拒绝（fail-closed），不再静默放行
    """
    if verbose:
        print(f"[HITL] 待确认动作：{action} {detail}")
    if auto or _auto_env():
        if verbose:
            print("[HITL] 已自动批准（auto 模式）")
        return True
    if not sys.stdin.isatty():
        raise ApprovalDenied(
            f"非交互环境默认拒绝执行「{action}」；确需自动批准请设置 HITL=auto，"
            "或在调用时传 auto_approve=True / 命令行加 --yes")
    try:
        ans = input("  >>> 是否批准？[y/N] ").strip().lower()
    except EOFError:
        ans = ""
    if ans not in ("y", "yes"):
        raise ApprovalDenied(f"用户未批准：{action}")
    return True
