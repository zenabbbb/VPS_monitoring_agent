"""Step 2 of the write flow: work out, with code only, what a list of commands really does.

Output: the effects (files written/created, services reloaded, ...) and hard blocks.
Hard blocks (never sent to Jev): anything unreadable, deleting files, disk tools, users/passwords/SSH,
firewall, package installs. We also refuse what we cannot classify: if code cannot say what a command
does, nobody can promise it is safe.
"""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field

from .. import readallow
from ..sedscript import sed_danger
from ..shellparse import SimpleCommand, parse

DELETE = {"rm", "rmdir", "unlink", "shred", "truncate", "mv", "srm", "wipe"}
DISK = {"dd", "fdisk", "sfdisk", "cfdisk", "gdisk", "sgdisk", "parted", "wipefs", "mount", "umount", "swapon", "swapoff",
        "losetup", "lvremove", "lvcreate", "lvresize", "vgremove", "pvremove", "mdadm", "cryptsetup", "fsck", "e2fsck",
        "tune2fs", "resize2fs", "blkdiscard", "hdparm"}
USERS = {"useradd", "usermod", "userdel", "adduser", "deluser", "addgroup", "delgroup", "groupadd", "groupmod",
         "groupdel", "gpasswd", "passwd", "chpasswd", "chage", "visudo", "vipw", "vigr", "newusers", "chsh", "chfn",
         "ssh-keygen", "ssh-copy-id"}
FIREWALL = {"iptables", "ip6tables", "iptables-restore", "ip6tables-restore", "nft", "ufw", "firewall-cmd",
            "ebtables", "arptables"}
PACKAGES = {"apt", "apt-get", "aptitude", "dpkg", "yum", "dnf", "rpm", "zypper", "pacman", "apk", "snap", "flatpak",
            "pip", "pip3", "pipx", "npm", "yarn", "pnpm", "gem", "cargo", "go", "composer", "conda", "brew"}
POWER = {"reboot", "shutdown", "halt", "poweroff", "init", "telinit"}
EXEC = {"sh", "bash", "zsh", "dash", "ksh", "fish", "python", "python3", "perl", "ruby", "node", "php", "lua", "eval",
        "source", ".", "exec", "xargs", "env", "nohup", "setsid", "timeout", "nice", "ionice", "watch", "at", "batch",
        "busybox", "awk", "gawk", "mawk", "expect", "script", "su", "runuser", "doas", "pkexec", "chroot", "nsenter",
        "unshare", "systemd-run", "crontab", "vim", "vi", "nano", "emacs", "ed", "ex", "base64", "openssl", "xxd"}
NETWORK = {"curl", "wget", "nc", "ncat", "netcat", "socat", "ssh", "scp", "sftp", "rsync", "ftp", "telnet", "git"}
KILL = {"kill", "pkill", "killall", "skill"}
OTHER_DANGEROUS = {"chattr", "setfacl", "setcap", "modprobe", "insmod", "rmmod", "sysctl", "hostnamectl",
                   "timedatectl", "localectl", "update-alternatives", "update-rc.d"}

PROTECTED = [
    "/etc/passwd", "/etc/shadow", "/etc/group", "/etc/gshadow", "/etc/sudoers", "/etc/sudoers.d", "/etc/ssh",
    "/etc/pam.d", "/etc/security", "/etc/fstab", "/etc/crontab", "/etc/cron.d", "/etc/cron.daily", "/etc/cron.hourly",
    "/etc/cron.weekly", "/etc/cron.monthly", "/var/spool/cron", "/etc/profile", "/etc/profile.d", "/etc/environment",
    "/etc/bash.bashrc", "/etc/ld.so.preload", "/etc/ld.so.conf", "/etc/ld.so.conf.d", "/etc/hosts", "/etc/resolv.conf",
    "/etc/iptables", "/etc/nftables.conf", "/etc/ufw", "/etc/apt", "/etc/yum.repos.d", "/etc/sysctl.conf",
    "/etc/sysctl.d", "/etc/modprobe.d", "/etc/systemd/system.conf", "/etc/default/grub", "/boot", "/root", "/bin",
    "/sbin", "/usr/bin", "/usr/sbin", "/usr/lib", "/lib", "/lib64", "/usr/local/bin", "/usr/local/sbin", "/proc",
    "/sys", "/dev", "/var/lib/dpkg", "/var/lib/apt", "/etc/vpsmon", "/var/lib/vpsmon",
]

