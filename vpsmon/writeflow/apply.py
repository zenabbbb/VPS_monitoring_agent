"""The write flow for config log changes on servers (read-write mode, no human approval):

1. the agent proposes commands, explanation, test and health-check commands
2. effects.analyze(): code-only check + hard blocks; written files must have been read first
3. dry run on local copies of the files in bubblewrap -> exact diff
4. Jev gate (3 questions, limits from settings)
5. backup -> edits -> test -> reloads -> wait 30 s -> health check; any failure restores the backup
6. recorded in the activity log, with Undo
"""
from __future__ import annotations

import asyncio
import difflib
import posixpath
import shlex
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .. import config, db, readallow, sandbox, ssh
from ..secretfilter import mask
from ..shellparse import SimpleCommand, parse
from . import effects as effects_mod
from . import jev

HEALTH_WAIT_S = 30
MAX_FETCH = 2 * 1024 * 1024
EDIT_NAMES = {"sed", "tee", "cp", "mkdir", "touch", "ln", "echo", "printf", "cat"}


@dataclass
class Group:
    """One pipeline (or single command) rebuilt from the parse tree."""
    cmds: list[SimpleCommand]
    kind: str  # edit | service | read | perm

    def text(self, path_map=None) -> str:
        segs, bodies = [], []
        for c in self.cmds:
            argv = list(c.argv)
            if path_map:
                argv = _map_args(c, path_map)
            seg = shlex.join(argv)
            if c.sudo and not path_map:
                seg = "sudo -n " + seg
            for r in c.redirects:
                if r.type == "<<":
                    tag = f"VPSMON_EOF_{len(bodies)}"
                    seg += f" <<'{tag}'"
                    bodies.append((tag, r.heredoc or ""))
                elif r.type in (">>", ">", "<") and r.target:
                    tgt = path_map(r.target) if (path_map and r.target.startswith("/")) else r.target
                    if r.target == "/dev/null":
                        tgt = "/dev/null"
                    seg += f" {'' if r.fd is None else r.fd}{r.type} {shlex.quote(tgt)}"
            segs.append(seg)
        out = " | ".join(segs)
        for tag, body in bodies:
            out += "\n" + body + tag
        return out


def _map_args(c: SimpleCommand, pm) -> list[str]:
    n, argv = c.name, list(c.argv)
    if n in ("echo", "printf"):
        return argv
    out = [argv[0]]
    script_seen = False
    for a in argv[1:]:
        if n == "sed" and not a.startswith("-") and not script_seen and not any(x in ("-e", "--expression") for x in argv):
            script_seen = True
            out.append(a)
            continue
        out.append(pm(a) if a.startswith("/") else a)
    return out


def _groups(commands: list[str]) -> list[Group]:
    groups: list[Group] = []
    for line in commands:
        cur: list[SimpleCommand] = []
        for c in parse(line).commands:
            cur.append(c)
            if not c.piped_out:
                groups.append(Group(cur, _kind(cur)))
                cur = []
    return groups


def _kind(cmds: list[SimpleCommand]) -> str:
    probe = effects_mod.Effects()
    for c in cmds:
        effects_mod._classify(c, probe, None)
    if probe.services:
        return "service"
    if probe.write_targets or probe.dirs_created or probe.links_created:
        return "edit"
    if probe.permissions:
        return "perm"
    return "read"


def _shape(cmds: list[SimpleCommand]) -> list:
    return [(c.argv, [(r.type, r.target, r.heredoc) for r in c.redirects], c.piped_in, c.piped_out) for c in cmds]


def roundtrip_problem(commands: list[str]) -> str | None:
    """What runs must be exactly what was checked: rebuild every command the way it will be sent to the
    server, parse it again, and compare. Any difference blocks the change."""
    for g in _groups(commands):
        again = parse(g.text())
        if again.problems or _shape(again.commands) != _shape(g.cmds):
            return (f"the command {g.text().splitlines()[0][:200]!r} would not run exactly as checked; "
                    "write it with simpler quoting (for multi-line text use tee -a FILE <<'EOF')")
    return None


@dataclass
class Outcome:
    status: str                      # blocked | applied | failed | restored
    message: str
    effects: dict = field(default_factory=dict)
    diff: str = ""
    jev: dict | None = None
    change_id: int | None = None


