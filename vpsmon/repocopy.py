"""The agent's private git copy of the codebase.

A scanner checks the codebase folder every 30 s (file sizes and times, junk folders skipped).
When files changed and nothing else changed for `quiet_minutes`, it copies them into the copy and
commits with a timestamp message like "2026-11-26 14:00". The copy is never pushed anywhere.
"""
from __future__ import annotations

import asyncio
import fnmatch
import logging
import os
import shutil
import threading
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

from . import config, db, paths
from .secretfilter import is_secret_file

log = logging.getLogger("vpsmon.repo")

JUNK_DIRS = {
    "node_modules", ".venv", "venv", "env", ".env.d", "__pycache__", "dist", "build", ".next", ".nuxt", ".output",
    "target", ".git", ".hg", ".svn", ".cache", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", "coverage",
    ".coverage", "htmlcov", ".gradle", "vendor", "bower_components", ".terraform", ".idea", ".vscode", ".parcel-cache",
    ".turbo", ".svelte-kit", ".angular", "site-packages", ".eggs", "Pods", "DerivedData", ".dart_tool", ".pub-cache",
}
JUNK_FILES = ["*.pyc", "*.pyo", "*.class", "*.o", "*.so", "*.dll", "*.dylib", "*.exe", "*.a", "*.jar", "*.war",
              "*.zip", "*.tar", "*.tar.gz", "*.tgz", "*.gz", "*.7z", "*.rar", "*.iso", "*.img", "*.mp4", "*.mov",
              "*.mp3", "*.wav", "*.sqlite", "*.sqlite3", "*.db", "*.log", ".DS_Store", "*.swp", "*.map"]

SCAN_INTERVAL_S = 30


def _excluded(rel: str, is_dir: bool, extra: list[str]) -> bool:
    name = rel.rsplit("/", 1)[-1]
    if is_dir and name in JUNK_DIRS:
        return True
    if not is_dir and (any(fnmatch.fnmatch(name, g) for g in JUNK_FILES) or is_secret_file(name)):
        return True
    for pat in extra:
        p = pat.rstrip("/")
        if fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(name, p) or rel == p or rel.startswith(p + "/"):
            return True
    return False


def scan(src: Path, extra: list[str], max_bytes: int) -> dict[str, tuple[int, int]]:
    """Map relative path -> (size, mtime_ns) for every file we would copy."""
    out: dict[str, tuple[int, int]] = {}
    for root, dirs, files in os.walk(src, followlinks=False):
        rel_root = os.path.relpath(root, src)
        rel_root = "" if rel_root == "." else rel_root + "/"
        dirs[:] = [d for d in dirs if not _excluded(rel_root + d, True, extra)]
        for f in files:
            rel = rel_root + f
            if _excluded(rel, False, extra):
                continue
            full = os.path.join(root, f)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if not os.path.isfile(full) or os.path.islink(full) or st.st_size > max_bytes:
                continue
            out[rel] = (st.st_size, st.st_mtime_ns)
    return out


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(paths.repo_dir()), *args], capture_output=True, text=True, check=check)


def ensure_repo() -> None:
    d = paths.repo_dir()
    if not (d / ".git").exists():
        d.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(d)], check=True)
        _git("config", "user.name", "vpsmon")
        _git("config", "user.email", "vpsmon@localhost")
        _git("config", "commit.gpgsign", "false")


def head() -> str | None:
    r = _git("rev-parse", "HEAD", check=False)
    return r.stdout.strip() if r.returncode == 0 else None


_sync_lock = threading.Lock()


def sync_now() -> str | None:
    """Copy changed files into the copy and commit. Returns the new commit sha, or None if nothing changed.
    One sync at a time: the watcher's first copy of a big repo can still be running when a build starts and syncs
    too; two `git add` at once fail on git's index lock."""
    with _sync_lock:
        return _sync_now()


