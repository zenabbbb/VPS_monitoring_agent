"""Built-in allowlist for read commands the memory agent may run on a VPS over SSH.

Rules:
- Every simple command in the line must be allowed (pipes and && are fine).
- No output redirects except to /dev/null or fd duplication (2>&1).
- No log contents: the memory agent learns WHERE logs are, not what is in them.
  Log contents are for the monitoring agent, through the future anonymizer.
- No secret stores (/etc/shadow, SSH keys, private certs, process environments).
- The user can add regexes in config (ssh.extra_read_commands); a simple command that fully matches
  one is allowed.
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
import re
from typing import Callable

from .secretfilter import is_secret_file
from .sedscript import sed_danger
from .shellparse import SimpleCommand, parse

GLOB_CHARS = set("*?[")

# Monitoring agent mode: log contents allowed, secrets still blocked. Set per check() call.
from contextvars import ContextVar
LOG_MODE: ContextVar[bool] = ContextVar("log_mode", default=False)
# Home folders (/home/...) may be listed, but read only inside the app's folders: folders where the app's running
# programs live (detected by vpsmon, see appfolders.py) plus the ones the user lists per server in settings.
APP_FOLDERS: ContextVar[tuple[str, ...]] = ContextVar("app_folders", default=())
LOG_DIRS = {"/var/log", "/run/log", "/var/lib/docker/containers"}
FOLLOW_FLAGS = {"-f", "-F", "--follow", "--follow=name", "--follow=descriptor"}


def _blocked_dirs() -> list[str]:
    return [d for d in BLOCKED_DIRS if not (LOG_MODE.get() and d in LOG_DIRS)]


BLOCKED_DIRS = ["/var/log", "/run/log", "/var/lib/docker/containers", "/etc/ssl/private", "/root",
                "/var/lib/postgresql", "/var/lib/mysql", "/var/lib/redis", "/proc/self/environ"]
BLOCKED_FILES = ["/etc/shadow", "/etc/gshadow", "/etc/shadow-", "/etc/gshadow-", "/etc/sudoers",
                 "/etc/security/opasswd"]
LOG_NAME = re.compile(r"(?:\.log(?:\.\d+)?(?:\.gz)?$|\.out$|\.err$|^syslog|^messages$|^journal)")
LOG_DIR_PART = re.compile(r"/(?:logs?|journal)/")


def _path_problem(arg: str) -> str | None:
    """Return why a path may not be read, or None if fine. Applies to content readers only."""
    if arg.startswith("-") or not arg:
        return None
    if ".." in arg.split("/"):
        return f"'..' in path {arg}"
    p = arg
    glob_at = next((i for i, ch in enumerate(p) if ch in GLOB_CHARS), None)
    prefix = p if glob_at is None else p[:glob_at]
    norm = posixpath.normpath(prefix) if prefix else ""
    if re.match(r"^/proc/[^/]+/environ", p) or (glob_at is not None and prefix.startswith("/proc/")):
        return "process environments may hold secrets"
    for d in _blocked_dirs():
        if norm == d or norm.startswith(d + "/"):
            return f"{d} is not readable by the memory agent (logs or secrets)"
        if glob_at is not None and d.startswith(prefix):
            return f"pattern {arg} could reach {d}"
    for f in BLOCKED_FILES:
        if norm == f or norm.startswith(f + ".") or (glob_at is not None and f.startswith(prefix)):
            return f"{f} holds secrets"
    if "/.ssh/" in p + "/" or p.endswith("/.ssh"):
        return "SSH keys are off limits"
    why = _home_problem(p, norm, prefix, glob_at)
    if why:
        return why
    name = posixpath.basename(p)
    if glob_at is None and is_secret_file(name):
        return f"{name} looks like a secret file"
    if not LOG_MODE.get() and (LOG_NAME.search(name) or LOG_DIR_PART.search(p + "/")):
        return f"{arg} looks like a log file; the memory agent records where logs are, not their contents"
    return None


def _inside(path: str, folders: tuple[str, ...]) -> bool:
    return any(path == f or path.startswith(f + "/") for f in folders)


def _home_problem(p: str, norm: str, prefix: str, glob_at: int | None) -> str | None:
    """Reading inside /home is allowed only in the app's folders. Listing (ls) never comes here."""
    if p.startswith("~"):
        return "use absolute paths; home folders are readable only where the app lives"
    target = norm if glob_at is None else posixpath.normpath(prefix.rsplit("/", 1)[0] or "/")
    if not (target == "/home" or target.startswith("/home/")):
        return None
    folders = tuple(posixpath.normpath(f) for f in APP_FOLDERS.get() if f)
    if _inside(target, folders):
        return None
    return (f"{p} is inside a home folder that is not an app folder (home folders are readable only where the app "
            "lives; the user can add folders in settings: server > app folders)")


SECRET_HUNT = re.compile(r"passw(or)?d|\bpass\b|secret|token|api[_-]?key|private[_ -]?key|credential|BEGIN [A-Z ]*KEY|"
                         r"aws_|\bauth(orization)?\b", re.I)