def _unified(path: str, before: str | None, after: str | None) -> str:
    a = [] if before is None else before.splitlines(keepends=True)
    b = [] if after is None else after.splitlines(keepends=True)
    return "".join(difflib.unified_diff(a, b, fromfile="/dev/null" if before is None else f"a{path}",
                                        tofile=f"b{path}", n=3))


async def _fetch(vps: str, path: str) -> str | None:
    """Exact file contents (unmasked, for the local dry run only). None if the file does not exist."""
    r = await ssh.run(vps, f"sudo -n test -f {shlex.quote(path)} && sudo -n cat -- {shlex.quote(path)}", raw=True)
    if r.exit_status == 0:
        if len(r.stdout) > MAX_FETCH:
            raise RuntimeError(f"{path} is larger than 2 MB")
        return r.stdout
    if "password is required" in r.stderr or "sudo:" in r.stderr:
        raise RuntimeError("the SSH user needs passwordless sudo for writes (sudo -n failed): " + r.stderr.strip()[:200])
    return None


async def _dir_exists(vps: str, path: str) -> bool:
    r = await ssh.run(vps, f"test -d {shlex.quote(path)}", raw=True)
    return r.exit_status == 0


def _seen_ok(path: str, exists: bool, seen: set[str]) -> bool:
    """Existing file: its content must have been read. New file: its folder must have been listed, or a file in
    that folder read."""
    if exists:
        return "f:" + path in seen
    parent = posixpath.dirname(path)
    return "d:" + parent in seen or any(x.startswith("f:") and posixpath.dirname(x[2:]) == parent for x in seen)


async def dry_run(vps: str, commands: list[str], eff: effects_mod.Effects, seen: set[str]) -> tuple[str, dict, list[str]]:
    """Returns (masked diff, {path: original or None}, problems)."""
    problems: list[str] = []
    originals: dict[str, str | None] = {}
    for p in eff.write_targets:
        originals[p] = await _fetch(vps, p)
        if not _seen_ok(p, originals[p] is not None, seen):
            problems.append(f"{p} was not read in this run: read its content (cat/head/sed -n) with ssh_read before "
                            "changing it; for a new file, list its folder first")
        if originals[p] is None and not await _dir_exists(vps, posixpath.dirname(p)):
            if posixpath.dirname(p) not in eff.dirs_created:
                problems.append(f"folder {posixpath.dirname(p)} does not exist on {vps}")
    for link in eff.links_created:
        lp = link.split(" -> ")[0]
        r = await ssh.run(vps, f"test -e {shlex.quote(lp)} || test -L {shlex.quote(lp)}", raw=True)
        if r.exit_status == 0:
            problems.append(f"{lp} already exists; vpsmon only creates links that do not exist yet")
    reads = {}
    for p in eff.files_read:
        if p.startswith("/") and p not in originals:
            reads[p] = await _fetch(vps, p)
            if reads[p] is None:
                problems.append(f"{p} does not exist on {vps}")
    if problems:
        return "", originals, problems
    with tempfile.TemporaryDirectory(prefix="vpsmon-dry-") as d:
        root = Path(d)
        for p, content in list(originals.items()) + list(reads.items()):
            local = root / "root" / p.lstrip("/")
            local.parent.mkdir(parents=True, exist_ok=True)
            if content is not None:
                local.write_text(content)
        for p in eff.write_targets:
            (root / "root" / posixpath.dirname(p).lstrip("/")).mkdir(parents=True, exist_ok=True)

        def pm(path: str) -> str:
            return "/scratch/root" + path

        for g in _groups(commands):
            if g.kind != "edit":
                continue
            r = await sandbox.run_in_scratch(root, g.text(path_map=pm))
            if r.exit_code != 0:
                return "", originals, [f"dry run failed for: {g.text()[:300]}\n{r.text(2000)}"]
        diffs = []
        for p in eff.write_targets:
            local = root / "root" / p.lstrip("/")
            after = local.read_text() if local.exists() else None
            if after != originals.get(p):
                diffs.append(_unified(p, originals.get(p), after))
    diff = mask("".join(diffs))
    if not diff.strip():
        problems.append("the commands change nothing (empty diff)")
    return diff, originals, problems


