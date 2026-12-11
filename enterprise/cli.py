# 管理 CLI：python -m enterprise.cli <command>
# 用户/租户/Token 生命周期与保留期清理。
import argparse
import getpass
import os
import sys

_reconfigure = getattr(sys.stdout, "reconfigure", None)
if _reconfigure is not None:
    try:
        _reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from enterprise import auth
from enterprise import db as idb
from enterprise.settings import load_settings


def _password(arg: str | None) -> str:
    if arg:
        return arg
    env = os.environ.get("ADMIN_PASSWORD")
    if env:
        return env
    return getpass.getpass("口令: ")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="enterprise.cli", description="企业化身份管理")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("bootstrap", help="用 BOOTSTRAP_TENANT/ADMIN_USER/ADMIN_PASSWORD 创建首个管理员")
    p.add_argument("--tenant", default=None)
    p.add_argument("--user", default=None)
    p.add_argument("--password", default=None)

    p = sub.add_parser("create-tenant")
    p.add_argument("--tenant", required=True)
    p.add_argument("--name", default=None)

    p = sub.add_parser("create-user")
    p.add_argument("--tenant", required=True)
    p.add_argument("--user", required=True)
    p.add_argument("--role", default="analyst", choices=("admin", "analyst", "viewer"))
    p.add_argument("--password", default=None)

    p = sub.add_parser("create-token")
    p.add_argument("--tenant", required=True)
    p.add_argument("--user", required=True)
    p.add_argument("--ttl-hours", type=int, default=None)

    p = sub.add_parser("revoke-token")
    p.add_argument("--id", required=True)

    sub.add_parser("list-users")
    sub.add_parser("sweep")

    args = parser.parse_args(argv)
    idb.ensure_schema()
    s = load_settings()

    if args.cmd == "bootstrap":
        tenant = args.tenant or s.bootstrap_tenant
        user = args.user or s.admin_user
        pwd = args.password or s.admin_password
        if not (user and pwd):
            print("缺少管理员用户名/口令（--user/--password 或 ADMIN_USER/ADMIN_PASSWORD）")
            return 2
        info = auth.bootstrap_admin(tenant, user, pwd)
        print(f"[bootstrap] {info}" if info else "[bootstrap] 已存在用户，跳过")
        return 0

    if args.cmd == "create-tenant":
        auth.create_tenant(args.tenant, args.name)
        print(f"[tenant] {args.tenant} 已创建")
        return 0

    if args.cmd == "create-user":
        pwd = _password(args.password) if args.role != "viewer" else None
        uid = auth.create_user(args.tenant, args.user, pwd, role=args.role)
        print(f"[user] {args.user}@{args.tenant} id={uid} role={args.role}")
        return 0

    if args.cmd == "create-token":
        u = auth.find_user(args.tenant, username=args.user)
        if not u:
            print(f"用户不存在：{args.user}@{args.tenant}")
            return 2
        token = auth.create_token(u["id"], args.ttl_hours or s.token_ttl_hours)
        print(f"[token] 仅显示一次，请妥善保存：\n{token}")
        return 0

    if args.cmd == "revoke-token":
        print(f"[token] {'已作废' if auth.revoke_token(args.id) else '未找到/已作废'} {args.id}")
        return 0

    if args.cmd == "list-users":
        with idb.conn() as c:
            for r in c.execute("SELECT tenant_id, username, role, is_active FROM users "
                               "ORDER BY tenant_id, username"):
                print(f"{r['tenant_id']}\t{r['username']}\t{r['role']}\tactive={r['is_active']}")
        return 0

    if args.cmd == "sweep":
        from enterprise import retention
        print(f"[sweep] {retention.sweep()}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
