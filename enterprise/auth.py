# 身份：口令 PBKDF2、不透明 Token（只存哈希）、HMAC 短时 SSE ticket、首启管理员。
import base64
import datetime as dt
import hashlib
import hmac
import os
import secrets
import time
import uuid

from enterprise import db as idb

_ITERATIONS = 600_000


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(t: dt.datetime) -> str:
    return t.isoformat(timespec="seconds")


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# ---------------- 口令 ----------------
def hash_password(password: str, iterations: int = _ITERATIONS) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        algo, iters, salt_b64, dk_b64 = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        expected = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                       _unb64(salt_b64), int(iters))
        return hmac.compare_digest(expected, _unb64(dk_b64))
    except Exception:
        return False


# ---------------- Token ----------------
def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_raw_token() -> str:
    return "dat_" + secrets.token_urlsafe(32)


def create_tenant(tenant_id: str, name: str | None = None) -> str:
    idb.ensure_schema()
    with idb.conn() as c:
        c.execute("INSERT OR IGNORE INTO tenants(id,name,created_at) VALUES(?,?,?)",
                  (tenant_id, name or tenant_id, _iso(_now())))
    return tenant_id


def create_user(tenant_id: str, username: str, password: str | None = None,
                role: str = "analyst") -> str:
    if role not in ("admin", "analyst", "viewer"):
        raise ValueError("role 必须为 admin/analyst/viewer")
    idb.ensure_schema()
    create_tenant(tenant_id)
    uid = uuid.uuid4().hex
    with idb.conn() as c:
        c.execute("INSERT INTO users(id,tenant_id,username,role,password_hash,is_active,created_at) "
                  "VALUES(?,?,?,?,?,1,?)",
                  (uid, tenant_id, username, role,
                   hash_password(password) if password else None, _iso(_now())))
    return uid


def create_token(user_id: str, ttl_hours: int = 720) -> str:
    idb.ensure_schema()
    raw = new_raw_token()
    exp = _now() + dt.timedelta(hours=ttl_hours) if ttl_hours > 0 else None
    with idb.conn() as c:
        c.execute("INSERT INTO tokens(id,user_id,token_hash,created_at,expires_at) VALUES(?,?,?,?,?)",
                  (uuid.uuid4().hex, user_id, _hash_token(raw), _iso(_now()),
                   _iso(exp) if exp else None))
    return raw


def revoke_token(token_id: str) -> bool:
    idb.ensure_schema()
    with idb.conn() as c:
        cur = c.execute("UPDATE tokens SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
                        (_iso(_now()), token_id))
        return cur.rowcount > 0


def find_user(tenant_id: str | None, username: str | None = None,
              user_id: str | None = None) -> dict | None:
    idb.ensure_schema()
    with idb.conn() as c:
        if user_id:
            r = c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        else:
            r = c.execute("SELECT * FROM users WHERE tenant_id=? AND username=?",
                          (tenant_id, username)).fetchone()
    return dict(r) if r else None


def verify_token(raw: str | None) -> dict | None:
    """校验 Bearer Token；返回 {user_id, tenant_id, role, username} 或 None。"""
    if not raw:
        return None
    idb.ensure_schema()
    now = _iso(_now())
    with idb.conn() as c:
        r = c.execute(
            "SELECT t.id AS token_id, t.expires_at, t.revoked_at, u.id AS user_id, "
            "u.tenant_id, u.role, u.username, u.is_active "
            "FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token_hash=?",
            (_hash_token(raw),)).fetchone()
        if not r or not r["is_active"] or r["revoked_at"]:
            return None
        if r["expires_at"] and r["expires_at"] < now:
            return None
        c.execute("UPDATE tokens SET last_used_at=? WHERE id=?", (now, r["token_id"]))
    return {"user_id": r["user_id"], "tenant_id": r["tenant_id"],
            "role": r["role"], "username": r["username"]}


# ---------------- SSE 短时 ticket（避免长效 Token 进 URL） ----------------
def _secret() -> bytes:
    return (os.environ.get("AUTH_SECRET") or "demo-insecure-secret").encode("utf-8")


def issue_sse_ticket(job_id: str, tenant_id: str, user_id: str,
                     ttl_sec: int = 60) -> str:
    exp = int(time.time()) + max(1, ttl_sec)
    msg = f"{job_id}|{tenant_id}|{user_id}|{exp}"
    sig = hmac.new(_secret(), msg.encode("utf-8"), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{msg}|{sig}".encode("utf-8")).decode().rstrip("=")


def verify_sse_ticket(ticket: str | None, job_id: str | None = None) -> dict | None:
    if not ticket:
        return None
    try:
        raw = base64.urlsafe_b64decode(ticket + "=" * (-len(ticket) % 4)).decode("utf-8")
        job, tenant, user, exp_s, sig = raw.split("|")
        msg = f"{job}|{tenant}|{user}|{exp_s}"
        expected = hmac.new(_secret(), msg.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return None
        if int(exp_s) < int(time.time()):
            return None
        if job_id and job != job_id:
            return None
        return {"job_id": job, "tenant_id": tenant, "user_id": user}
    except Exception:
        return None


# ---------------- 首启引导 ----------------
def bootstrap_admin(tenant_id: str = "demo", username: str = "",
                    password: str = "", role: str = "admin") -> dict | None:
    """用户表为空且提供了管理员口令时创建首个管理员；返回其信息。"""
    idb.ensure_schema()
    with idb.conn() as c:
        if c.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            return None
    if not (username and password):
        return None
    uid = create_user(tenant_id, username, password, role=role)
    return {"user_id": uid, "tenant_id": tenant_id, "username": username, "role": role}


def user_count() -> int:
    idb.ensure_schema()
    with idb.conn() as c:
        return c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