def _ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _strict(cmd: str) -> str:
    """Run with pipefail so a failure early in a pipe (e.g. sed ... | tee) is not hidden by the last command."""
    return f"bash -o pipefail -c {shlex.quote(cmd)}"


async def _hashes(vps: str, files: list[str]) -> dict[str, str]:
    if not files:
        return {}
    r = await ssh.run(vps, "sudo -n sha256sum -- " + " ".join(shlex.quote(f) for f in files), raw=True)
    out = {}
    for line in r.stdout.splitlines():
        h, _, path = line.partition("  ")
        if path:
            out[path] = h
    return out


async def _sh(vps: str, cmd: str, timeout: int = 60) -> tuple[bool, str]:
    head = f"$ {cmd.splitlines()[0][:400]}\n"
    try:
        r = await ssh.run(vps, cmd, timeout=timeout)
    except Exception as e:  # connection lost, timeout...: a failure, so the caller restores instead of crashing
        return False, head + f"[error] {type(e).__name__}: {e}"
    return r.exit_status == 0, head + r.text(4000)


async def _restore(vps: str, backups: dict[str, str], created: list[str], links: list[str], dirs: list[str],
                   reloads: list[str]) -> tuple[bool, str]:
    log, ok_all = [], True
    for path, bak in backups.items():
        ok, out = await _sh(vps, f"sudo -n cp -a -- {shlex.quote(bak)} {shlex.quote(path)}")
        ok_all &= ok
        log.append(out)
    for path in created + links:
        ok, out = await _sh(vps, f"sudo -n rm -f -- {shlex.quote(path)}")
        ok_all &= ok
        log.append(out)
    for d in reversed(dirs):
        ok, out = await _sh(vps, f"sudo -n rmdir -- {shlex.quote(d)}")
        log.append(out)
    for r in reloads:
        ok, out = await _sh(vps, r)
        ok_all &= ok
        log.append(out)
    return ok_all, "\n".join(log)