SERVICE_ACTIONS_OK = {"reload", "restart", "reload-or-restart", "try-restart", "try-reload-or-restart", "daemon-reload"}
SERVICE_ACTIONS_BLOCK = {"stop", "disable", "mask", "kill", "isolate", "poweroff", "reboot", "halt", "set-property",
                         "edit", "revert", "link", "preset", "set-default", "unmask", "enable", "start"}
GLOB = re.compile(r"[*?\[]")



@dataclass
class Effects:
    files_written: list[str] = field(default_factory=list)   # existing files changed
    files_created: list[str] = field(default_factory=list)   # new files (decided after checking the server)
    dirs_created: list[str] = field(default_factory=list)
    links_created: list[str] = field(default_factory=list)
    permissions: list[str] = field(default_factory=list)
    services: list[dict] = field(default_factory=list)       # {"action": "reload", "target": "nginx", "via": "systemctl"}
    reads: list[str] = field(default_factory=list)
    files_read: list[str] = field(default_factory=list)      # cp sources etc.
    blocked: list[str] = field(default_factory=list)

    @property
    def write_targets(self) -> list[str]:
        out = []
        for p in self.files_written + self.files_created:
            if p not in out:
                out.append(p)
        return out

    def as_dict(self) -> dict:
        return {"files_written": self.write_targets, "dirs_created": self.dirs_created,
                "links_created": self.links_created, "permissions": self.permissions, "services": self.services,
                "reads": self.reads, "files_read": self.files_read, "blocked": self.blocked}

    def plain(self) -> list[str]:
        lines = []
        for p in self.write_targets:
            lines.append(f"writes file {p}")
        for d in self.dirs_created:
            lines.append(f"creates folder {d}")
        for link in self.links_created:
            lines.append(f"creates link {link}")
        for p in self.permissions:
            lines.append(f"changes permissions: {p}")
        for s in self.services:
            lines.append(f"{s['action']} {s['target']} (via {s['via']})")
        for r in self.reads:
            lines.append(f"reads/tests: {r}")
        if not lines:
            lines.append("no effect found")
        return lines


def _protected(path: str) -> str | None:
    for p in PROTECTED:
        if path == p or path.startswith(p.rstrip("/") + "/"):
            return p
    if "/.ssh/" in path + "/":
        return "~/.ssh"
    return None


def _check_target(path: str, eff: Effects) -> bool:
    if not path.startswith("/"):
        eff.blocked.append(f"write target {path!r} must be an absolute path")
        return False
    if GLOB.search(path):
        eff.blocked.append(f"write target {path!r} contains a wildcard")
        return False
    if ".." in path.split("/") or posixpath.normpath(path) != path:
        eff.blocked.append(f"write target {path!r} is not a clean path")
        return False
    prot = _protected(path)
    if prot:
        eff.blocked.append(f"writing {path} is not allowed ({prot} is protected: users, passwords, SSH, firewall, "
                           "boot, packages or system binaries)")
        return False
    return True


def _add_read(path: str, eff: Effects) -> bool:
    """A file whose content flows into a change (cat SRC >> f, cp SRC f, < SRC) must pass the same rules as
    reads: no logs, no secrets."""
    why = readallow._path_problem(path)
    if why:
        eff.blocked.append(f"reads {path}: {why}")
        return False
    if path not in eff.files_read:
        eff.files_read.append(path)
    return True


