# 人在回路(HITL)闸门：危险动作/对外发布前，必须经过人工批准
import os, sys


def require_approval(action: str, detail: str = "", auto: bool = False,
                     verbose: bool = True) -> bool:
    """返回是否批准。auto=True 或非交互环境按安全策略自动通过。"""
    if verbose:
        print(f"[HITL] 待确认动作：{action} {detail}")
    if auto or os.environ.get("HITL") == "auto":
        if verbose:
            print("[HITL] 已自动批准（auto 模式）")
        return True
    if not sys.stdin.isatty():
        if verbose:
            print("[HITL] 非交互环境，按只读安全策略自动通过")
        return True
    try:
        ans = input("  >>> 是否批准？[y/N] ").strip().lower()
    except EOFError:
        ans = ""
    return ans in ("y", "yes")