async def run_flow(*, vps: str, service: str, purpose: str, explanation: str, commands: list[str], test_command: str,
                   health_check_command: str, seen: set[str], suggestion_id: int | None) -> Outcome:
    cfg = config.load()
    extra = cfg.ssh.extra_read_commands
    # 2. code-only check
    eff = effects_mod.analyze(commands, extra)
    for label, cmd in (("test_command", test_command), ("health_check_command", health_check_command)):
        ok, why = readallow.check(cmd, extra)
        if not ok:
            eff.blocked.append(f"{label} is not an allowed read command: {why}")
    if not eff.write_targets and not eff.dirs_created and not eff.links_created:
        eff.blocked.append("no file is changed; there is nothing to apply")
    if eff.blocked:
        return Outcome("blocked", "Blocked by the command check:\n- " + "\n- ".join(eff.blocked), eff.as_dict())
    mismatch = roundtrip_problem(commands)
    if mismatch:
        return Outcome("blocked", f"Blocked: {mismatch}", eff.as_dict())
    # 3. dry run
    try:
        diff, originals, problems = await dry_run(vps, commands, eff, seen)
    except Exception as e:
        return Outcome("blocked", f"Dry run could not start: {e}", eff.as_dict())
    eff.files_created = [p for p, c in originals.items() if c is None]
    eff.files_written = [p for p, c in originals.items() if c is not None]
    if problems:
        return Outcome("blocked", "Blocked by the dry run:\n- " + "\n- ".join(problems), eff.as_dict(), diff)
    # 4. Jev
    if cfg.jev.enabled:
        verdict = await jev.check_config_write(vps=vps, service=service, commands=commands, test_command=test_command,
                                               health_check_command=health_check_command, effects_plain=eff.plain(),
                                               diff=diff)
    else:
        verdict = jev.Verdict(True, {}, ["Jev is turned off; checked by code only"], extra={"skipped": True})
    if not verdict.passed:
        return Outcome("blocked", "Blocked by Jev:\n- " + "\n- ".join(verdict.reasons), eff.as_dict(), diff, verdict.as_dict())
    # 5. apply. The change is recorded as 'applying' BEFORE anything touches the server, and updated after every
    # step, so a crash or restart mid-change can always be found and restored (see recover_interrupted).
    groups = _groups(commands)
    edits = [_strict(g.text()) for g in groups if g.kind == "edit"]
    perms = [_strict(g.text()) for g in groups if g.kind == "perm"]
    reloads = [_strict(g.text()) for g in groups if g.kind == "service"]
    links = [l.split(" -> ")[0] for l in eff.links_created]
    new_dirs = [d for d in eff.dirs_created if not await _dir_exists(vps, d)]
    change_id = _record_start(vps, service, suggestion_id, commands, eff, diff, verdict, reloads, links, new_dirs)
    backups: dict[str, str] = {}
    log: list[str] = []
    step = "starting"

    def progress(new_step: str) -> None:
        nonlocal step
        step = new_step
        _update(change_id, step=step, backups=backups, output=log)

    async def fail(msg: str) -> Outcome:
        ok, rlog = await _restore(vps, backups, eff.files_created, links, new_dirs, reloads)
        log.append("--- restore ---\n" + rlog)
        status = "restored" if ok else "failed"
        text = msg + (" The backup was restored." if ok else " RESTORE ALSO FAILED: check the server now.")
        _update(change_id, status=status, step=step, backups=backups, output=log)
        return Outcome(status, text + "\n\n" + "\n".join(log)[-6000:], eff.as_dict(), diff, verdict.as_dict(),
                       change_id=change_id)

    try:
        bak_root = f"{BACKUP_ROOT}/{change_id}"
        for p in eff.files_written:
            bak = f"{bak_root}{p}"
            ok, out = await _sh(vps, f"sudo -n mkdir -p -- {shlex.quote(posixpath.dirname(bak))} && "
                                     f"sudo -n cp -a -- {shlex.quote(p)} {shlex.quote(bak)}")
            log.append(out)
            if not ok:
                return await fail("Backup failed; the change was not applied.")
            backups[p] = bak
            progress("backups")
        progress("edits")
        for cmd in edits + perms:
            ok, out = await _sh(vps, cmd)
            log.append(out)
            progress("edits")
            if not ok:
                return await fail("A command failed.")
        progress("test")
        ok, out = await _sh(vps, test_command)
        log.append(out)
        if not ok:
            return await fail("The test command failed.")
        progress("reload")
        for cmd in reloads:
            ok, out = await _sh(vps, cmd)
            log.append(out)
            if not ok:
                return await fail("Reload failed.")
        progress("health wait")
        await asyncio.sleep(HEALTH_WAIT_S)
        ok, out = await _sh(vps, health_check_command)
        log.append(out)
        if not ok:
            return await fail(f"The health check failed {HEALTH_WAIT_S} s after the change.")
        after = await _hashes(vps, eff.files_written + eff.files_created)
        _update(change_id, status="applied", step="done", backups=backups, output=log, after=after)
        return Outcome("applied", "Applied. Test and health check passed.", eff.as_dict(), diff, verdict.as_dict(),
                       change_id=change_id)
    except asyncio.CancelledError:
        # normal shutdown in the middle of a change: put the server back, record it, then stop
        log.append("--- vpsmon is stopping: restoring ---")
        try:
            await asyncio.shield(fail("vpsmon stopped during the change."))
        except Exception:
            pass
        raise


BACKUP_ROOT = "/var/backups/vpsmon"


