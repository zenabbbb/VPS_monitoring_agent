"""Log suggestions: config log changes (applied by the write flow in read-write mode) and code logging
patches (always just offered to the developer, never applied by us)."""
from __future__ import annotations

import subprocess
import tempfile

from . import config, db, paths
from .writeflow import apply as applymod
from .writeflow import effects as effects_mod
from .writeflow import jev

LIGHT_FIELDS = "id, kind, status, title, vps, service, reason, created_at, updated_at"


def _get(sid: int) -> dict | None:
    r = db.one("SELECT * FROM log_suggestions WHERE id=?", (sid,))
    if r is None:
        return None
    for k in ("commands", "effects", "jev"):
        r[k] = db.unj(r[k])
    r["change_ids"] = [c["id"] for c in db.query("SELECT id FROM changes WHERE suggestion_id=? ORDER BY id", (sid,))]
    return r


get = _get


def list_(status: str | None = None, kind: str | None = None) -> list[dict]:
    sql, args = f"SELECT {LIGHT_FIELDS} FROM log_suggestions WHERE 1=1", []
    if status:
        sql += " AND status=?"
        args.append(status)
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    return db.query(sql + " ORDER BY id DESC", args)


def _start(kind: str, revises: int | None, fields: dict, run_id: int | None) -> tuple[int | None, str | None]:
    """Create or revise a suggestion. Returns (id, error)."""
    max_attempts = config.load().jev.max_attempts
    now = db.now()
    if revises:
        old = db.one("SELECT * FROM log_suggestions WHERE id=?", (revises,))
        if old is None or old["kind"] != kind:
            return None, f"no {kind} suggestion {revises}"
        if old["status"] != "blocked":
            return None, f"suggestion {revises} is {old['status']}; only blocked ones can be revised"
        if old["attempts"] >= max_attempts:
            return None, f"suggestion {revises} already had {old['attempts']} attempts (max {max_attempts}); give up on it"
        sets = ", ".join(f"{k}=?" for k in fields)
        db.execute(f"UPDATE log_suggestions SET {sets}, attempts=attempts+1, status='proposed', block_reason=NULL, "
                   f"updated_at=? WHERE id=?", [*fields.values(), now, revises])
        return revises, None
    cols = ", ".join(fields)
    marks = ", ".join("?" * len(fields))
    sid = db.execute(f"INSERT INTO log_suggestions(kind, status, attempts, run_id, created_at, updated_at, {cols}) "
                     f"VALUES(?, 'proposed', 1, ?, ?, ?, {marks})", [kind, run_id, now, now, *fields.values()])
    return sid, None


def _finish(sid: int, **fields) -> None:
    sets = ", ".join(f"{k}=?" for k in fields)
    db.execute(f"UPDATE log_suggestions SET {sets}, updated_at=? WHERE id=?",
               [*(db.j(v) if isinstance(v, (dict, list)) else v for v in fields.values()), db.now(), sid])


async def suggest_config(*, run_id: int | None, vps: str, service: str, title: str, reason: str, commands: list[str],
                         explanation: str, test_command: str, health_check_command: str, seen: set[str],
                         revises: int | None = None) -> str:
    cfg = config.load()
    cfg.get_vps(vps)
    sid, err = _start("config", revises, {"title": title, "vps": vps, "service": service, "reason": reason,
                                          "commands": db.j(commands), "explanation": explanation}, run_id)
    if err:
        return f"ERROR: {err}"
    assert sid is not None
    if cfg.access_mode == "read_only":
        eff = effects_mod.analyze(commands, cfg.ssh.extra_read_commands)
        if eff.blocked:
            _finish(sid, status="blocked", effects=eff.as_dict(), block_reason="\n".join(eff.blocked))
            return (f"Suggestion {sid} saved as BLOCKED (read-only mode, nothing runs). Our command check says:\n- "
                    + "\n- ".join(eff.blocked) + f"\nRevise it with revises={sid} if the commands can be fixed.")
        _finish(sid, effects=eff.as_dict())
        return (f"Suggestion {sid} saved. Read-only mode: it is shown to the user and never applied. "
                f"Parsed effects: {'; '.join(eff.plain())}")
    out = await applymod.run_flow(vps=vps, service=service, purpose=f"{title}. {reason}", explanation=explanation,
                                  commands=commands, test_command=test_command,
                                  health_check_command=health_check_command, seen=seen, suggestion_id=sid)
    status = {"blocked": "blocked", "applied": "applied", "restored": "failed", "failed": "failed"}[out.status]
    _finish(sid, status=status, effects=out.effects, diff=out.diff or None, jev=out.jev,
            block_reason=out.message if out.status == "blocked" else None)
    left = cfg.jev.max_attempts - (db.one("SELECT attempts FROM log_suggestions WHERE id=?", (sid,)) or {"attempts": 0})["attempts"]
    tail = ""
    if out.status == "blocked":
        tail = (f"\nYou may revise it with revises={sid} ({left} attempts left), or drop it." if left > 0
                else "\nNo attempts left for this suggestion.")
    elif out.status == "applied":
        tail = "\nAdd or update the log_source node for this log in the graph."
    return f"Suggestion {sid}: {out.status.upper()}.\n{out.message}{tail}"