def _content_reader(skip_first_positional: bool = False, recursive_flags: tuple[str, ...] = ()) -> Callable:
    def check(c: SimpleCommand) -> str | None:
        args = c.argv[1:]
        if c.name == "tail" and any(a in FOLLOW_FLAGS or a.startswith("--follow") or
                                    (a.startswith("-") and not a.startswith("--") and set(a[1:]) & {"f", "F"}) for a in args):
            return "tail -f never ends; use tail -n N"
        positional = [a for a in args if not a.startswith("-")]
        if skip_first_positional and positional and not any(a in ("-e", "-f", "--regexp", "--file") for a in args):
            positional = positional[1:]
        if not positional and not c.piped_in:
            return None  # e.g. "grep --version"
        if any(a.startswith(("-f", "--file")) for a in args):
            return "pattern files are not allowed"
        recursive = any(a in recursive_flags or (a.startswith("-") and not a.startswith("--") and any(f.strip("-") in a for f in recursive_flags if len(f) == 2)) for a in args)
        if recursive and skip_first_positional:
            pats = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-e", "--regexp")] or \
                   [a for a in args if not a.startswith("-")][:1]
            if any(SECRET_HUNT.search(p) for p in pats):
                return "a recursive search for passwords, keys or tokens is not allowed (it would read secret files)"
        for a in positional:
            why = _path_problem(a)
            if why:
                return why
            if recursive:
                n = posixpath.normpath(a)
                for d in _blocked_dirs():
                    if d.startswith(n.rstrip("/") + "/") or n == "/":
                        return f"recursive read of {a} would reach {d}"
        return None
    return check


def _any(c: SimpleCommand) -> str | None:
    return None


def _subcommands(allowed: set[str], allow_none: bool = False) -> Callable:
    def check(c: SimpleCommand) -> str | None:
        pos = [a for a in c.argv[1:] if not a.startswith("-")]
        if not pos:
            return None if allow_none else f"{c.name} needs one of: {', '.join(sorted(allowed))}"
        if pos[0] not in allowed:
            return f"{c.name} {pos[0]} is not allowed (allowed: {', '.join(sorted(allowed))})"
        return None
    return check


def _flags_only(allowed: set[str]) -> Callable:
    def check(c: SimpleCommand) -> str | None:
        for a in c.argv[1:]:
            if a not in allowed:
                return f"{c.name} {a} is not allowed"
        return None
    return check


def _find(c: SimpleCommand) -> str | None:
    bad = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}
    for a in c.argv[1:]:
        if a in bad:
            return f"find {a} is not allowed"
    return None


# Options that take a value, per docker (sub)command word, so the value is not mistaken for a subcommand or a
# container: in "docker compose -p shop ps", "shop" is the project. The same letter means different things per
# command (-f: compose file, ps/images/events filter, inspect format, logs follow), so it is looked up by the
# command word it belongs to. An option not listed here is treated as a flag; if it really takes a value, that value
# is then read as a word, and the command is refused (never allowed by mistake).
DOCKER_VALUE_OPTS: dict[str, set[str]] = {
    "compose": {"-p", "--project-name", "-f", "--file", "--project-directory", "--env-file", "--profile", "--ansi",
                "--progress", "--parallel"},
    "ps": {"-f", "--filter", "--format", "-n", "--last", "--status"},
    "ls": {"-f", "--filter", "--format"}, "list": {"-f", "--filter", "--format"},
    "images": {"-f", "--filter", "--format"},
    "inspect": {"-f", "--format", "--type"},
    "logs": {"--since", "--until", "-n", "--tail", "--index"},
    "events": {"-f", "--filter", "--format", "--since", "--until"},
    "stats": {"--format"}, "history": {"--format"}, "df": {"--format"}, "top": set(), "port": set(),
    "diff": set(), "version": {"-f", "--format"}, "info": {"-f", "--format"},
    "config": {"--format", "-o", "--output", "--hash"},
    # never allowed in reads; listed so the write flow reads their targets right (restart -t 10 web, kill -s HUP web)
    "restart": {"-t", "--timeout", "-s", "--signal"}, "kill": {"-s", "--signal"},
}
DOCKER_GROUPS = {"container", "image", "network", "volume", "system", "compose"}
# docker <group> <word> -> the plain docker word it equals (docker container logs = docker logs, ...)
DOCKER_ALIASES = {("container", "list"): "ps", ("container", "ls"): "ps", ("image", "ls"): "images",
                  ("image", "list"): "images", ("system", "info"): "info", ("system", "events"): "events"}


def docker_words(argv: list[str]) -> tuple[list[str], list[str], list[tuple[str, str | None]]]:
    """Split a docker/podman argv (without the program) into (words, flags, options with their values).
    'docker compose -p shop logs --tail 50 web' -> words [compose, logs, web], options [(-p, shop), (--tail, 50)]."""
    words: list[str] = []
    flags: list[str] = []
    opts: list[tuple[str, str | None]] = []
    key = ""            # the command word whose options apply: one of the first words, never a container name
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            words += argv[i + 1:]
            break
        if a.startswith("-") and a != "-":
            if "=" in a and a.startswith("--"):
                k, v = a.split("=", 1)
                opts.append((k, v))
            elif a in DOCKER_VALUE_OPTS.get(key, set()) and i + 1 < len(argv):
                opts.append((a, argv[i + 1]))
                i += 1
            else:
                flags.append(a)
        else:
            words.append(a)
            if a in DOCKER_VALUE_OPTS and (len(words) == 1 or (len(words) == 2 and words[0] in DOCKER_GROUPS)):
                key = a
        i += 1
    return words, flags, opts


