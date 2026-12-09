# 身份/审计/配额库（默认 data/app.db）。独立于 tasks/reports，避免任务库写锁争用。
import contextlib
import os
import pathlib
import sqlite3

import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (
  id         TEXT PRIMARY KEY,
  name       TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
  id            TEXT PRIMARY KEY,
  tenant_id     TEXT NOT NULL,
  username      TEXT NOT NULL,
  role          TEXT NOT NULL,
  password_hash TEXT,
  is_active     INTEGER NOT NULL DEFAULT 1,
  created_at    TEXT NOT NULL,
  UNIQUE(tenant_id, username)
);
CREATE TABLE IF NOT EXISTS tokens (
  id           TEXT PRIMARY KEY,
  user_id      TEXT NOT NULL,
  token_hash   TEXT NOT NULL UNIQUE,
  created_at   TEXT NOT NULL,
  expires_at   TEXT,
  revoked_at   TEXT,
  last_used_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  ts          TEXT NOT NULL,
  tenant_id   TEXT,
  actor_id    TEXT,
  action      TEXT NOT NULL,
  resource    TEXT,
  resource_id TEXT,
  result      TEXT,
  ip          TEXT,
  request_id  TEXT,
  detail      TEXT
);
CREATE TABLE IF NOT EXISTS quotas (
  tenant_id     TEXT PRIMARY KEY,
  token_cap     INTEGER NOT NULL DEFAULT 0,
  cost_cap_usd  REAL NOT NULL DEFAULT 0,
  rate_per_min  INTEGER NOT NULL DEFAULT 0,
  tokens_used   INTEGER NOT NULL DEFAULT 0,
  cost_used_usd REAL NOT NULL DEFAULT 0,
  updated_at    TEXT
);
CREATE TABLE IF NOT EXISTS rate_events (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id TEXT NOT NULL,
  bucket    TEXT NOT NULL,
  ts        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rate_events ON rate_events(tenant_id, bucket, ts);
CREATE INDEX IF NOT EXISTS idx_audit_tenant ON audit_log(tenant_id, ts);
"""


def _path() -> str:
    raw = os.environ.get("IDENTITY_DB", "").strip()
    if raw.startswith("sqlite:///"):
        p = pathlib.Path(raw[len("sqlite:///"):])
        if not p.is_absolute():
            p = config.ROOT / p
    elif raw:
        p = pathlib.Path(raw)
    else:
        p = config.APP_DB
    p.parent.mkdir(parents=True, exist_ok=True)
    return str(p)


_ready: set[str] = set()


@contextlib.contextmanager
def conn():
    path = _path()
    c = sqlite3.connect(path, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        if path not in _ready:
            c.executescript(_SCHEMA)
            _ready.add(path)
        yield c
        c.commit()
    finally:
        c.close()


def ensure_schema():
    with conn() as c:
        c.executescript(_SCHEMA)
    return _path()
