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
import re
from typing import Callable

from .secretfilter import is_secret_file
from .shellparse import SimpleCommand, parse

GLOB_CHARS = set("*?[")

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
    for d in BLOCKED_DIRS:
        if norm == d or norm.startswith(d + "/"):
            return f"{d} is not readable by the memory agent (logs or secrets)"
        if glob_at is not None and d.startswith(prefix):
            return f"pattern {arg} could reach {d}"
    for f in BLOCKED_FILES:
        if norm == f or norm.startswith(f + ".") or (glob_at is not None and f.startswith(prefix)):
            return f"{f} holds secrets"
    if "/.ssh/" in p + "/" or p.endswith("/.ssh"):
        return "SSH keys are off limits"
    name = posixpath.basename(p)
    if glob_at is None and is_secret_file(name):
        return f"{name} looks like a secret file"
    if LOG_NAME.search(name) or LOG_DIR_PART.search(p + "/"):
        return f"{arg} looks like a log file; the memory agent records where logs are, not their contents"
    return None


def _content_reader(skip_first_positional: bool = False, recursive_flags: tuple[str, ...] = ()) -> Callable:
    def check(c: SimpleCommand) -> str | None:
        args = c.argv[1:]
        positional = [a for a in args if not a.startswith("-")]
        if skip_first_positional and positional and not any(a in ("-e", "-f", "--regexp", "--file") for a in args):
            positional = positional[1:]
        if not positional and not c.piped_in:
            return None  # e.g. "grep --version"
        if any(a.startswith(("-f", "--file")) for a in args):
            return "pattern files are not allowed"
        recursive = any(a in recursive_flags or (a.startswith("-") and not a.startswith("--") and any(f.strip("-") in a for f in recursive_flags if len(f) == 2)) for a in args)
        for a in positional:
            why = _path_problem(a)
            if why:
                return why
            if recursive:
                n = posixpath.normpath(a)
                for d in BLOCKED_DIRS:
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


def _docker(c: SimpleCommand) -> str | None:
    args = [a for a in c.argv[1:] if not a.startswith("-")]
    if not args:
        return "docker needs a subcommand"
    sub = args[0]
    fmts = [a for i, a in enumerate(c.argv[1:], 1) if a.startswith("--format=") or c.argv[i - 1] in ("-f", "--format")]
    if sub != "ps" and (any("env" in f.lower() for f in fmts) or any(".Env" in a for a in c.argv[1:])):
        return "docker: format strings that print environment variables are not allowed (they hold secrets)"
    if sub in ("ps", "inspect", "images", "version", "info", "stats", "top", "port"):
        if sub == "stats" and "--no-stream" not in c.argv:
            return "docker stats needs --no-stream"
        return None
    if sub in ("container", "image", "network", "volume", "compose") and len(args) > 1:
        if args[1] in ("ls", "list", "ps", "inspect", "config" if sub == "compose" else "_"):
            if sub == "compose" and args[1] == "config":
                return "docker compose config prints resolved secrets; read the compose file instead"
            return None
    if sub == "logs":
        return "docker logs is log content; record the log source instead"
    return f"docker {sub} is not allowed"


def _journalctl(c: SimpleCommand) -> str | None:
    a = c.argv[1:]
    if a and all(x in ("--disk-usage", "--no-pager", "--list-boots") or x.startswith(("-F", "--field")) or
                 (i > 0 and a[i - 1] in ("-F", "--field")) for i, x in enumerate(a)):
        return None
    return "journalctl may only list fields (-F _SYSTEMD_UNIT) or disk usage; no log contents"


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


def _systemctl(c: SimpleCommand) -> str | None:
    return _subcommands({"status", "show", "cat", "list-units", "list-unit-files", "list-timers", "list-sockets",
                         "is-active", "is-enabled", "is-failed", "list-dependencies", "get-default"}, allow_none=True)(c)


def _top(c: SimpleCommand) -> str | None:
    return None if "-b" in c.argv else "top needs -b (batch mode)"


VERSION_ONLY = ["python", "python3", "node", "java", "go", "ruby", "php", "postgres", "psql", "mysql", "mysqld",
                "mariadb", "redis-server", "redis-cli", "mongod", "mongo", "mongosh", "gunicorn", "uvicorn", "pm2",
                "caddy", "haproxy", "traefik", "rabbitmqctl", "kafka-topics", "dotnet", "deno", "bun", "npm", "yarn",
                "pnpm", "openssl", "git", "supervisord", "supervisorctl", "httpd", "apache2", "envoy", "memcached",
                "elasticsearch", "prometheus", "node_exporter", "loki", "promtail", "grafana-server"]