def _prints_whole_config(f: str) -> bool:
    """A Go template that prints a container's whole config (or the whole object) as plain text, which includes the
    environment unmasked: {{.Config}}, {{.ContainerConfig}}, {{.}}. The json forms are masked, so they are fine."""
    for m in re.finditer(r"(\bjson\s+)?(?:\.(?:Container)?Config\b(?!\.)|(?<![\w\])\.])\.(?=[\s})]))", f):
        if not m.group(1):
            return True
    return False


def _docker_follows(flags: list[str]) -> bool:
    return any(f in FOLLOW_FLAGS or f.startswith("--follow") or (not f.startswith("--") and "f" in f[1:])
               for f in flags)


def _docker(c: SimpleCommand) -> str | None:
    """Read-only docker/podman: list, inspect, stats, top, port, images, history, diff, disk use, events in a closed
    window; logs only for the monitoring agent. Nothing that changes, runs or follows forever."""
    argv = c.argv[1:]
    if argv in (["--version"], ["-v"], ["version"]):
        return None
    if argv and argv[0].startswith("-"):
        return "docker: options before the subcommand (other hosts, contexts or configs) are not allowed"
    words, flags, opts = docker_words(argv)
    if not words:
        return "docker needs a subcommand"
    sub, rest = words[0], words[1:]
    compose = sub == "compose"
    if compose:
        if not rest:
            return "docker compose needs a subcommand"
        sub = rest[0]
    elif sub in DOCKER_GROUPS:
        if not rest:
            return f"docker {sub} needs a subcommand"
        sub = DOCKER_ALIASES.get((words[0], rest[0]), rest[0])
        if words[0] == "system" and sub not in ("df", "info", "events"):
            return f"docker system {sub} is not allowed"
    # every template counts, whichever option carries it (a value we did not attribute is still checked)
    fmt_vals = [v or "" for k, v in opts if k == "--format" or (k == "-f" and sub in ("inspect", "version", "info"))]
    fmt_vals += [a for a in argv if "{{" in a and a not in fmt_vals]
    if sub != "ps" and (any("env" in f.lower() for f in fmt_vals) or any(".Env" in a for a in argv)):
        return "docker: format strings that print environment variables are not allowed (they hold secrets)"
    if sub != "ps" and any(_prints_whole_config(f) for f in fmt_vals):
        return ("docker: this format prints the whole config as plain text, environment included; use "
                "{{json .Config}} (masked) or single fields like {{.Config.Image}}")
    if sub == "logs":
        if not LOG_MODE.get():
            return "docker logs is log content; record the log source instead"
        if _docker_follows(flags):
            return "docker logs -f never ends; use --since/--tail"
        return None
    if sub == "events":
        keys = {k for k, _ in opts}
        if "--since" not in keys or "--until" not in keys:
            return "docker events needs both --since and --until (without --until it never ends)"
        return None
    if sub == "stats":
        if "--no-stream" not in flags:
            return "docker stats needs --no-stream"
        return None
    if compose:
        if sub in ("ls", "ps", "top", "images", "version"):
            return None
        if sub == "config":
            if set(flags) & {"--services", "--volumes", "--profiles", "--images", "--networks"} and \
                    not {"-o", "--output"} & ({k for k, _ in opts} | set(flags)):
                return None
            return ("docker compose config prints resolved secrets; use --services (names only) or read the compose "
                    "file instead")
        return f"docker compose {sub} is not allowed"
    if sub in ("ps", "inspect", "images", "version", "info", "top", "port", "history", "diff", "df") or \
            (words[0] in DOCKER_GROUPS and sub in ("ls", "list")):
        return None
    return f"docker {' '.join(words[:2]) if words[0] in DOCKER_GROUPS else sub} is not allowed"


def _docker_compose_v1(c: SimpleCommand) -> str | None:
    """docker-compose / podman-compose (the separate program): same rules as 'docker compose'."""
    return _docker(SimpleCommand(argv=["docker", "compose"] + c.argv[1:], sudo=c.sudo, redirects=c.redirects,
                                 piped_in=c.piped_in, piped_out=c.piped_out))


JOURNAL_FIELDS = {"_SYSTEMD_UNIT", "_SYSTEMD_USER_UNIT", "SYSLOG_IDENTIFIER", "_COMM", "_EXE", "UNIT", "_TRANSPORT",
                  "CONTAINER_NAME", "_HOSTNAME", "PRIORITY", "SYSLOG_FACILITY"}


def _journalctl(c: SimpleCommand) -> str | None:
    """Memory agent: only list which units/programs log to the journal, or disk usage (-F MESSAGE etc. would print
    log text). Monitoring agent: log text is allowed, but not following or changing the journal."""
    a = c.argv[1:]
    if LOG_MODE.get():
        bad = {"-f", "--follow", "--rotate", "--flush", "--sync", "--relinquish-var", "--smart-relinquish-var",
               "--setup-keys", "--update-catalog"}
        for x in a:
            if x in bad or x.startswith(("--vacuum", "--rotate")):
                return f"journalctl {x} is not allowed (it follows forever or changes the journal)"
            if x.startswith("-") and not x.startswith("--") and "f" in x[1:]:
                return "journalctl -f never ends; use --since/--until or -n"
        return None
    i, ok = 0, bool(a)
    while i < len(a):
        x = a[i]
        if x in ("--disk-usage", "--no-pager", "--list-boots"):
            i += 1
            continue
        field = None
        if x in ("-F", "--field") and i + 1 < len(a):
            field, i = a[i + 1], i + 2
        elif x.startswith("--field="):
            field, i = x.split("=", 1)[1], i + 1
        elif x.startswith("-F") and len(x) > 2:
            field, i = x[2:], i + 1
        else:
            ok = False
            break
        if field not in JOURNAL_FIELDS:
            return f"journalctl -F {field} could print log text; allowed fields: {', '.join(sorted(JOURNAL_FIELDS))}"
    if ok:
        return None
    return "journalctl may only list fields (-F _SYSTEMD_UNIT) or disk usage; no log contents"


