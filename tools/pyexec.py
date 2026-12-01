# Python 执行工具：对上层暴露「在沙箱里跑代码」的能力（图表、统计都在此完成）
from sandbox.executor import run_python


def run(code: str, inputs: dict | None = None, timeout: int = 15) -> dict:
    return run_python(code, inputs, timeout)
