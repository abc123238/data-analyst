# 身份自测：口令哈希、Token 生命周期、SSE ticket 篡改/过期、RBAC。用临时身份库。
# 运行：python -m enterprise.selftest_auth
import os
import pathlib
import sys
import tempfile
from unittest import mock

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

for _k in ("ENTERPRISE_MODE", "AUTH_MODE", "API_KEY"):
    os.environ.pop(_k, None)
os.environ["IDENTITY_DB"] = "sqlite:///" + str(
    pathlib.Path(tempfile.mkdtemp(prefix="auth_")) / "app.db")
os.environ["AUTH_SECRET"] = "selftest-secret"

from enterprise import auth
from enterprise import db as idb
from enterprise.rbac import Principal, can

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" → {detail}" if detail else ""))


def main() -> int:
    # 1) 口令：正确通过、错误拒绝、格式可解析
    h = auth.hash_password("S3cret!")
    check("口令哈希/校验",
          auth.verify_password("S3cret!", h) and not auth.verify_password("wrong", h)
          and h.startswith("pbkdf2_sha256$"))

    # 2) Token 生命周期：创建→校验→篡改拒绝→作废
    uid = auth.create_user("t1", "alice", "pw", role="analyst")
    raw = auth.create_token(uid, ttl_hours=1)
    info = auth.verify_token(raw)
    check("Token 有效", info and info["tenant_id"] == "t1" and info["role"] == "analyst",
          str(info))
    check("Token 篡改拒绝", auth.verify_token(raw[:-2] + "xy") is None)
    check("空 Token 拒绝", auth.verify_token(None) is None and auth.verify_token("") is None)
    with idb.conn() as c:
        tid = c.execute("SELECT id FROM tokens WHERE token_hash=?",
                        (auth._hash_token(raw),)).fetchone()["id"]
    auth.revoke_token(tid)
    check("Token 作废后拒绝", auth.verify_token(raw) is None)

    # 3) 过期 Token
    raw2 = auth.create_token(uid, ttl_hours=1)
    with idb.conn() as c:
        c.execute("UPDATE tokens SET expires_at=? WHERE token_hash=?",
                  ("2000-01-01T00:00:00+00:00", auth._hash_token(raw2)))
    check("过期 Token 拒绝", auth.verify_token(raw2) is None)

    # 4) SSE ticket：有效、job 绑定、篡改、过期
    t = auth.issue_sse_ticket("job1", "t1", uid, 60)
    check("Ticket 有效", auth.verify_sse_ticket(t, "job1") is not None)
    check("Ticket 绑定 job", auth.verify_sse_ticket(t, "job2") is None)
    bad = t[:-3] + ("aaa" if t[-3:] != "aaa" else "bbb")
    check("Ticket 篡改拒绝", auth.verify_sse_ticket(bad, "job1") is None)
    with mock.patch("enterprise.auth.time.time", return_value=4102444800):   # 2100 年
        check("Ticket 过期拒绝", auth.verify_sse_ticket(t, "job1") is None)

    # 5) RBAC
    admin = Principal("u", "t1", "admin")
    analyst = Principal("u", "t1", "analyst")
    viewer = Principal("u", "t1", "viewer")
    check("RBAC 矩阵",
          can(admin, "anything") and can(analyst, "analyze") and can(analyst, "upload")
          and not can(analyst, "admin") and can(viewer, "read")
          and not can(viewer, "upload") and not can(viewer, "analyze"))

    # 6) 首启管理员：仅用户表为空且提供口令时创建（用全新身份库）
    old = os.environ["IDENTITY_DB"]
    os.environ["IDENTITY_DB"] = "sqlite:///" + str(
        pathlib.Path(tempfile.mkdtemp(prefix="auth2_")) / "app.db")
    try:
        first = auth.bootstrap_admin("t2", "root", "rootpw")
        second = auth.bootstrap_admin("t3", "root2", "rootpw")
    finally:
        os.environ["IDENTITY_DB"] = old
    check("首启管理员一次性", first and second is None,
          f"{first and first['username']} / second={second}")

    ok = all(results)
    print(f"身份自测：{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