def _short_flags(c: SimpleCommand) -> set[str]:
    out = set()
    for a in c.argv[1:]:
        if a.startswith("-") and not a.startswith("--"):
            out.update(a[1:])
    return out


def _sort(c: SimpleCommand) -> str | None:
    for a in c.argv[1:]:
        if a.startswith(("--output", "--compress-program", "--files0-from", "--random-source")) or \
                (a.startswith("-") and not a.startswith("--") and "o" in a[1:]):
            return "sort: writing to a file or running other programs is not allowed"
    return _content_reader()(c)


def _uniq(c: SimpleCommand) -> str | None:
    if len([a for a in c.argv[1:] if not a.startswith("-")]) > 1:
        return "uniq with a second file writes to it; read one file or a pipe"
    return _content_reader()(c)


def _tree(c: SimpleCommand) -> str | None:
    for a in c.argv[1:]:
        if a == "-o" or a.startswith(("--fromfile", "-o")):
            return "tree: writing output to a file is not allowed"
    return None


def _ss(c: SimpleCommand) -> str | None:
    if "K" in _short_flags(c) or "--kill" in c.argv:
        return "ss -K closes connections; not allowed"
    return None


PS_VALUE_OPTS = {"--sort", "--format", "--pid", "--ppid", "--user", "--group", "--cols", "--columns", "--rows", "--width"}


def _ps(c: SimpleCommand) -> str | None:
    """Block the BSD 'e' option (prints every process's environment). Values of -o/-p/-u/--sort etc., like the column
    list 'pid,user,comm,args', are not options and are skipped."""
    args = c.argv[1:]
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a.startswith("--"):
            if a in PS_VALUE_OPTS:
                skip = True
            continue
        if a.startswith("-"):
            if "E" in a[1:]:
                return "ps -E is not allowed"
            if a[-1] in "oOpquUgGtCk":
                skip = True
            continue
        if re.fullmatch(r"[A-Za-z]+", a) and "e" in a:
            return "ps with the BSD 'e' option prints process environments (secrets); use ps -ef or ps aux"
    return None


def _iptables(c: SimpleCommand) -> str | None:
    allowed = {"-L", "--list", "-S", "--list-rules", "-n", "--numeric", "-v", "--verbose", "-x", "--exact",
               "--line-numbers", "-t", "--table"}
    args = c.argv[1:]
    if not any(a in ("-L", "--list", "-S", "--list-rules") or (a.startswith("-") and not a.startswith("--") and set(a[1:]) & {"L", "S"}) for a in args):
        return f"{c.name}: only listing rules (-L / -S) is allowed"
    for i, a in enumerate(args):
        if a in allowed or (i > 0 and args[i - 1] in ("-t", "--table")):
            continue
        if a.startswith("-") and not a.startswith("--") and set(a[1:]) <= set("LSnvx"):
            continue
        prev = args[i - 1] if i > 0 else ""
        if not a.startswith("-") and (prev in ("-L", "--list", "-S", "--list-rules") or
                                      (prev.startswith("-") and not prev.startswith("--") and set(prev[1:]) & {"L", "S"})):
            continue  # chain name
        return f"{c.name} {a} is not allowed (read-only listing only)"
    return None


def _openssl(c: SimpleCommand) -> str | None:
    """openssl --version, or reading a PUBLIC certificate: openssl x509 -in FILE -noout [-dates|-subject|...]."""
    a = c.argv[1:]
    if a in (["version"], ["--version"], ["-version"]):
        return None
    if not a or a[0] != "x509" or "-noout" not in a:
        return "openssl: only 'openssl version' or 'openssl x509 -in CERT -noout -dates' style reads"
    ok_flags = {"-noout", "-dates", "-enddate", "-startdate", "-subject", "-issuer", "-serial", "-fingerprint",
                "-sha256", "-ext", "-text", "-in", "-inform", "-nameopt"}
    for i, x in enumerate(a[1:], 1):
        if x.startswith("-"):
            if x not in ok_flags:
                return f"openssl x509 {x} is not allowed"
        elif a[i - 1] == "-in":
            norm = posixpath.normpath(x)
            if ".." in x.split("/") or "/private" in norm or norm.endswith(".key") or "/.ssh" in norm or \
                    any(norm == d or norm.startswith(d + "/") for d in BLOCKED_DIRS):
                return f"{x} looks like a private key location"
    return None