def _add_write(path: str, eff: Effects) -> None:
    if _check_target(path, eff) and path not in eff.files_written:
        eff.files_written.append(path)


def _sed(c: SimpleCommand, eff: Effects) -> None:
    """Read sed options the way GNU sed does: short flags can be combined (-ni = -n -i, -ne SCRIPT),
    long options may use '=' (--expression=SCRIPT)."""
    args = c.argv[1:]
    inplace = False
    scripts: list[str] = []
    positional: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            positional += args[i + 1:]
            break
        if a.startswith("--"):
            name, _, val = a.partition("=")
            if name == "--expression":
                if val or "=" in a:
                    scripts.append(val)
                else:
                    if i + 1 >= len(args):
                        eff.blocked.append("sed --expression with no script")
                        return
                    scripts.append(args[i + 1])
                    i += 1
            elif name == "--file":
                eff.blocked.append("sed -f (script file) is not allowed; put the script inline")
                return
            elif name == "--in-place":
                if val:
                    eff.blocked.append("sed -i with a backup suffix is not needed; vpsmon makes backups itself")
                    return
                inplace = True
            elif name not in ("--quiet", "--silent", "--regexp-extended", "--posix", "--null-data", "--zero-terminated",
                              "--separate", "--unbuffered", "--sandbox", "--debug"):
                eff.blocked.append(f"sed option {name} is not allowed")
                return
            i += 1
            continue
        if a.startswith("-") and len(a) > 1:
            k = 1
            while k < len(a):
                f = a[k]
                if f == "i":
                    if k != len(a) - 1:
                        eff.blocked.append("sed -i with a backup suffix is not needed; vpsmon makes backups itself")
                        return
                    inplace = True
                elif f == "e":
                    rest = a[k + 1:]
                    if rest:
                        scripts.append(rest)
                    elif i + 1 < len(args):
                        scripts.append(args[i + 1])
                        i += 1
                    else:
                        eff.blocked.append("sed -e with no script")
                        return
                    break
                elif f in ("f",):
                    eff.blocked.append("sed -f (script file) is not allowed; put the script inline")
                    return
                elif f not in "nrEsuz":
                    eff.blocked.append(f"sed option -{f} is not allowed")
                    return
                k += 1
            i += 1
            continue
        positional.append(a)
        i += 1
    if not scripts:
        if not positional:
            eff.blocked.append("sed with no script")
            return
        scripts.append(positional.pop(0))
    files = positional
    for sc in scripts:
        why = sed_danger(sc)
        if why:
            eff.blocked.append(f"sed script {sc[:120]!r}: {why}")
            return
    for f in files:
        why = readallow._path_problem(f)
        if why and not inplace:
            eff.blocked.append(f"sed reads {f}: {why}")
            return
    if not inplace:
        if files:
            eff.reads.append(c.text())
        return
    if not files:
        eff.blocked.append("sed -i with no file")
    for f in files:
        _add_write(f, eff)