def _sync_now() -> str | None:
    cfg = config.load()
    src = Path(cfg.codebase_path)
    if not src.is_dir():
        raise RuntimeError(f"codebase path {src} does not exist")
    ensure_repo()
    dst = paths.repo_dir()
    files = scan(src, cfg.repo.extra_excludes, cfg.repo.max_file_size_kb * 1024)
    for rel in files:
        s, d = src / rel, dst / rel
        try:
            ds = d.stat()
            if ds.st_size == files[rel][0] and ds.st_mtime_ns == files[rel][1]:
                continue
        except FileNotFoundError:
            pass
        d.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(s, d)
        except OSError as e:
            log.warning("cannot copy %s: %s", rel, e)
    for root, dirs, fs in os.walk(dst):
        if ".git" in dirs:
            dirs.remove(".git")
        for f in fs:
            rel = os.path.relpath(os.path.join(root, f), dst)
            if rel not in files:
                os.remove(os.path.join(root, f))
    _git("add", "-A")
    if not _git("status", "--porcelain").stdout.strip():
        db.kv_set("repo.last_sync", db.now())
        return None
    msg = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    _git("commit", "-q", "-m", msg)
    db.kv_set("repo.last_sync", db.now())
    return head()


def status() -> dict:
    last = None
    if (paths.repo_dir() / ".git").exists():
        r = _git("log", "-1", "--format=%H%x00%s%x00%cI", check=False)
        if r.returncode == 0 and r.stdout.strip():
            sha, msg, t = r.stdout.strip().split("\x00")
            last = {"sha": sha, "message": msg, "time": t}
    return {"last_commit": last, "last_sync": db.kv_get("repo.last_sync"),
            "pending_since": _watcher.pending_since if _watcher else None, "watching": bool(_watcher and _watcher.running)}


class Watcher:
    def __init__(self, on_commit: Callable[[str | None, str], Awaitable[None]]):
        self.on_commit = on_commit
        self.running = False
        self.pending_since: str | None = None
        self._last_change: datetime | None = None
        self._snapshot: dict | None = None

    async def loop(self) -> None:
        self.running = True
        try:
            await self.startup()
            while True:
                await asyncio.sleep(SCAN_INTERVAL_S)
                try:
                    await self._tick()
                except Exception:
                    log.exception("repo scan failed")
        finally:
            self.running = False

    async def startup(self) -> None:
        """Catch up at start. The snapshot is taken BEFORE the sync, so a change made while it runs (or before
        the first scan) is still seen as a change by _tick instead of silently becoming the baseline."""
        cfg = config.load()
        self._snapshot = await asyncio.to_thread(scan, Path(cfg.codebase_path), cfg.repo.extra_excludes,
                                                 cfg.repo.max_file_size_kb * 1024)
        await self._sync_and_notify()

    async def _tick(self) -> None:
        cfg = config.load()
        snap = await asyncio.to_thread(scan, Path(cfg.codebase_path), cfg.repo.extra_excludes, cfg.repo.max_file_size_kb * 1024)
        now = datetime.now(timezone.utc)
        if self._snapshot is not None and snap != self._snapshot:
            self._last_change = now
            if not self.pending_since:
                self.pending_since = db.now()
        self._snapshot = snap
        if self._last_change and (now - self._last_change).total_seconds() >= cfg.repo.quiet_minutes * 60:
            self._last_change = None
            self.pending_since = None
            await self._sync_and_notify()

    async def _sync_and_notify(self) -> None:
        before = head()
        sha = await asyncio.to_thread(sync_now)
        if sha:
            log.info("code copy committed %s", sha[:10])
            await self.on_commit(before, sha)


_watcher: Watcher | None = None


def start(on_commit: Callable[[str | None, str], Awaitable[None]]) -> asyncio.Task:
    global _watcher
    _watcher = Watcher(on_commit)
    return asyncio.create_task(_watcher.loop(), name="repo-watcher")