def _sed_read(c: SimpleCommand) -> str | None:
    """sed -n 'X,Yp' FILE: read-only use of sed (no -i, nothing that runs programs or writes files)."""
    args = c.argv[1:]
    if not ({"n"} & _short_flags(c) or "--quiet" in args or "--silent" in args):
        return "sed on a server is only allowed for reading: sed -n 'X,Yp' FILE"
    if "i" in _short_flags(c) or any(a.startswith("--in-place") for a in args):
        return "sed -i edits files; not allowed in reads"
    scripts, files, i = [], [], 0
    while i < len(args):
        a = args[i]
        if a in ("-e", "--expression") and i + 1 < len(args):
            scripts.append(args[i + 1])
            i += 2
            continue
        if a.startswith("--expression="):
            scripts.append(a.split("=", 1)[1])
        elif a in ("-f", "--file") or a.startswith("--file=") or (a.startswith("-") and not a.startswith("--") and "f" in a[1:]):
            return "sed -f (script file) is not allowed"
        elif a.startswith("-") and not a.startswith("--") and "e" in a[1:]:
            return "write sed -n -e SCRIPT with separate flags"
        elif not a.startswith("-"):
            (files if scripts else scripts).append(a)
        i += 1
    for sc in scripts:
        why = sed_danger(sc)
        if why:
            return why
    for f in files:
        why = _path_problem(f)
        if why:
            return why
    return None


def _crontab(c: SimpleCommand) -> str | None:
    a = c.argv[1:]
    if "-l" in a and all(x in ("-l", "-u") or (i > 0 and a[i - 1] == "-u") for i, x in enumerate(a)):
        return None
    return "only crontab -l [-u user] is allowed"


def _ip(c: SimpleCommand) -> str | None:
    pos = [a for a in c.argv[1:] if not a.startswith("-")]
    if not pos:
        return None
    if pos[0] not in ("a", "addr", "address", "r", "route", "l", "link", "n", "neigh", "rule"):
        return f"ip {pos[0]} is not allowed"
    if len(pos) > 1 and pos[1] not in ("show", "list", "ls", "get"):
        return f"ip {pos[0]} {pos[1]} is not allowed"
    return None


def _sysctl(c: SimpleCommand) -> str | None:
    for a in c.argv[1:]:
        if a in ("-w", "--write", "-p", "--load", "--system") or "=" in a:
            return "sysctl writes are not allowed"
    return None


def _version_only(c: SimpleCommand) -> str | None:
    if len(c.argv) == 2 and c.argv[1] in ("--version", "-v", "-V", "version", "-version"):
        return None
    return f"only '{c.name} --version' style calls are allowed"


def _nginx(c: SimpleCommand) -> str | None:
    if all(a in ("-t", "-T", "-v", "-V", "-q") for a in c.argv[1:]) and len(c.argv) > 1:
        return None
    return "nginx: only -t, -T, -v, -V"


def _pip(c: SimpleCommand) -> str | None:
    pos = [a for a in c.argv[1:] if not a.startswith("-")]
    if pos and pos[0] in ("list", "show", "freeze"):
        return None
    return "pip: only list, show, freeze"


def _apt(c: SimpleCommand) -> str | None:
    pos = [a for a in c.argv[1:] if not a.startswith("-")]
    if c.name == "apt" and pos and pos[0] == "list":
        return None
    if c.name == "apt-cache" and pos and pos[0] in ("policy", "show", "madison"):
        return None
    return f"{c.name}: only read queries"


def _dpkg(c: SimpleCommand) -> str | None:
    if c.argv[1:2] and c.argv[1] in ("-l", "--list", "-s", "--status", "-L", "--listfiles", "-S", "--search", "--print-architecture"):
        return None
    return "dpkg: only -l, -s, -L, -S"


def _rpm(c: SimpleCommand) -> str | None:
    if c.argv[1:2] and c.argv[1].startswith("-q"):
        return None
    return "rpm: only queries (-q...)"


def _command_builtin(c: SimpleCommand) -> str | None:
    return None if c.argv[1:2] == ["-v"] else "only 'command -v NAME'"


def _date(c: SimpleCommand) -> str | None:
    for a in c.argv[1:]:
        if a in ("-u", "-R", "--utc", "--rfc-email") or re.fullmatch(r"-I(date|hours|minutes|seconds|ns)?", a) or \
                re.fullmatch(r"\+[%A-Za-z0-9 :_./-]*", a):
            continue
        return f"date {a} is not allowed (only display formats; never -s/--set)"
    return None


def _systemctl(c: SimpleCommand) -> str | None:
    pos = [a for a in c.argv[1:] if not a.startswith("-")]
    if pos and pos[0] == "status" and not LOG_MODE.get() and not any(a in ("-n0", "--lines=0") or (a == "-n" and nxt == "0")
                                              for a, nxt in zip(c.argv[1:], c.argv[2:] + [""])):
        return "systemctl status also prints recent log lines; add -n0 (e.g. systemctl status nginx -n0 --no-pager)"
    return _subcommands({"status", "show", "cat", "list-units", "list-unit-files", "list-timers", "list-sockets",
                         "is-active", "is-enabled", "is-failed", "list-dependencies", "get-default"}, allow_none=True)(c)


def _top(c: SimpleCommand) -> str | None:
    return None if "-b" in c.argv else "top needs -b (batch mode)"


def _supervisorctl(c: SimpleCommand) -> str | None:
    a = c.argv[1:]
    if a in (["--version"], ["version"]) or (a and a[0] == "status" and all(not x.startswith("-") for x in a[1:])):
        return None
    return "supervisorctl: only 'status [name]' (tail prints logs; start/stop/restart change things)"