def _service(c: SimpleCommand, eff: Effects) -> bool:
    n, a = c.name, [x for x in c.argv[1:] if not x.startswith("-")]
    if n == "systemctl" and a:
        action, targets = a[0], a[1:]
        if action in SERVICE_ACTIONS_BLOCK:
            eff.blocked.append(f"systemctl {action} is not allowed (adding logs never needs it)")
            return True
        if action in SERVICE_ACTIONS_OK:
            if action != "daemon-reload" and not targets:
                eff.blocked.append(f"systemctl {action} needs a service name")
            for t in targets or ["(systemd)"]:
                eff.services.append({"action": action, "target": t, "via": "systemctl"})
            return True
        return False
    if n == "service" and len(a) >= 2:
        if a[1] in ("reload", "restart", "force-reload"):
            eff.services.append({"action": a[1], "target": a[0], "via": "service"})
        else:
            eff.blocked.append(f"service {a[0]} {a[1]} is not allowed")
        return True
    if n == "nginx" and c.argv[1:] == ["-s", "reload"]:
        eff.services.append({"action": "reload", "target": "nginx", "via": "nginx -s reload"})
        return True
    if n in ("apachectl", "apache2ctl") and a and a[0] in ("graceful", "restart"):
        eff.services.append({"action": a[0], "target": "apache", "via": n})
        return True
    if n in ("docker", "podman", "docker-compose", "podman-compose") and a:
        # option values (compose -p NAME, restart -t 10) are not targets
        w = readallow.docker_words(c.argv[1:])[0]
        if n.endswith("-compose"):
            w = ["compose"] + w
        if w[:1] == ["container"]:
            w = w[1:]
        if w[:1] == ["restart"] and len(w) > 1:
            for t in w[1:]:
                eff.services.append({"action": "restart", "target": t, "via": n})
            return True
        if w[:2] == ["compose", "restart"]:
            eff.services.append({"action": "restart", "target": " ".join(w[2:]) or "(compose project)", "via": "docker compose"})
            return True
        if w[:1] == ["kill"] and "HUP" in " ".join(c.argv) and len(w) > 1:
            eff.services.append({"action": "reload (SIGHUP)", "target": w[-1], "via": n})
            return True
        return False        # not a restart: a read (docker ps, inspect...) passes the read rules, anything else is blocked
    if n == "supervisorctl" and a and a[0] in ("restart", "update", "reread"):
        eff.services.append({"action": a[0], "target": " ".join(a[1:]) or "(all)", "via": n})
        return True
    if n == "pm2" and a and a[0] in ("reload", "restart"):
        eff.services.append({"action": a[0], "target": " ".join(a[1:]), "via": n})
        return True
    if n == "pg_ctlcluster" and len(a) >= 3 and a[2] == "reload":
        eff.services.append({"action": "reload", "target": f"postgresql {a[0]}/{a[1]}", "via": n})
        return True
    return False


def analyze(commands: list[str], extra_read_patterns: list[str] | None = None) -> Effects:
    eff = Effects()
    if not commands:
        eff.blocked.append("no commands")
        return eff
    for line in commands:
        parsed = parse(line)
        if parsed.problems:
            eff.blocked.append(f"cannot read command {line!r}: {'; '.join(parsed.problems)}")
            continue
        if "||" in parsed.operators:
            eff.blocked.append(f"'||' in {line!r}: conditions are not allowed in changes. Put each step on its own; "
                               "vpsmon runs them in order and stops at the first failure")
            continue
        for c in parsed.commands:
            _classify(c, eff, extra_read_patterns)
    return eff


