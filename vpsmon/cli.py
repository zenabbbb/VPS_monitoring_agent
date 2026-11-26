"""vpsmon command line: serve, create-user, reset-password, check."""
from __future__ import annotations

import argparse
import getpass
import logging
import sys


def main() -> None:
    p = argparse.ArgumentParser(prog="vpsmon")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the dashboard, API and MCP server")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    cu = sub.add_parser("create-user", help="add a dashboard user")
    cu.add_argument("username")
    rp = sub.add_parser("reset-password", help="set a user's password")
    rp.add_argument("username")
    sub.add_parser("check", help="check config, secrets, sandbox and code path")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from . import auth, config, db
    db.init()
    if a.cmd == "serve":
        import uvicorn
        host, port = a.host, a.port
        if config.exists():
            c = config.load()
            host, port = host or c.server.host, port or c.server.port
        uvicorn.run("vpsmon.main:app", host=host or "127.0.0.1", port=port or 8080, proxy_headers=True,
                    forwarded_allow_ips="127.0.0.1", log_level="info")
    elif a.cmd == "create-user":
        pw = getpass.getpass("Password: ")
        try:
            auth.create_user(a.username, pw)
        except ValueError as e:
            sys.exit(str(e))
        print("created")
    elif a.cmd == "reset-password":
        pw = getpass.getpass("New password: ")
        auth.check_password_rules(pw)
        n = db.one("SELECT id FROM users WHERE username=?", (a.username,))
        if not n:
            sys.exit("no such user")
        db.execute("UPDATE users SET password_hash=? WHERE id=?", (auth.hash_password(pw), n["id"]))
        db.execute("DELETE FROM sessions WHERE user_id=?", (n["id"],))
        print("password changed")
    elif a.cmd == "check":
        from pathlib import Path
        from . import sandbox, secrets_store
        ok = True
        if not config.exists():
            print("config: missing (finish the setup wizard in the dashboard)")
            sys.exit(1)
        c = config.load()
        print(f"config: ok ({len(c.vps)} servers, mode {c.access_mode})")
        print(f"codebase: {'ok' if Path(c.codebase_path).is_dir() else 'MISSING'} {c.codebase_path}")
        print(f"bubblewrap: {'ok' if sandbox.available() else 'MISSING (apt install bubblewrap)'}")
        names = secrets_store.names()
        for v in c.vps:
            has = secrets_store.ssh_key_name(v.name) in names
            ok &= has
            print(f"ssh key {v.name}: {'ok' if has else 'MISSING'}")
        for k in ("llm_api_key", "brave_api_key", "jev_token"):
            print(f"{k}: {'set' if k in names else 'not set'}")
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