def _caddy(c: SimpleCommand) -> str | None:
    a = c.argv[1:]
    if a in (["version"], ["--version"]):
        return None
    if not a or a[0] not in ("validate", "adapt"):
        return "caddy: only 'caddy validate' / 'caddy adapt' with --config FILE"
    i = 1
    while i < len(a):
        x = a[i]
        if x in ("--config", "--adapter") and i + 1 < len(a):
            if x == "--config":
                why = _path_problem(a[i + 1])
                if why:
                    return why
            elif not re.fullmatch(r"[a-z0-9_-]+", a[i + 1]):
                return "caddy --adapter takes a plain name"
            i += 2
            continue
        if x == "--pretty" and a[0] == "adapt":
            i += 1
            continue
        return f"caddy {a[0]} {x} is not allowed"
    return None


def _config_test(flags: set[str], file_flag: str | None = None, sub: list[str] | None = None) -> Callable:
    """Programs' own read-only config tests, e.g. haproxy -c -f FILE, apachectl configtest."""
    def check(c: SimpleCommand) -> str | None:
        a = c.argv[1:]
        if a in (["--version"], ["-v"], ["-V"], ["version"]):
            return None
        if sub and a[:len(sub)] == sub:
            a = a[len(sub):]
            if not a:
                return None
        elif sub and not (flags and a and set(a) & flags):
            return f"{c.name}: only its config test ({' '.join(sub)})"
        if not a or not (set(a) & flags):
            return f"{c.name}: only its config test ({', '.join(sorted(flags))})"
        i = 0
        while i < len(a):
            x = a[i]
            if x in flags:
                i += 1
                continue
            if file_flag and x == file_flag and i + 1 < len(a):
                why = _path_problem(a[i + 1])
                if why:
                    return why
                i += 2
                continue
            if not x.startswith("-") and file_flag is None and i == len(a) - 1:
                return _path_problem(x)
            return f"{c.name} {x} is not allowed"
        return None
    return check


def _file_args_only(c: SimpleCommand, max_files: int = 1) -> str | None:
    a = c.argv[1:]
    if any(x.startswith("-") for x in a) or len(a) > max_files:
        return f"{c.name}: only '{c.name} [CONFIG FILE]'"
    for x in a:
        why = _path_problem(x)
        if why:
            return why
    return None


def _promtool(c: SimpleCommand) -> str | None:
    a = c.argv[1:]
    if a in (["--version"], ["version"]):
        return None
    if a[:2] == ["check", "config"] and len(a) == 3 and not a[2].startswith("-"):
        return _path_problem(a[2])
    return "promtool: only 'promtool check config FILE'"


VERSION_ONLY = ["python", "python3", "node", "java", "go", "ruby", "php", "postgres", "psql", "mysql", "mysqld",
                "mariadb", "redis-server", "mongod", "mongo", "mongosh", "gunicorn", "uvicorn", "pm2",
                "caddy", "haproxy", "traefik", "rabbitmqctl", "kafka-topics", "dotnet", "deno", "bun", "npm", "yarn",
                "pnpm", "openssl", "git", "supervisord", "supervisorctl", "httpd", "apache2", "envoy", "memcached",
                "elasticsearch", "prometheus", "node_exporter", "loki", "promtail", "grafana-server"]

RULES: dict[str, Callable[[SimpleCommand], str | None]] = {
    # content readers (paths are checked)
    "cat": _content_reader(), "head": _content_reader(), "tail": _content_reader(), "wc": _any,
    "grep": _content_reader(True, ("-r", "-R", "--recursive", "--dereference-recursive")),
    "egrep": _content_reader(True, ("-r", "-R")), "fgrep": _content_reader(True, ("-r", "-R")),
    "zgrep": _content_reader(True), "zcat": _content_reader(), "sort": _sort, "uniq": _uniq,
    "cut": _content_reader(), "jq": _content_reader(True), "tr": _any, "column": _content_reader(), "nl": _content_reader(),
    "sed": _sed_read, "echo": _any, "printf": _any, "true": _any, "false": _any,
    "md5sum": _any, "sha256sum": _any,
    # file system metadata
    "ls": _any, "stat": _any, "file": _any, "readlink": _any, "realpath": _any, "du": _any, "df": _any,
    "find": _find, "tree": _tree, "findmnt": _any, "lsblk": _any, "test": _any, "[": _any,
    # host info
    "uname": _any, "hostname": _flags_only({"-f", "-s", "-I", "-i", "--fqdn", "--short", "-A"}), "hostnamectl": _subcommands({"status"}, True),
    "uptime": _any, "free": _any, "lscpu": _any, "nproc": _any, "id": _any, "whoami": _any, "date": _date,
    "timedatectl": _subcommands({"status", "show"}, True), "lsb_release": _any, "getconf": _any, "arch": _any,
    "sysctl": _sysctl, "vmstat": _any, "iostat": _any, "mpstat": _any, "nvidia-smi": _flags_only({"-L", "--query", "-q"}),
    "sensors": _any,
    # processes and network
    "ps": _ps, "pgrep": _any, "ss": _ss, "netstat": _any, "lsof": _any, "ip": _ip, "top": _top, "pstree": _any,
    "systemctl": _systemctl, "journalctl": _journalctl, "crontab": _crontab, "loginctl": _subcommands({"list-sessions", "show-session"}),
    # containers
    "docker": _docker, "podman": _docker, "docker-compose": _docker_compose_v1, "podman-compose": _docker_compose_v1,
    # packages and versions
    "dpkg": _dpkg, "dpkg-query": _any, "apt": _apt, "apt-cache": _apt, "rpm": _rpm,
    "pip": _pip, "pip3": _pip, "nginx": _nginx,
    "which": _any, "command": _command_builtin, "type": _any, "whereis": _any,
    "iptables": _iptables, "ip6tables": _iptables, "openssl": _openssl,
    # programs' own read-only config tests (useful as test_command for changes)
    "supervisorctl": _supervisorctl, "caddy": _caddy,
    "apachectl": _config_test({"-t", "-S", "-M", "configtest"}), "apache2ctl": _config_test({"-t", "-S", "-M", "configtest"}),
    "haproxy": _config_test({"-c"}, file_flag="-f"), "sshd": _config_test({"-t"}, file_flag="-f"),
    "named-checkconf": lambda c: _file_args_only(c, max_files=1), "promtool": _promtool,
}
REDIS_SAFE_SETTINGS = {
    "protected-mode", "bind", "port", "maxmemory", "maxmemory-policy", "save", "appendonly", "appendfsync", "dir",
    "dbfilename", "logfile", "loglevel", "databases", "timeout", "slowlog-log-slower-than", "slowlog-max-len",
    "maxclients", "tcp-keepalive", "daemonize", "supervised", "io-threads", "lazyfree-lazy-eviction",
}
REDIS_OPTS_WITH_VALUE = {"-h", "-p", "-n", "-s", "-t"}
REDIS_FLAGS = {"--raw", "--no-raw", "--no-auth-warning"}


