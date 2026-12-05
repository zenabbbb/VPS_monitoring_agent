"""SSH access to the VPSes. One cached connection per VPS. Every output is secret-masked.

All remote commands go through run(); this is the single place where the future anonymizer and
Jev gate will plug in for the monitoring agent.
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass

import asyncssh

from . import config, paths, secrets_store
from .secretfilter import mask

MAX_OUTPUT = 200_000


def cut_middle(text: str, limit: int, head_lines: int = 20) -> str:
    """Too long: keep the first lines and as much of the end as fits, with a note where the middle was dropped
    (the end of a log is its newest part)."""
    if len(text) <= limit:
        return text
    lines = text.split("\n")
    head = "\n".join(lines[:head_lines])
    if len(head) > limit // 4:
        head = head[: limit // 4]
    room = max(limit - len(head) - 80, 0)
    tail = text[len(text) - room:] if room else ""
    if "\n" in tail:
        tail = tail[tail.index("\n") + 1:]                 # start the end part on a whole line
    dropped = text[len(head): len(text) - len(tail)]
    n = dropped.count("\n")
    return f"{head}\n[... {n:,} lines ({len(dropped):,} characters) in the middle cut ...]\n{tail}"


@dataclass
class Result:
    exit_status: int | None
    stdout: str
    stderr: str
    truncated: bool = False

    def text(self, limit: int = 30_000, keep: str = "head") -> str:
        out = self.stdout
        if self.stderr.strip():
            out += ("\n[stderr]\n" if out else "[stderr]\n") + self.stderr
        if len(out) > limit:
            if keep == "both":
                out = cut_middle(out, limit) + "\n[output was long: narrow the command to see the cut part]"
            else:
                out = out[:limit] + f"\n[... {len(out) - limit} more characters cut; narrow the command]"
        return f"[exit {self.exit_status}]\n{out}"


class _TofuKnownHosts:
    """Trust on first use: remember each VPS host key; refuse if it later changes."""

    def __init__(self) -> None:
        self.file = paths.known_hosts_file()

    def load(self) -> dict[str, str]:
        if not self.file.exists():
            return {}
        out = {}
        for line in self.file.read_text().splitlines():
            if line.strip():
                host, key = line.split(" ", 1)
                out[host] = key
        return out

    def check_or_store(self, host: str, key: asyncssh.SSHKey) -> None:
        known = self.load()
        exported = key.export_public_key().decode().strip()
        if host in known:
            if known[host] != exported:
                raise asyncssh.HostKeyNotVerifiable(
                    f"Host key for {host} changed. If this is expected, remove its line from {self.file}.")
            return
        with open(self.file, "a") as f:
            f.write(f"{host} {exported}\n")


class _Client(asyncssh.SSHClient):
    def __init__(self, hostid: str) -> None:
        self.hostid = hostid

    def validate_host_public_key(self, host, addr, port, key) -> bool:
        _TofuKnownHosts().check_or_store(self.hostid, key)
        return True


_conns: dict[str, asyncssh.SSHClientConnection] = {}
_locks: dict[str, asyncio.Lock] = {}


async def connect_raw(ip: str, port: int, user: str, private_key: str, timeout: int = 15) -> asyncssh.SSHClientConnection:
    key = asyncssh.import_private_key(private_key)
    hostid = f"[{ip}]:{port}"
    conn, _ = await asyncio.wait_for(
        asyncssh.create_connection(lambda: _Client(hostid), ip, port=port, username=user, client_keys=[key],
                                   known_hosts=asyncssh.import_known_hosts(""), agent_path=None, keepalive_interval=30),
        timeout=timeout)
    return conn


async def _conn(vps_name: str) -> asyncssh.SSHClientConnection:
    lock = _locks.setdefault(vps_name, asyncio.Lock())
    async with lock:
        c = _conns.get(vps_name)
        if c is not None and not c.is_closed():
            return c
        cfg = config.load()
        v = cfg.get_vps(vps_name)
        key = secrets_store.get(secrets_store.ssh_key_name(vps_name))
        if not key:
            raise RuntimeError(f"no SSH key saved for {vps_name}")
        c = await connect_raw(v.ip, v.port, v.user, key)
        _conns[vps_name] = c
        return c


async def close_all() -> None:
    for c in list(_conns.values()):
        c.close()
    _conns.clear()


def _is_docker_logs(command: str) -> bool:
    """True when every docker/podman call in the command reads logs (docker logs, docker container logs,
    docker compose logs, docker-compose logs). A line that also inspects something keeps the inspect masking."""
    from .readallow import docker_words
    from .shellparse import parse
    try:
        cmds = [c for c in parse(command).commands if c.name in ("docker", "podman", "docker-compose", "podman-compose")]
    except Exception:
        return False
    if not cmds:
        return False
    for c in cmds:
        words = docker_words(c.argv[1:])[0]
        if c.name.endswith("-compose"):
            words = ["compose"] + words
        if words[:1] in (["compose"], ["container"]):
            words = words[1:]
        if words[:1] != ["logs"]:
            return False
    return True


def _mask_docker_inspect(text: str) -> str:
    """Docker/podman output: mask Env values, secrets passed as command arguments (Cmd, Args, Entrypoint,
    Healthcheck.Test, e.g. redis-server --requirepass X), and labels whose name looks secret."""
    from .secretfilter import ARG_FLAG, mask_argv

    def walk(o):
        if isinstance(o, dict):
            for k, v in list(o.items()):
                if k == "Env" and isinstance(v, list):
                    o[k] = [e.split("=", 1)[0] + "=[MASKED:env]" if isinstance(e, str) and "=" in e else e for e in v]
                elif k in ("Cmd", "Args", "Entrypoint", "Test") and isinstance(v, list):
                    o[k] = mask_argv(v)
                elif k == "Labels" and isinstance(v, dict):
                    o[k] = {lk: ("[MASKED:label]" if ARG_FLAG.match("--" + lk.split(".")[-1]) else lv) for lk, lv in v.items()}
                elif k in ("Path", "Command") and isinstance(v, str):
                    o[k] = mask(v)
                else:
                    walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)

    def one(s: str) -> str | None:
        try:
            data = json.loads(s)
        except Exception:
            return None
        walk(data)
        return json.dumps(data, indent=1)

    whole = one(text)
    if whole is not None:
        return whole
    lines = text.splitlines()
    if lines and all(one(l) is not None for l in lines if l.strip()):        # --format '{{json .}}': one JSON per line
        return "\n".join(one(l) if l.strip() else l for l in lines)
    return re.sub(r'("[A-Za-z_][A-Za-z0-9_]*=)([^"]*)(")', r"\1[MASKED:env]\3", text)


async def run(vps_name: str, command: str, timeout: int | None = None, raw: bool = False,
              input: str | None = None, max_output: int | None = None, keep: str = "head") -> Result:
    """Run a command that has ALREADY been checked by the caller. Output is masked unless raw=True
    (raw is only for our own backup/restore plumbing, never shown to the LLM)."""
    timeout = timeout or config.load().ssh.command_timeout_s
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            conn = await _conn(vps_name)
            r = await asyncio.wait_for(conn.run(command, check=False, input=input), timeout=timeout)
            break
        except (asyncssh.ConnectionLost, asyncssh.DisconnectError, BrokenPipeError, ConnectionResetError) as e:
            _conns.pop(vps_name, None)
            last_err = e
        except asyncio.TimeoutError:
            return Result(None, "", f"timed out after {timeout}s")
    else:
        raise RuntimeError(f"SSH to {vps_name} failed: {last_err}")
    out = r.stdout if isinstance(r.stdout, str) else (r.stdout or b"").decode(errors="replace")
    err = r.stderr if isinstance(r.stderr, str) else (r.stderr or b"").decode(errors="replace")
    cap = max_output or MAX_OUTPUT
    truncated = len(out) > cap
    if truncated:
        out = cut_middle(out, cap) if keep == "both" else out[:cap]
    if not raw:
        # any form: inspect, image inspect, --format json, ... but not log text: a container's JSON log lines would
        # be re-indented into many lines (and the time on each line lost). Logs get the normal mask below.
        if re.search(r"\b(docker|podman)(-compose)?\b", command) and not _is_docker_logs(command):
            out = _mask_docker_inspect(out)
        out, err = mask(out), mask(err)
    return Result(r.exit_status, out, err, truncated)
