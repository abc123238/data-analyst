# LLM 延迟抽样：在线时真实调用 N 次（默认 50），输出均值/中位/p95/极值；离线如实 SKIP。
# 运行：python -m eval.latency_bench    （LATENCY_SAMPLES 可调，默认 50）
import os
import statistics
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from llm.client import LLM

_SYS = "你是数据分析助手。"
_USER = "用一句话说明「同比」的含义。"


def _p95(values: list[float]) -> float:
    vs = sorted(values)
    return vs[min(len(vs) - 1, int(round(0.95 * (len(vs) - 1))))]


def main() -> int:
    llm = LLM()
    n = int(os.environ.get("LATENCY_SAMPLES", "50"))
    if not llm.online:
        print(f"[SKIP] LLM 延迟抽样：未配置 LLM_BASE_URL/LLM_API_KEY/LLM_MODEL，"
              f"跳过 {n} 次真实调用（不伪造数据）")
        return 0

    times, fails = [], 0
    for _ in range(n):
        t0 = time.perf_counter()
        try:
            if not llm.chat(_SYS, _USER, temperature=0.0):
                fails += 1
        except Exception:
            fails += 1
        times.append((time.perf_counter() - t0) * 1000)

    ok = n - fails
    print(f"LLM 延迟抽样：{ok}/{n} 成功（含重试，端到端墙钟）")
    print(f"均值 {statistics.mean(times):.0f}ms | 中位 {statistics.median(times):.0f}ms | "
          f"p95 {_p95(times):.0f}ms | 最小 {min(times):.0f}ms | 最大 {max(times):.0f}ms")
    return 0 if ok > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