def _redis_cli(c: SimpleCommand) -> str | None:
    """Read-only redis-cli: --version, INFO [sections], CONFIG GET <safe setting>. No keys or values, no passwords,
    nothing that changes Redis or never ends."""
    a = c.argv[1:]
    if len(a) == 1 and a[0] in VERSION_FLAGS:
        return None
    words, i = [], 0
    while i < len(a):
        x = a[i]
        if x in REDIS_OPTS_WITH_VALUE:
            i += 2
            continue
        if x in REDIS_FLAGS:
            i += 1
            continue
        if x.startswith("-"):
            return f"redis-cli option {x} is not allowed (only -h -p -n -s -t --raw; no passwords, scans or streams)"
        words.append(x)
        i += 1
    if not words:
        return "redis-cli needs a command: INFO [section] or CONFIG GET <setting>"
    cmd = words[0].upper()
    if cmd == "INFO" and all(re.fullmatch(r"[A-Za-z_]+", w) for w in words[1:]):
        return None
    if cmd == "CONFIG" and len(words) >= 3 and words[1].upper() == "GET":
        bad = [w for w in words[2:] if w.lower() not in REDIS_SAFE_SETTINGS]
        if not bad:
            return None
        return (f"redis-cli CONFIG GET {', '.join(bad)} is not allowed; safe settings: "
                + ", ".join(sorted(REDIS_SAFE_SETTINGS)))
    return "redis-cli is read-only here: only INFO [section] and CONFIG GET <safe setting> (no keys, values or passwords)"


RULES["redis-cli"] = _redis_cli

for _v in VERSION_ONLY:
    RULES.setdefault(_v, _version_only)

BIN_DIRS = ("/usr/bin/", "/bin/", "/usr/sbin/", "/sbin/", "/usr/local/bin/", "/usr/local/sbin/")


VERSION_FLAGS = ("--version", "-v", "-V", "version", "-version")


def program_problem(argv0: str, argv: list[str] | None = None) -> str | None:
    """A program given with a path must be a clean path in a system bin folder. Exception: a plain version check
    of a program at an exact path, e.g. /srv/app/.venv/bin/python --version."""
    if "/" not in argv0:
        return None
    if argv is not None and len(argv) == 2 and argv[1] in VERSION_FLAGS and argv0.startswith("/") and \
            ".." not in argv0.split("/") and not any(ch in argv0 for ch in "*?[") and \
            posixpath.normpath(argv0) == argv0 and not _path_problem(argv0):
        return None
    norm = posixpath.normpath(argv0)
    if ".." in argv0.split("/") or norm != argv0 or not norm.startswith(BIN_DIRS):
        return f"run programs by name, not from {argv0}"
    return None


def redirect_problem(r) -> str | None:
    """Reads may only redirect to /dev/null, duplicate fds (2>&1) or read a checked file with <."""
    if r.type in (">", ">>") and r.target == "/dev/null":
        return None
    if r.type in (">&", "<&") and r.target is not None and (r.target.isdigit() or r.target == "-"):
        return None
    if r.type == "<":
        return _path_problem(r.target or "") or None
    if r.type in ("<<", "<<<"):
        return "heredocs are not needed for reads"
    return f"redirect '{r.type} {r.target}' is not allowed in reads (only to /dev/null, 2>&1, or < FILE)"


