"""Which folders under /home belong to the app on each server.

Home folders may hold personal files, so the agents may list /home but read inside it only in the app's folders:
- detected by vpsmon (not by the agent): the working folders of programs listening on a port, and the
  `directory=` / `WorkingDirectory=` of supervisord and systemd services, when they are under /home;
- plus the folders the user lists per server in settings (server > app folders).
"""
from __future__ import annotations

import posixpath
import time

from . import config, ssh

TTL_S = 600
# our own SSH session and system helpers, whose working folder is the SSH user's home: not the app
SKIP_PROGRAMS = {"sshd", "sh", "bash", "dash", "zsh", "fish", "sudo", "su", "ls", "cat", "readlink", "printf", "ps",
                 "grep", "sleep", "login", "agetty", "systemd", "(sd-pam)", "sd-pam", "tmux", "screen", "sftp-server"}
# Only programs that are clearly services count: ones listening on a TCP port (by pid, from ss), plus the folders
# named in supervisord programs (directory=) and systemd units (WorkingDirectory=). A user's terminal session or a
# stray long-running program does not open that user's home folder.
DETECT = ("sh -c 'for p in $(ss -tlnpH 2>/dev/null | grep -o \"pid=[0-9]*\" | cut -d= -f2 | sort -u); do "
          "printf \"%s|%s\\n\" \"$(cat /proc/$p/comm 2>/dev/null)\" \"$(readlink /proc/$p/cwd 2>/dev/null)\"; done; "
          "grep -rhs \"^directory *=\" /etc/supervisor 2>/dev/null; "
          "grep -rhs \"^WorkingDirectory=\" /etc/systemd/system /lib/systemd/system 2>/dev/null'")
_cache: dict[str, tuple[float, list[str]]] = {}


def _home_folder(path: str) -> str | None:
    path = path.strip().strip("'\"")
    if not path.startswith("/home/") or ".." in path.split("/"):
        return None
    p = posixpath.normpath(path)
    return p if p.count("/") >= 2 else None        # never /home itself


def parse(output: str) -> list[str]:
    found: set[str] = set()
    for line in output.splitlines():
        line = line.strip()
        if "|" in line and not line.startswith(("directory", "WorkingDirectory")):
            prog, _, cwd = line.partition("|")
            if prog in SKIP_PROGRAMS:
                continue
            f = _home_folder(cwd)
        elif line.startswith("directory") and "=" in line:
            f = _home_folder(line.split("=", 1)[1])
        elif line.startswith("WorkingDirectory="):
            f = _home_folder(line.split("=", 1)[1].lstrip("-"))
        else:
            f = None
        if f:
            found.add(f)
    return sorted(found)


async def detect(vps: str) -> list[str]:
    for cmd in ("sudo -n " + DETECT, DETECT):
        try:
            r = await ssh.run(vps, cmd, timeout=30)
        except Exception:
            continue
        out = r.stdout if hasattr(r, "stdout") else str(r)
        if out and ("|" in out or "irectory" in out):
            return parse(out)
    return []


def configured(vps: str) -> list[str]:
    try:
        return list(config.load().get_vps(vps).app_folders)
    except KeyError:
        return []


async def get(vps: str) -> list[str]:
    """The app folders under /home for this server: configured ones plus detected ones (cached 10 minutes)."""
    hit = _cache.get(vps)
    if hit is None or time.time() - hit[0] > TTL_S:
        hit = (time.time(), await detect(vps))
        _cache[vps] = hit
    return sorted(set(configured(vps)) | set(hit[1]))


def clear() -> None:
    _cache.clear()