async def suggest_code(*, run_id: int | None, service: str, title: str, reason: str, patch: str,
                       revises: int | None = None) -> str:
    if not patch.endswith("\n"):
        patch += "\n"
    with tempfile.NamedTemporaryFile("w", suffix=".patch", delete=False) as f:
        f.write(patch)
        pfile = f.name
    chk = subprocess.run(["git", "-C", str(paths.repo_dir()), "apply", "--check", "--verbose", pfile],
                         capture_output=True, text=True)
    if chk.returncode != 0:
        return ("ERROR: the patch does not apply to the current code copy (git apply --check):\n"
                + chk.stderr[-2000:] + "\nUse paths relative to the repo root (a/path b/path) and exact context lines.")
    stat = subprocess.run(["git", "-C", str(paths.repo_dir()), "apply", "--numstat", pfile], capture_output=True, text=True)
    sid, err = _start("code", revises, {"title": title, "service": service, "reason": reason, "patch": patch}, run_id)
    if err:
        return f"ERROR: {err}"
    assert sid is not None
    verdict = await jev.check_code_patch(service=service, purpose=f"{title}. {reason}", patch=patch)
    effects = {"files": [l.split("\t")[2] for l in stat.stdout.splitlines() if l.count("\t") >= 2],
               "lines": stat.stdout.strip()}
    if not verdict.passed:
        _finish(sid, status="blocked", jev=verdict.as_dict(), effects=effects,
                block_reason="Blocked by Jev:\n- " + "\n- ".join(verdict.reasons))
        left = config.load().jev.max_attempts - (db.one("SELECT attempts FROM log_suggestions WHERE id=?", (sid,)) or {"attempts": 0})["attempts"]
        return (f"Code suggestion {sid}: BLOCKED by Jev:\n- " + "\n- ".join(verdict.reasons)
                + (f"\nYou may revise it with revises={sid} ({left} attempts left)." if left > 0 else ""))
    (paths.patches_dir() / f"{sid}.patch").write_text(patch)
    _finish(sid, status="proposed", jev=verdict.as_dict(), effects=effects)
    return f"Code suggestion {sid} saved. The developer can download and apply the patch. Jev scores: {verdict.scores}"


def export_markdown() -> str:
    lines = ["# Log suggestions", ""]
    for s in db.query("SELECT * FROM log_suggestions ORDER BY service, id"):
        lines.append(f"## #{s['id']} {s['title']} ({s['kind']}, {s['status']})")
        lines.append(f"- service: {s['service'] or '-'}" + (f", server: {s['vps']}" if s["vps"] else ""))
        lines.append(f"- why: {s['reason']}")
        if s["commands"]:
            lines += ["", "```bash", *db.unj(s["commands"]), "```"]
        if s["explanation"]:
            lines += ["", s["explanation"]]
        if s["diff"]:
            lines += ["", "```diff", s["diff"].rstrip(), "```"]
        if s["patch"]:
            lines += ["", "```diff", s["patch"].rstrip(), "```"]
        if s["block_reason"]:
            lines += ["", f"Blocked: {s['block_reason']}"]
        lines.append("")
    return "\n".join(lines)