# Programs that are never allowed, even if Jev would say yes: they write, delete, kill, change users, reach the
# network, run code or shells, manage packages or infrastructure. A program vpsmon does not know and that is not
# here may still run if Jev judges the command read-only (see classify).
HARD_PROGRAMS = {
    "rm", "rmdir", "unlink", "shred", "wipefs", "dd", "mkfs", "mke2fs", "fdisk", "sfdisk", "parted", "mkswap",
    "kill", "pkill", "killall", "shutdown", "reboot", "halt", "poweroff", "init", "telinit",
    "chmod", "chown", "chgrp", "chattr", "setfacl", "mv", "cp", "ln", "install", "tee", "truncate", "touch", "mkdir",
    "mknod", "mkfifo", "split", "patch", "rsync",
    "useradd", "userdel", "usermod", "groupadd", "groupdel", "groupmod", "passwd", "chpasswd", "chsh", "visudo",
    "vipw", "su", "doas", "pkexec", "runuser", "sudoedit", "newgrp",
    "at", "batch", "atrm", "systemd-run", "service", "update-rc.d", "chkconfig",
    "mount", "umount", "swapon", "swapoff", "losetup", "modprobe", "insmod", "rmmod",
    "curl", "wget", "nc", "ncat", "netcat", "socat", "telnet", "ssh", "scp", "sftp", "ftp", "tftp", "lftp", "aria2c",
    "sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh", "busybox", "perl", "lua", "tclsh", "expect", "awk",
    "gawk", "mawk", "nawk", "xargs", "env", "nohup", "setsid", "nice", "ionice", "chroot", "unshare", "nsenter",
    "watch", "script", "screen", "tmux", "exec", "eval", "source", "timeout", "strace", "ltrace", "gdb",
    "apt-get", "aptitude", "yum", "dnf", "zypper", "pacman", "apk", "snap", "flatpak", "gem", "cargo", "make",
    "cmake", "gcc", "cc", "g++", "clang", "base64", "base32", "xxd", "uudecode", "gpg", "ssh-keygen", "ssh-add",
    "vi", "vim", "nvim", "nano", "ed", "emacs", "pico", "less", "more", "man",
    "nft", "ufw", "firewall-cmd", "ipset", "tc", "ifconfig", "route", "ethtool",
    "kubectl", "helm", "aws", "gcloud", "az", "terraform", "ansible", "ansible-playbook", "doctl", "flyctl",
    "crictl", "ctr", "nerdctl", "virsh", "lxc", "vagrant",
}
HARD_PREFIX = ("mkfs.", "fsck", "python", "pip", "node", "php", "ruby", "java")


@dataclass
class Decision:
    """allowed: passes vpsmon's own rules. extra: allowed only because the user's extra-read-command patterns match
    (vpsmon could not check it). unknown: refused only because some programs are not known to vpsmon; nothing else is
    wrong, so Jev may allow it. refused: a hard refusal; nothing can allow it."""
    status: str
    reason: str = ""
    unknown: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in ("allowed", "extra")


def check(line: str, extra_patterns: list[str] | None = None, allow_logs: bool = False,
          app_folders: list[str] | tuple[str, ...] = ()) -> tuple[bool, str]:
    """Return (allowed, reason). reason explains a refusal. allow_logs=True is the monitoring agent's mode:
    log contents may be read; secrets stay blocked; nothing may follow forever. app_folders: the folders under
    /home that may be read (the app's folders on that server)."""
    d = classify(line, extra_patterns, allow_logs, app_folders)
    return d.ok, d.reason


def classify(line: str, extra_patterns: list[str] | None = None, allow_logs: bool = False,
             app_folders: list[str] | tuple[str, ...] = ()) -> Decision:
    token = LOG_MODE.set(allow_logs)
    token2 = APP_FOLDERS.set(tuple(app_folders))
    try:
        return _classify(line, extra_patterns)
    finally:
        APP_FOLDERS.reset(token2)
        LOG_MODE.reset(token)


def _is_hard_program(name: str) -> bool:
    return name in HARD_PROGRAMS or name.startswith(HARD_PREFIX)


def _classify(line: str, extra_patterns: list[str] | None = None) -> Decision:
    parsed = parse(line)
    if not parsed.ok:
        return Decision("refused", "; ".join(parsed.problems) or "empty")
    extra = [re.compile(p) for p in (extra_patterns or [])]
    used_extra = False
    unknown: list[str] = []
    for c in parsed.commands:
        text = c.text()
        if any(p.fullmatch(text) or p.fullmatch(" ".join(c.argv)) for p in extra):
            used_extra = True
            continue
        for r in c.redirects:
            why = redirect_problem(r)
            if why:
                return Decision("refused", why)
        why = program_problem(c.argv[0], c.argv)
        if why:
            return Decision("refused", why)
        if "/" in c.argv[0] and len(c.argv) == 2 and c.argv[1] in VERSION_FLAGS:
            continue   # exact-path version check, allowed above
        rule = RULES.get(c.name)
        if rule is None:
            if _is_hard_program(c.name):
                return Decision("refused", f"'{c.name}' is never allowed on a server (it can write, delete, run code "
                                           "or reach the network)")
            # unknown program: still refuse secret files and blocked folders in any of its arguments
            for a in c.argv[1:]:
                if a.startswith("/") or "." in a:
                    why = _path_problem(a)
                    if why:
                        return Decision("refused", why)
            unknown.append(c.name)
            continue
        why = rule(c)
        if why:
            return Decision("refused", why)
    if unknown:
        names = ", ".join(dict.fromkeys(unknown))
        return Decision("unknown", f"'{names}' is not on the read-only allowlist. Jev may allow it if it judges the "
                                   "command read-only; the user can also allow more in settings (extra read commands).",
                        list(dict.fromkeys(unknown)))
    return Decision("extra" if used_extra else "allowed")
