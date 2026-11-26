"""Server status for the dashboard: SSH reachable, OS, Prometheus 'up' counts. Checked every 5 minutes."""
from __future__ import annotations

import asyncio
import json
import logging

from . import config, db, prom, ssh

log = logging.getLogger("vpsmon.status")
INTERVAL_S = 300


async def check(name: str, up: dict | None = None) -> dict:
    cfg = config.load()
    v = cfg.get_vps(name)
    ok, err, os_name = False, None, None
    try:
        r = await ssh.run(name, "cat /etc/os-release", timeout=20)
        ok = r.exit_status == 0
        for line in r.stdout.splitlines():
            if line.startswith("PRETTY_NAME="):
                os_name = line.split("=", 1)[1].strip().strip('"')
        if not ok:
            err = r.stderr.strip()[:300]
    except Exception as e:
        err = str(e)[:300]
    if up is None:
        try:
            up = await prom.up_by_host()
        except Exception:
            up = {}
    pu = up.get(v.ip) or up.get(v.name)
    if pu is None and v.ip in ("127.0.0.1", "::1"):
        pu = up.get("localhost")
    db.execute("""INSERT INTO vps_status(name, ssh_ok, ssh_error, checked_at, os, prometheus_up) VALUES(?,?,?,?,?,?)
                  ON CONFLICT(name) DO UPDATE SET ssh_ok=excluded.ssh_ok, ssh_error=excluded.ssh_error,
                  checked_at=excluded.checked_at, os=excluded.os, prometheus_up=excluded.prometheus_up""",
               (name, int(ok), err, db.now(), os_name, json.dumps(pu) if pu else None))
    return row(name)


def row(name: str) -> dict:
    v = config.load().get_vps(name)
    s = db.one("SELECT * FROM vps_status WHERE name=?", (name,)) or {}
    return {"name": v.name, "ip": v.ip, "notes": v.notes,
            "ssh_ok": None if s.get("ssh_ok") is None else bool(s["ssh_ok"]), "ssh_error": s.get("ssh_error"),
            "checked_at": s.get("checked_at"), "os": s.get("os"),
            "prometheus_up": json.loads(s["prometheus_up"]) if s.get("prometheus_up") else None,
            "last_discovery": s.get("last_discovery")}


async def check_all() -> None:
    try:
        up = await prom.up_by_host()
    except Exception:
        up = {}
    await asyncio.gather(*(check(v.name, up) for v in config.load().vps), return_exceptions=True)


async def loop() -> None:
    while True:
        try:
            await check_all()
        except Exception:
            log.exception("status check failed")
        await asyncio.sleep(INTERVAL_S)