RULES: dict[str, Callable[[SimpleCommand], str | None]] = {
    # content readers (paths are checked)
    "cat": _content_reader(), "head": _content_reader(), "tail": _content_reader(), "wc": _any,
    "grep": _content_reader(True, ("-r", "-R", "--recursive", "--dereference-recursive")),
    "egrep": _content_reader(True, ("-r", "-R")), "fgrep": _content_reader(True, ("-r", "-R")),
    "zgrep": _content_reader(True), "zcat": _content_reader(), "sort": _content_reader(), "uniq": _content_reader(),
    "cut": _content_reader(), "jq": _content_reader(True), "tr": _any, "column": _any, "nl": _content_reader(),
    "md5sum": _any, "sha256sum": _any,
    # file system metadata
    "ls": _any, "stat": _any, "file": _any, "readlink": _any, "realpath": _any, "du": _any, "df": _any,
    "find": _find, "tree": _any, "findmnt": _any, "lsblk": _any, "test": _any, "[": _any,
    # host info
    "uname": _any, "hostname": _flags_only({"-f", "-s", "-I", "-i", "--fqdn", "--short", "-A"}), "hostnamectl": _subcommands({"status"}, True),
    "uptime": _any, "free": _any, "lscpu": _any, "nproc": _any, "id": _any, "whoami": _any, "date": _flags_only({"-u", "-R", "--utc", "-Iseconds", "+%Z", "+%z"}),
    "timedatectl": _subcommands({"status", "show"}, True), "lsb_release": _any, "getconf": _any, "arch": _any,
    "sysctl": _sysctl, "vmstat": _any, "iostat": _any, "mpstat": _any, "nvidia-smi": _flags_only({"-L", "--query", "-q"}),
    "sensors": _any,
    # processes and network
    "ps": _any, "pgrep": _any, "ss": _any, "netstat": _any, "lsof": _any, "ip": _ip, "top": _top, "pstree": _any,
    "systemctl": _systemctl, "journalctl": _journalctl, "crontab": _crontab, "loginctl": _subcommands({"list-sessions", "show-session"}),
    # containers
    "docker": _docker, "podman": _docker,
    # packages and versions
    "dpkg": _dpkg, "dpkg-query": _any, "apt": _apt, "apt-cache": _apt, "rpm": _rpm,
    "pip": _pip, "pip3": _pip, "nginx": _nginx, "apachectl": _flags_only({"-S", "-M", "-v", "-V", "-t"}),
    "which": _any, "command": _command_builtin, "type": _any, "whereis": _any,
}
for _v in VERSION_ONLY:
    RULES.setdefault(_v, _version_only)

# Commands that may only appear after a pipe (reading stdin), never with file args of their own.
PIPE_FILTERS = {"head", "tail", "grep", "egrep", "fgrep", "sort", "uniq", "wc", "cut", "tr", "column", "jq", "nl"}


def check(line: str, extra_patterns: list[str] | None = None) -> tuple[bool, str]:
    """Return (allowed, reason). reason explains a refusal."""
    parsed = parse(line)
    if not parsed.ok:
        return False, "; ".join(parsed.problems) or "empty"
    extra = [re.compile(p) for p in (extra_patterns or [])]
    for c in parsed.commands:
        text = c.text()
        if any(p.fullmatch(text) or p.fullmatch(" ".join(c.argv)) for p in extra):
            continue
        for r in c.redirects:
            if r.type in (">", ">>", ">|", "&>") and r.target != "/dev/null":
                return False, f"output redirect to {r.target} is not allowed (read-only)"
            if r.type == "<":
                why = _path_problem(r.target or "")
                if why:
                    return False, why
            if r.type in ("<<", "<<<"):
                return False, "heredocs are not needed for reads"
        rule = RULES.get(c.name)
        if rule is None:
            return False, (f"'{c.name}' is not on the read-only allowlist. "
                           "The user can allow more in settings (extra read commands).")
        if "/" in c.argv[0] and not c.argv[0].startswith(("/usr/", "/bin/", "/sbin/")):
            return False, f"run {c.name} by name, not from {c.argv[0]}"
        why = rule(c)
        if why:
            return False, why
    return True, ""