def _classify(c: SimpleCommand, eff: Effects, extra: list[str] | None) -> None:
    n = c.name
    why = readallow.program_problem(c.argv[0])
    if why:
        eff.blocked.append(why)
        return
    for group, label in ((DELETE, "deletes or moves files"), (DISK, "disk tool"), (USERS, "changes users, passwords or SSH keys"),
                         (FIREWALL, "changes the firewall"), (PACKAGES, "installs or removes packages"),
                         (POWER, "reboots or shuts down"), (EXEC, "runs other programs or code we cannot read"),
                         (NETWORK, "network access"), (KILL, "kills processes"), (OTHER_DANGEROUS, "system setting change")):
        if n in group:
            if n in PACKAGES and n in ("pip", "pip3", "npm", "dpkg", "rpm", "apt") and readallow.check(c.text())[0]:
                eff.reads.append(c.text())
                return
            eff.blocked.append(f"{n}: {label} (hard block)")
            return
    # redirects to files are writes, whatever the command is
    for r in c.redirects:
        if r.type in (">&", "<&") and r.target is not None and (r.target.isdigit() or r.target == "-"):
            continue
        if r.type in ("<>", ">&", "<&", "<<<"):
            eff.blocked.append(f"redirect '{r.type}' is not allowed in changes")
            return
        if r.type == "<" and r.target:
            why = readallow._path_problem(r.target)
            if why:
                eff.blocked.append(f"reads {r.target}: {why}")
                return
        if r.type in (">", ">>", ">|", "&>", "&>>"):
            if r.target == "/dev/null":
                continue
            if r.target and r.target.isdigit():
                continue
            if n not in ("echo", "printf", "cat"):
                eff.blocked.append(f"only echo/printf/cat may redirect into a file; got {n}")
                return
            if r.type in (">", ">|", "&>"):
                eff.blocked.append(f"'>' overwrites {r.target}; use '>>' to append or sed -i to edit")
                return
            _add_write(r.target or "", eff)
        elif r.type == "<":
            _add_read(r.target or "", eff)
    if n == "sed":
        _sed(c, eff)
        return
    if n == "tee":
        files = [a for a in c.argv[1:] if not a.startswith("-")]
        if any(a not in ("-a", "--append") for a in c.argv[1:] if a.startswith("-")):
            eff.blocked.append("tee: only -a is allowed")
            return
        if "-a" not in c.argv and "--append" not in c.argv:
            eff.blocked.append("tee without -a overwrites the file; use tee -a, or sed -i to edit")
            return
        for f in files:
            _add_write(f, eff)
        return
    if n in ("echo", "printf", "cat"):
        if n == "cat":
            srcs = [a for a in c.argv[1:] if not a.startswith("-")]
            for src in srcs:
                _add_read(src, eff)
        return  # output goes to a pipe or a redirect handled above
    if n == "cp":
        args = [a for a in c.argv[1:] if not a.startswith("-")]
        flags = [a for a in c.argv[1:] if a.startswith("-")]
        if any(f not in ("-p", "-a", "--preserve") for f in flags):
            eff.blocked.append("cp: only -p / -a flags are allowed")
            return
        if len(args) != 2 or args[1].endswith("/"):
            eff.blocked.append("cp must be 'cp SOURCE DEST-FILE' with one source and a full destination file path")
            return
        if not _add_read(args[0], eff):
            return
        _add_write(args[1], eff)
        return
    if n == "mkdir":
        for d in (a for a in c.argv[1:] if not a.startswith("-")):
            if _check_target(d, eff):
                eff.dirs_created.append(d)
        return
    if n == "touch":
        for f in (a for a in c.argv[1:] if not a.startswith("-")):
            _add_write(f, eff)
        return
    if n == "ln":
        flags = [a for a in c.argv[1:] if a.startswith("-")]
        args = [a for a in c.argv[1:] if not a.startswith("-")]
        if flags != ["-s"] or len(args) != 2:
            eff.blocked.append("ln: only 'ln -s TARGET LINK' (no -f) is allowed")
            return
        if _check_target(args[1], eff):
            eff.links_created.append(f"{args[1]} -> {args[0]}")
        return
    if n in ("chmod", "chown", "chgrp"):
        args = [a for a in c.argv[1:] if not a.startswith("-")]
        if any(a.startswith("-") and a not in ("-v",) for a in c.argv[1:]):
            eff.blocked.append(f"{n}: recursive or other flags are not allowed")
            return
        if len(args) < 2:
            eff.blocked.append(f"{n} needs a mode/owner and a file")
            return
        mode, files = args[0], args[1:]
        if n == "chmod" and re.search(r"[0-7]?[0-7][0-7]7|o\+w|a\+w|\+s|[ugo]*s", mode):
            eff.blocked.append(f"chmod {mode} makes files world-writable or setuid")
            return
        known = set(eff.write_targets) | set(eff.dirs_created)
        for f in files:
            if f not in known:
                eff.blocked.append(f"{n} on {f}: only files written or created by these same commands")
                return
            eff.permissions.append(f"{n} {mode} {f}")
        return
    if _service(c, eff):
        return
    ok, why = readallow.check(c.text(), extra)
    if ok:
        eff.reads.append(c.text())
        return
    eff.blocked.append(f"unknown effect for '{c.text()}': not a known edit, reload or read command ({why})")