def _record_start(vps, service, suggestion_id, commands, eff, diff, verdict, reloads, links, new_dirs) -> int:
    summary = "; ".join(eff.plain())[:300]
    info = {"backups": {}, "created": eff.files_created, "links": links, "dirs": new_dirs, "after": {},
            "step": "starting", "planned_backups": {p: f"{BACKUP_ROOT}/<id>{p}" for p in eff.files_written}}
    return db.execute(
        """INSERT INTO changes(suggestion_id, vps, service, status, summary, commands, effects, diff, jev, output,
                               backups, reload_commands, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (suggestion_id, vps, service, "applying", summary, db.j(commands), db.j(eff.as_dict()), diff,
         db.j(verdict.as_dict()), "", db.j(info), db.j(reloads), db.now()))


def _update(change_id: int, *, status: str | None = None, step: str | None = None, backups: dict | None = None,
            output: list[str] | None = None, after: dict | None = None) -> None:
    row = db.one("SELECT backups FROM changes WHERE id=?", (change_id,))
    info = db.unj(row["backups"]) if row else {}
    info = info or {}
    if backups is not None:
        info["backups"] = dict(backups)
    if step is not None:
        info["step"] = step
    if after is not None:
        info["after"] = after
    sets, args = ["backups=?"], [db.j(info)]
    if status is not None:
        sets.append("status=?")
        args.append(status)
    if output is not None:
        sets.append("output=?")
        args.append(mask("\n".join(output))[-20000:])
    db.execute(f"UPDATE changes SET {', '.join(sets)} WHERE id=?", [*args, change_id])


def recover_interrupted() -> list[int]:
    """At service start: changes still 'applying' were cut off by a crash or restart. Mark them 'interrupted' (the
    user can Restore them) and mark their suggestions failed."""
    ids = []
    for r in db.query("SELECT id, suggestion_id FROM changes WHERE status='applying'"):
        db.execute("UPDATE changes SET status='interrupted' WHERE id=?", (r["id"],))
        if r["suggestion_id"]:
            db.execute("UPDATE log_suggestions SET status='failed', block_reason=?, updated_at=? WHERE id=?",
                       ("vpsmon stopped during the change; restore it from the Activity page", db.now(),
                        r["suggestion_id"]))
        ids.append(r["id"])
    return ids


async def restore_interrupted(change_id: int) -> dict:
    """Put the server back for a change that was cut off. Only backups that really exist are copied back; files and
    links vpsmon planned to create are removed; reloads run again."""
    ch = db.one("SELECT * FROM changes WHERE id=?", (change_id,))
    if ch is None:
        raise KeyError("no such change")
    if ch["status"] not in ("interrupted", "failed"):
        raise ValueError(f"only interrupted or failed changes can be restored here (this one is {ch['status']})")
    info = db.unj(ch["backups"]) or {}
    vps = ch["vps"]
    backups = {}
    for path, bak in (info.get("backups") or {}).items():
        r = await ssh.run(vps, f"sudo -n test -f {shlex.quote(bak)}", raw=True)
        if r.exit_status == 0:
            backups[path] = bak
    links = []
    for lp in info.get("links", []):
        r = await ssh.run(vps, f"test -L {shlex.quote(lp)}", raw=True)
        if r.exit_status == 0:
            links.append(lp)
    ok, out = await _restore(vps, backups, info.get("created", []), links, info.get("dirs", []),
                             db.unj(ch["reload_commands"]) or [])
    db.execute("UPDATE changes SET status=?, undo_output=?, undone_at=? WHERE id=?",
               ("restored" if ok else ch["status"], mask(out)[-20000:], db.now() if ok else None, change_id))
    if not ok:
        raise RuntimeError("restore failed:\n" + out[-3000:])
    return db.one("SELECT * FROM changes WHERE id=?", (change_id,))  # type: ignore[return-value]


async def undo(change_id: int) -> dict:
    ch = db.one("SELECT * FROM changes WHERE id=?", (change_id,))
    if ch is None:
        raise KeyError("no such change")
    if ch["status"] != "applied":
        raise ValueError(f"only applied changes can be undone (this one is {ch['status']})")
    info = db.unj(ch["backups"]) or {}
    expected = info.get("after") or {}
    if expected:
        now = await _hashes(ch["vps"], list(expected))
        changed = [p for p, h in expected.items() if now.get(p) != h]
        if changed:
            raise ValueError("these files changed after vpsmon's change, so undo would overwrite newer edits: "
                             + ", ".join(changed) + ". Restore them by hand from the backups listed on this page.")
    ok, out = await _restore(ch["vps"], info.get("backups", {}), info.get("created", []), info.get("links", []),
                             info.get("dirs", []), db.unj(ch["reload_commands"]) or [])
    status = "undone" if ok else "applied"
    db.execute("UPDATE changes SET status=?, undo_output=?, undone_at=? WHERE id=?",
               (status, mask(out)[-20000:], db.now() if ok else None, change_id))
    if ok and ch["suggestion_id"]:
        db.execute("UPDATE log_suggestions SET status='undone', updated_at=? WHERE id=?", (db.now(), ch["suggestion_id"]))
    if not ok:
        raise RuntimeError("undo failed:\n" + out[-3000:])
    return db.one("SELECT * FROM changes WHERE id=?", (change_id,))  # type: ignore[return-value]
