"""Which folders under /home belong to the app on each server.

Home folders may hold personal files, so the agents may list /home but read inside it only in the app's folders:
- detected by vpsmon (not by the agent): the working folders of programs listening on a port, the
  `directory=` / `WorkingDirectory=` of supervisord and systemd services, and for containers the compose project
  folder and the host folders mounted into them, when they are under /home;
- plus the folders the user lists per server in settings (server > app folders).
"""
from __future__ import annotations

import posixpath
import re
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
# Containers: a non-root login user can't see the pids of root's processes in ss, so containers are found through
# docker itself (sudo if allowed, else the docker group): the compose project folder (where the compose file and
# usually the code are) and the host folders bind-mounted into the containers.
_DOCKER_FMT = ('{{with index .Config.Labels "com.docker.compose.project.working_dir"}}docker|{{.}}{{"\\n"}}{{end}}'
               '{{range .Mounts}}{{if eq .Type "bind"}}docker|{{.Source}}{{"\\n"}}{{end}}{{end}}')
# the first form that works and lists containers: sudo docker, docker (docker group), then the same with podman
DOCKER_DETECT = ("for d in 'sudo -n docker' docker 'sudo -n podman' podman; do "
                 "ids=$($d ps -q 2>/dev/null) && [ -n \"$ids\" ] && "
                 f"$d inspect --format '{_DOCKER_FMT}' $ids 2>/dev/null && break; done; true")
# host folders mounted into a container that hold keys or credentials are never app folders
SECRET_MOUNT = re.compile(r"(?i)/(?:\.ssh|\.gnupg|\.aws|\.docker|\.kube|\.config/gcloud|secrets?|private|certs?|"
                          r"keys?|credentials?)(?:/|$)")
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
            if prog in SKIP_PROGRAMS or (prog == "docker" and SECRET_MOUNT.search(cwd.strip())):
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
    found: set[str] = set()
    for cmd in ("sudo -n " + DETECT, DETECT):
        try:
            r = await ssh.run(vps, cmd, timeout=30)
        except Exception:
            continue
        out = r.stdout if hasattr(r, "stdout") else str(r)
        if out and ("|" in out or "irectory" in out):
            found.update(parse(out))
            break
    try:
        r = await ssh.run(vps, DOCKER_DETECT, timeout=30)
        out = r.stdout if hasattr(r, "stdout") else ""
        found.update(parse("\n".join(l for l in (out or "").splitlines() if l.startswith("docker|"))))
    except Exception:
        pass
    return sorted(found)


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
