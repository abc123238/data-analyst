# 审计自测：写入/读取、detail 脱敏、失败不抛出。使用临时身份库。
# 运行：python -m enterprise.selftest_audit
import os
import pathlib
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

os.environ["IDENTITY_DB"] = "sqlite:///" + str(
    pathlib.Path(tempfile.mkdtemp(prefix="audit_")) / "app.db")
for _k in ("ENTERPRISE_MODE", "AUTH_MODE", "API_KEY"):
    os.environ.pop(_k, None)

from enterprise import audit
from enterprise import db as idb

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" → {detail}" if detail else ""))


def main() -> int:
    audit.write("login", tenant_id="t1", actor_id="u1", resource="session",
                resource_id="s1", result="ok", ip="127.0.0.1", request_id="r1",
                detail={"note": "邮箱 alice@example.com 手机 13800138000"})
    with idb.conn() as c:
        r = c.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    check("审计落库", r and r["action"] == "login" and r["tenant_id"] == "t1"
          and r["actor_id"] == "u1" and r["request_id"] == "r1", dict(r) if r else "")
    detail = r["detail"] if r else ""
    check("detail 已脱敏", "[EMAIL]" in detail and "[PHONE]" in detail
          and "alice@example.com" not in detail and "13800138000" not in detail, detail)

    # 超长 detail 截断
    audit.write("big", tenant_id="t1", detail={"x": "a" * 5000})
    with idb.conn() as c:
        n = c.execute("SELECT LENGTH(detail) AS n FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()["n"]
    check("detail 截断", n <= 2000, f"len={n}")

    # 底层失败不抛出（指向不可写路径）
    old = os.environ["IDENTITY_DB"]
    os.environ["IDENTITY_DB"] = "sqlite:///Z:/definitely/not/writable/app.db"
    try:
        audit.write("x", tenant_id="t1")
        ok = True
    except Exception:
        ok = False
    finally:
        os.environ["IDENTITY_DB"] = old
    check("写失败不拖垮调用方", ok)

    ok = all(results)
    print(f"审计自测：{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
