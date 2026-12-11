# 模式门禁自测：企业模式缺配置拒绝启动；强隔离要求下 process 后端拒绝降级。
# 运行：python -m enterprise.selftest_mode
import os
import subprocess
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" → {detail}" if detail else ""))


def env_with(**kw) -> dict:
    e = dict(os.environ)
    e["PYTHONIOENCODING"] = "utf-8"          # 保证子进程中文报错可被本测解析
    e["PYTHONUTF8"] = "1"
    for k in ("ENTERPRISE_MODE", "AUTH_MODE", "AUTH_SECRET", "DATABASE_URL",
              "JOBS_BACKEND", "ANALYTICS_BACKEND", "OBJECT_STORE", "OBJECT_STORE_BUCKET",
              "SANDBOX_REQUIRE_ISOLATION", "SANDBOX_BACKEND", "API_KEY"):
        e.pop(k, None)
    e.update({k: str(v) for k, v in kw.items()})
    return e


def main() -> int:
    # 1) 企业模式缺配置 → import api.app 非零退出并列出缺失项
    r = subprocess.run([sys.executable, "-c", "import api.app"], env=env_with(ENTERPRISE_MODE="1"),
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (r.stdout or "") + (r.stderr or "")
    check("企业模式缺配置拒绝启动", r.returncode != 0 and "企业模式配置缺失" in out,
          out.strip().splitlines()[-1] if out.strip() else f"rc={r.returncode}")

    # 2) 只缺部分配置仍拒绝（有 DATABASE_URL/隔离等但 auth 未 enforce）
    r2 = subprocess.run([sys.executable, "-c", "import api.app"],
                        env=env_with(ENTERPRISE_MODE="1", DATABASE_URL="postgresql://x/y"),
                        capture_output=True, text=True, encoding="utf-8", errors="replace")
    out2 = (r2.stdout or "") + (r2.stderr or "")
    check("部分配置仍 fail-closed", r2.returncode != 0 and "AUTH_SECRET" in out2, "")

    # 3) process 沙箱 + 强制隔离 → run_python 拒绝而非降级
    code = "from sandbox.executor import run_python\nrun_python('print(1)')"
    r3 = subprocess.run([sys.executable, "-c", code],
                        env=env_with(SANDBOX_BACKEND="process", SANDBOX_REQUIRE_ISOLATION="1"),
                        capture_output=True, text=True, encoding="utf-8", errors="replace")
    out3 = (r3.stdout or "") + (r3.stderr or "")
    check("强隔离下拒绝降级", r3.returncode != 0 and "强隔离" in out3, "")

    # 3b) 企业模式默认强制强隔离：无需额外 SANDBOX_REQUIRE_ISOLATION
    r3b = subprocess.run([sys.executable, "-c", code],
                         env=env_with(ENTERPRISE_MODE="1", SANDBOX_BACKEND="process"),
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    out3b = (r3b.stdout or "") + (r3b.stderr or "")
    check("企业模式默认拒绝 process 沙箱", r3b.returncode != 0 and "强隔离" in out3b, "")

    # 4) 沙箱 AST 预检拒绝受限能力
    from sandbox import guard
    blocked = False
    try:
        guard.check("import socket\nimport subprocess\nsubprocess.run(['x'])")
    except ValueError:
        blocked = True
    allowed = True
    try:
        guard.check("import json\nprint(json.dumps({'a': 1}))")
    except ValueError:
        allowed = False
    check("AST 预检", blocked and allowed)

    ok = all(results)
    print(f"模式门禁自测：{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
