# 治理自测：每租户 Token/成本硬上限、滑动窗口限流。使用临时身份库。
# 运行：python -m enterprise.selftest_governance
import os
import pathlib
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

for _k in ("ENTERPRISE_MODE", "AUTH_MODE", "API_KEY"):
    os.environ.pop(_k, None)
os.environ["IDENTITY_DB"] = "sqlite:///" + str(
    pathlib.Path(tempfile.mkdtemp(prefix="gov_")) / "app.db")

from enterprise import quota, ratelimit

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" → {detail}" if detail else ""))


def main() -> int:
    # 1) Token 硬上限：用尽后 check_budget 确定性拒绝
    os.environ["TENANT_TOKEN_CAP"] = "100"
    os.environ["TENANT_COST_CAP_USD"] = "0"
    quota.record_usage("t1", tokens=60)
    ok1 = True
    quota.check_budget("t1")                     # 60 < 100 应通过
    quota.record_usage("t1", tokens=40)          # 累计 100
    try:
        quota.check_budget("t1")
        ok1 = False
    except quota.QuotaExceeded:
        pass
    check("Token 硬上限", ok1)

    # 2) 其他租户不受影响
    quota.check_budget("t2")
    check("配额按租户隔离", True)

    # 3) 成本上限
    os.environ["TENANT_TOKEN_CAP"] = "0"
    os.environ["TENANT_COST_CAP_USD"] = "0.01"
    quota.record_usage("t3", cost=0.02)
    ok3 = False
    try:
        quota.check_budget("t3")
    except quota.QuotaExceeded as e:
        ok3 = "成本配额" in str(e)
    check("成本硬上限", ok3)

    # 4) 限流：每分钟 2 次，第 3 次拒绝
    ok4 = ratelimit.allow("t4", per_min=2) and ratelimit.allow("t4", per_min=2) \
        and not ratelimit.allow("t4", per_min=2)
    check("滑动窗口限流", ok4)
    check("限流按租户隔离", ratelimit.allow("t5", per_min=2))

    # 5) 关闭（0）时放行
    check("限流关闭放行", ratelimit.allow("t6", per_min=0))

    ok = all(results)
    print(f"治理自测：{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
