"""Run agent-written scripts in bubblewrap: no network, read-only code copy, private /tmp, limits.

Also used for the local dry run of write commands (with one writable folder).
"""
from __future__ import annotations

import asyncio
import os
import resource
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

MAX_OUT = 100_000


@dataclass
class SandboxResult:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool = False

    def text(self, limit: int = 30_000) -> str:
        out = self.stdout
        if self.stderr.strip():
            out += ("\n[stderr]\n" if out else "[stderr]\n") + self.stderr
        if len(out) > limit:
            out = out[:limit] + f"\n[... {len(out) - limit} more characters cut]"
        head = "[timed out]" if self.timed_out else f"[exit {self.exit_code}]"
        return f"{head}\n{out}"


def available() -> bool:
    return shutil.which("bwrap") is not None


def self_test() -> tuple[bool, str]:
    """Really start a sandbox with the same options as run_script, so a broken setup (e.g. a systemd setting that
    stops bwrap from mounting /proc) is reported instead of failing later inside the agent."""
    import subprocess
    if not available():
        return False, "bubblewrap (bwrap) is not installed"
    try:
        r = subprocess.run(_base_args() + ["true"], capture_output=True, text=True, timeout=20)
    except Exception as e:
        return False, f"bubblewrap failed to start: {e}"
    if r.returncode != 0:
        return False, f"bubblewrap cannot start a sandbox: {r.stderr.strip()[:300]}"
    return True, "ok"


def _limits() -> None:
    resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))        # 2 GB memory
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 << 20, 64 << 20))   # 64 MB per written file
    resource.setrlimit(resource.RLIMIT_NOFILE, (512, 512))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _base_args() -> list[str]:
    args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
            "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin", "--setenv", "HOME", "/tmp",
            "--setenv", "LANG", "C.UTF-8", "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
            "--ro-bind", "/usr", "/usr", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for p in ("/bin", "/sbin", "/lib", "/lib64", "/lib32", "/etc/alternatives", "/etc/ld.so.cache",
              "/etc/ld.so.conf", "/etc/ld.so.conf.d", "/etc/localtime", "/etc/mime.types"):
        if os.path.lexists(p):
            args += ["--ro-bind", p, p] if not os.path.islink(p) else ["--symlink", os.readlink(p), p]
    return args


async def _run(args: list[str], timeout: int) -> SandboxResult:
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                stdin=asyncio.subprocess.DEVNULL, preexec_fn=_limits)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return SandboxResult(proc.returncode, out[:MAX_OUT].decode(errors="replace"), err[:MAX_OUT].decode(errors="replace"))
    except asyncio.TimeoutError:
        proc.kill()
        out, err = await proc.communicate()
        return SandboxResult(None, out[:MAX_OUT].decode(errors="replace"), err[:MAX_OUT].decode(errors="replace"), True)


async def run_script(repo: Path, language: str, code: str, timeout: int = 60, hide_git: bool = False) -> SandboxResult:
    """Run a python or bash script with the code copy mounted read-only at /repo (cwd).
    hide_git: cover /repo/.git with an empty folder, so the script cannot read the history."""
    if not available():
        return SandboxResult(None, "", "bubblewrap (bwrap) is not installed; scripts are disabled")
    if language not in ("python", "bash"):
        return SandboxResult(None, "", "language must be python or bash")
    with tempfile.TemporaryDirectory(prefix="vpsmon-script-") as d:
        name = "script.py" if language == "python" else "script.sh"
        script = Path(d) / name
        script.write_text(code)
        interp = ["python3", "-I", f"/script/{name}"] if language == "python" else ["bash", f"/script/{name}"]
        hide = ["--tmpfs", "/repo/.git", "--remount-ro", "/repo/.git"] if hide_git and (repo / ".git").exists() else []
        args = (_base_args() + ["--ro-bind", str(repo), "/repo"] + hide
                + ["--ro-bind", d, "/script", "--chdir", "/repo"] + interp)
        return await _run(args, timeout)


async def run_in_scratch(scratch: Path, command: str, timeout: int = 30) -> SandboxResult:
    """Dry run: run a shell command line with only `scratch` writable (mounted at /scratch)."""
    if not available():
        return SandboxResult(None, "", "bubblewrap (bwrap) is not installed; dry runs are disabled")
    args = _base_args() + ["--bind", str(scratch), "/scratch", "--chdir", "/scratch", "bash", "-o", "pipefail", "-c", command]
    return await _run(args, timeout)
