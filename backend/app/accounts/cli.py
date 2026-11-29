"""Admin commands for accounts (run from the backend folder, or inside the container).

Create the first doctor, or any account:
    python -m app.accounts.cli create-user --email doc@example.com --name "Dr Doc" --role doctor

Reset a forgotten password (there is no email-based reset). Their other sessions are signed out:
    python -m app.accounts.cli set-password --email someone@example.com

Read the audit log of sign-ins, password changes and doctor access to patient data:
    python -m app.accounts.cli audit --limit 50
"""
import argparse
import getpass
import sqlite3
import sys

from . import audit, db, security
from .history import now_iso


def _password(args) -> str:
    password = args.password or getpass.getpass(f"Password (min {security.MIN_PASSWORD_LENGTH} characters): ")
    problem = security.password_problem(password, args.email, getattr(args, "name", "") or "")
    if problem:
        print(problem, file=sys.stderr)
        raise SystemExit(2)
    return password


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-user", help="create a patient or doctor account")
    c.add_argument("--email", required=True)
    c.add_argument("--name", required=True)
    c.add_argument("--role", choices=["patient", "doctor"], default="patient")
    c.add_argument("--password", help="omit to be prompted")
    s = sub.add_parser("set-password", help="set a new password for an existing account")
    s.add_argument("--email", required=True)
    s.add_argument("--password", help="omit to be prompted")
    a = sub.add_parser("audit", help="show recent security events")
    a.add_argument("--limit", type=int, default=50)
    args = p.parse_args(argv)

    if args.cmd == "audit":
        db.init_db()
        for row in audit.recent(args.limit):
            print(f"{row['ts']}  {row['action']:<22} actor={row['actor_id'] or '-':<5} target={row['target'] or '-'}  ip={row['ip'] or '-'}")
        return 0

    try:
        password = _password(args)
    except SystemExit as e:
        return int(e.code)
    db.init_db()
    email = args.email.strip().lower()

    if args.cmd == "create-user":
        try:
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO users (email, name, role, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                    (email, args.name.strip(), args.role, security.hash_password(password), now_iso()),
                )
        except sqlite3.IntegrityError:
            print("An account with that email already exists.", file=sys.stderr)
            return 1
        audit.record("admin_user_created", target=f"{args.role}:{email}", ip="cli")
        print(f"Created {args.role} account for {email}.")
        return 0

    with db.connect() as conn:
        cur = conn.execute("UPDATE users SET password_hash = ? WHERE email = ?", (security.hash_password(password), email))
    if cur.rowcount == 0:
        print("No account with that email.", file=sys.stderr)
        return 1
    security.clear_failures(email)
    audit.record("admin_password_set", target=email, ip="cli")
    print(f"Password updated for {email}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
