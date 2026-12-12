"""Admin CLI for local users (no self-registration, by design).

  python -m app.cli create-user <username> --role agent --name "Full Name"
  python -m app.cli create-user <username> --role qa_auditor --name "Full Name" --generate-password FILE
                                           # random strong password, appended to FILE (not printed)
  python -m app.cli set-password <username>
  python -m app.cli set-role <username> super_admin   # change a user's role (ends their sessions)
  python -m app.cli set-name <username> "Full Name"   # e.g. the QA Name shown in audit exports
  python -m app.cli disable-user <username>
  python -m app.cli delete-user <username>     # remove the account and end its sessions; its audit-log and
                                           # login-history rows are kept (append-only records)
  python -m app.cli list-users
  python -m app.cli check-mapping          # validate schema_mapping.yaml against the live DB
  python -m app.cli migrate-appdb --from sqlite:///data/app.db
                                           # copy all app tables into the configured app DB
  python -m app.cli import-login-history   # one-off: past sign-ins from c360_audit_log -> c360_login_history
"""
from __future__ import annotations

import argparse
import getpass
import secrets
import string
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import delete, func, select

from app.core.config import get_settings
from app.core.security import ROLES, hash_password, validate_password_strength
from app.db.appdb import LOGOUT_USER_DELETED, QAAudit, SessionRow, User, migrate_from, open_app_db
from app.services.auth import AuthService


def _prompt_password() -> str:
    while True:
        pw = getpass.getpass("Password: ")
        try:
            validate_password_strength(pw)
        except ValueError as exc:
            print(f"  {exc}")
            continue
        if getpass.getpass("Repeat: ") != pw:
            print("  Passwords do not match")
            continue
        return pw


def _generate_password(length: int = 16) -> str:
    """Random password that always passes validate_password_strength (no ambiguous characters)."""
    alphabet = [c for c in string.ascii_letters + string.digits if c not in "Il1O0o"]
    symbols = "@#%+=?!-"
    while True:
        pw = "".join(secrets.choice(alphabet + list(symbols)) for _ in range(length))
        try:
            validate_password_strength(pw)
        except ValueError:
            continue
        if any(c in symbols for c in pw) and any(c.isdigit() for c in pw):
            return pw


def _save_credentials(path: Path, username: str, name: str, role: str, password: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with path.open("a", encoding="utf-8") as f:
        f.write(f"{stamp}  username={username}  password={password}  role={role}  name={name}\n")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-user")
    c.add_argument("username")
    c.add_argument("--role", choices=ROLES, required=True)
    c.add_argument("--name", required=True)
    c.add_argument("--generate-password", metavar="FILE", default=None,
                   help="generate a strong password and append the credentials to FILE instead of prompting")
    r = sub.add_parser("set-role")
    r.add_argument("username")
    r.add_argument("role", choices=ROLES)
    n = sub.add_parser("set-name")
    n.add_argument("username")
    n.add_argument("name")
    for name in ("set-password", "disable-user", "enable-user", "unlock-user", "delete-user"):
        sub.add_parser(name).add_argument("username")
    sub.add_parser("list-users")
    sub.add_parser("check-mapping")
    sub.add_parser("import-login-history")
    m = sub.add_parser("migrate-appdb")
    m.add_argument("--from", dest="source", required=True, help="SQLAlchemy URL of the old app DB")
    args = p.parse_args(argv)

    settings = get_settings()
    db = open_app_db(settings)
    try:
        db.create_all()
        return _run(args, settings, db)
    finally:
        db.dispose()


def _run(args, settings, db) -> int:  # noqa: ANN001
    if args.cmd == "migrate-appdb":
        target = settings.app_db_mysql_database or settings.app_db_url
        copied = migrate_from(args.source, db)
        print(f"Copied into {target}: " + (", ".join(f"{t}={n}" for t, n in copied.items()) or "nothing found"))
        return 0

    if args.cmd == "import-login-history":
        from app.services.login_history import import_from_audit_log
        print(f"Imported {import_from_audit_log(db)} sign-in(s) from c360_audit_log into c360_login_history")
        return 0

    if args.cmd == "check-mapping":
        from app.db.business import ReadOnlyDB
        from app.services.mapping import load_mapping, validate_against_db
        mapping = load_mapping(settings.schema_mapping_path)
        rdb = ReadOnlyDB(settings)
        rdb.start()
        try:
            rep = validate_against_db(mapping, rdb.select, settings.db_name)
        finally:
            rdb.stop()
        print(f"mapping status: {mapping.status}")
        print("missing:", *(rep.missing or ["none"]), sep="\n  ")
        print("not index-leading (full-scan risk):", *(rep.unindexed or ["none"]), sep="\n  ")
        return 0 if rep.ok else 1

    with db.session() as ses:
        if args.cmd == "list-users":
            for u in ses.scalars(select(User).order_by(User.username)):
                print(f"{u.username:24} {u.role:11} {'active' if u.is_active else 'DISABLED':9} {u.display_name}")
            return 0
        uname = args.username.strip().lower()
        user = ses.scalar(select(User).where(User.username == uname))
        if args.cmd == "create-user":
            if user:
                print("User already exists", file=sys.stderr)
                return 1
            password = _generate_password() if args.generate_password else _prompt_password()
            ses.add(User(username=uname, display_name=args.name, role=args.role, password_hash=hash_password(password)))
            ses.commit()
            if args.generate_password:
                _save_credentials(Path(args.generate_password), uname, args.name, args.role, password)
                print(f"Created {uname} ({args.role}); password written to {args.generate_password}")
            else:
                print(f"Created {uname} ({args.role})")
            return 0
        if user is None:
            print("No such user", file=sys.stderr)
            return 1
        if args.cmd == "delete-user":
            uid, audits = user.id, ses.scalar(select(func.count(QAAudit.id)).where(QAAudit.auditor_id == user.id)) or 0
            ses.close()
            AuthService(db, settings).revoke_all_for_user(uid, reason=LOGOUT_USER_DELETED)
            with db.session() as s2:
                s2.execute(delete(SessionRow).where(SessionRow.user_id == uid))
                s2.execute(delete(User).where(User.id == uid))
                s2.commit()
            print(f"Deleted {uname}" + (f" (their {audits} QA audit(s) are kept)" if audits else ""))
            return 0
        if args.cmd == "set-role":
            user.role = args.role
        elif args.cmd == "set-name":
            user.display_name = " ".join(args.name.split())[:128]
        elif args.cmd == "set-password":
            user.password_hash = hash_password(_prompt_password())
        elif args.cmd == "disable-user":
            user.is_active = False
        elif args.cmd == "enable-user":
            user.is_active = True
        elif args.cmd == "unlock-user":
            user.locked_until = None
            user.failed_logins = 0
        ses.commit()
        if args.cmd in ("set-password", "disable-user"):
            AuthService(db, settings).revoke_all_for_user(user.id)
        print("Done")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
