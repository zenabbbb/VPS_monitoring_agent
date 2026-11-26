"""Memory agent tools. Definitions are in OpenAI function format (LiteLLM converts them per provider)."""
from __future__ import annotations

import fnmatch
import json
import posixpath
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from .. import config, db, paths, prom, readallow, sandbox, ssh, suggestions, web
from ..graph import render, store
from ..secretfilter import is_secret_file, mask
from ..shellparse import parse

MAX_RESULT = 12_000


@dataclass
class RunContext:
    run_id: int
    commit: str | None
    seen_paths: dict[str, set[str]] = field(default_factory=dict)   # vps -> absolute paths read
    plan: list[dict] = field(default_factory=list)
    summarized: set[str] = field(default_factory=set)               # services summarized in this run

    def dump(self) -> dict:
        return {"commit": self.commit, "seen_paths": {k: sorted(v) for k, v in self.seen_paths.items()},
                "plan": self.plan, "summarized": sorted(self.summarized)}

    @classmethod
    def load(cls, run_id: int, d: dict) -> "RunContext":
        return cls(run_id, d.get("commit"), {k: set(v) for k, v in d.get("seen_paths", {}).items()},
                   d.get("plan", []), set(d.get("summarized", [])))


def _fn(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": props, "required": required, "additionalProperties": False}}}


S = {"type": "string"}
I = {"type": "integer"}
B = {"type": "boolean"}
OBJ = {"type": "object", "additionalProperties": True}


def definitions(mode: str) -> list[dict]:
    defs = [
        _fn("list_dir", "List a folder of the code copy (relative to repo root). Junk folders are not in the copy.",
            {"path": {**S, "description": "folder, default '.'"}, "depth": {**I, "description": "1-3, default 1"}}, []),
        _fn("read_file", "Read part of a file in the code copy, with line numbers. Use offset/limit for big files.",
            {"path": S, "offset": {**I, "description": "first line, 1-based"}, "limit": {**I, "description": "max lines, default 400, max 2000"}},
            ["path"]),
        _fn("grep", "Search the code copy with an extended regex (git grep). Returns file:line:text.",
            {"pattern": S, "path": {**S, "description": "folder or file to search, default whole repo"},
             "glob": {**S, "description": "file name filter, e.g. '*.py'"}, "ignore_case": B,
             "context": {**I, "description": "lines of context, 0-5"}, "files_only": {**B, "description": "only list matching files"}},
            ["pattern"]),
        _fn("glob", "Find files in the code copy by pattern, e.g. '**/Dockerfile', 'api/**/*.py'.", {"pattern": S}, ["pattern"]),
        _fn("git_log", "Commits of the code copy (each is a snapshot of the codebase).",
            {"path": S, "max_count": {**I, "description": "default 20"}}, []),
        _fn("git_diff", "Diff between two commits of the code copy.",
            {"from_rev": S, "to_rev": {**S, "description": "default HEAD"}, "path": S, "stat_only": B}, ["from_rev"]),
        _fn("git_show", "Show a commit, or a file at a commit (path given).", {"rev": S, "path": S}, ["rev"]),
        _fn("run_script", "Run a python or bash script you write, in a sandbox: code copy read-only at /repo (cwd), "
            "no network, time limit. Use it for finder scripts (e.g. list all routes with full paths).",
            {"language": {"type": "string", "enum": ["python", "bash"]}, "code": S}, ["language", "code"]),
        _fn("ssh_read", "Run a read-only command on a server. Only allowlisted commands; output secrets are masked.",
            {"vps": {**S, "description": "server name"}, "command": S}, ["vps", "command"]),
        _fn("prometheus_query", "List what Prometheus has: active scrape targets, metric names (filter with match), "
            "or series matching a selector.",
            {"kind": {"type": "string", "enum": ["targets", "metric_names", "series"]}, "match": S}, ["kind"]),
        _fn("web_search", "Search the web (Brave). Use it to find default configs and docs for a service version.",
            {"query": S, "count": {**I, "description": "1-10, default 5"}}, ["query"]),
        _fn("web_fetch", "Fetch a public web page or raw file as text.", {"url": S, "max_chars": I}, ["url"]),
        _fn("graph_upsert_node", "Create or replace a graph node (all fields replaced).",
            {"id": S, "type": {"type": "string", "enum": sorted(store.L1_TYPES | store.L2_TYPES)}, "kind": S, "name": S,
             "service": {**S, "description": "Level 1 service name; required for Level 2 nodes"},
             "summary": {**S, "description": "one line"}, "details": OBJ, "source_file": S, "source_line": I},
            ["id", "type", "kind", "name"]),
        _fn("graph_upsert_edge", "Create or update an edge. 'uses' needs details.action (read/write/publish/call).",
            {"src": S, "dst": S, "type": {"type": "string", "enum": sorted(store.EDGE_RULES)}, "details": OBJ},
            ["src", "dst", "type"]),
        _fn("graph_delete", "Delete a node (and its edges), or one edge (src, dst, type).",
            {"node_id": S, "src": S, "dst": S, "type": S}, []),
        _fn("graph_query", "Read the graph: system_map (Level 1 markdown), service_map (Level 2 markdown of one "
            "service), node (one node with its edges), search (text), list (filter by service/type/kind).",
            {"action": {"type": "string", "enum": ["system_map", "service_map", "node", "search", "list"]},
             "service": S, "id": S, "q": S, "type": S, "kind": S}, ["action"]),
        _fn("write_summary", "Save the summary of a service (scope=<service name>) or system.md (scope='system').",
            {"scope": S, "content": {**S, "description": "markdown"}}, ["scope", "content"]),
        _fn("suggest_config_log", "Suggest a config change on a server that turns on or improves a log. "
            + ("In read-write mode it is checked and then APPLIED." if mode == "read_write" else "Read-only mode: saved, never run."),
            {"vps": S, "service": S, "title": S, "reason": {**S, "description": "what problems this log would help diagnose"},
             "commands": {"type": "array", "items": S}, "explanation": {**S, "description": "exactly what the commands do"},
             "test_command": {**S, "description": "config test, e.g. sudo nginx -t"},
             "health_check_command": {**S, "description": "e.g. systemctl is-active nginx"},
             "revises": {**I, "description": "id of a blocked suggestion to retry"}},
            ["vps", "service", "title", "reason", "commands", "explanation", "test_command", "health_check_command"]),
        _fn("suggest_code_log", "Suggest a code patch that adds log lines. Never applied by us; offered to the developer.",
            {"service": S, "title": S, "reason": S,
             "patch": {**S, "description": "unified diff (git format, a/ and b/ paths relative to repo root)"},
             "revises": I}, ["service", "title", "reason", "patch"]),
        _fn("update_plan", "Replace your step list. status: pending | in_progress | done | skipped (add a note).",
            {"items": {"type": "array", "items": {"type": "object", "properties": {
                "step": S, "status": {"type": "string", "enum": ["pending", "in_progress", "done", "skipped"]}, "note": S},
                "required": ["step", "status"]}}}, ["items"]),
    ]
    return defs


# ---------- helpers ----------

def _repo() -> Path:
    return paths.repo_dir()


def _safe_rel(p: str | None) -> str:
    p = (p or ".").strip().lstrip("/") or "."
    norm = posixpath.normpath(p)
    if norm.startswith("..") or norm.startswith(".git"):
        raise ValueError("path must be inside the code copy")
    return norm


def _git(*args: str) -> str:
    r = subprocess.run(["git", "-C", str(_repo()), *args], capture_output=True, text=True, timeout=60)
    out = r.stdout + (("\n[stderr]\n" + r.stderr) if r.returncode != 0 and r.stderr else "")
    return mask(out)


def _cut(s: str, limit: int = MAX_RESULT) -> str:
    return s if len(s) <= limit else s[:limit] + f"\n[... {len(s) - limit} more characters cut; narrow your request]"


# ---------- handlers ----------

async def t_list_dir(ctx: RunContext, path: str = ".", depth: int = 1) -> str:
    rel = _safe_rel(path)
    base = _repo() / rel
    if not base.is_dir():
        return f"ERROR: {rel} is not a folder"
    depth = max(1, min(depth or 1, 3))
    out = []
    def walk(d: Path, level: int):
        for e in sorted(d.iterdir(), key=lambda x: (not x.is_dir(), x.name)):
            if e.name == ".git":
                continue
            r = e.relative_to(_repo()).as_posix()
            out.append(("  " * (level - 1)) + (r + "/" if e.is_dir() else f"{r} ({e.stat().st_size} B)"))
            if e.is_dir() and level < depth:
                walk(e, level + 1)
            if len(out) > 1500:
                return
    walk(base, 1)
    return _cut("\n".join(out) or "(empty)")


async def t_read_file(ctx: RunContext, path: str, offset: int = 1, limit: int = 400) -> str:
    rel = _safe_rel(path)
    if is_secret_file(rel):
        return "ERROR: secret files are not readable"
    f = _repo() / rel
    if not f.is_file():
        return f"ERROR: no file {rel}"
    lines = f.read_text(errors="replace").splitlines()
    offset = max(1, offset or 1)
    limit = max(1, min(limit or 400, 2000))
    chunk = lines[offset - 1: offset - 1 + limit]
    body = "\n".join(f"{i:>6}\t{l[:2000]}" for i, l in enumerate(chunk, start=offset))
    more = f"\n[lines {offset}-{offset + len(chunk) - 1} of {len(lines)}]" if len(lines) > len(chunk) else ""
    return _cut(mask(body) + more)


async def t_grep(ctx: RunContext, pattern: str, path: str | None = None, glob: str | None = None,
                 ignore_case: bool = False, context: int = 0, files_only: bool = False) -> str:
    args = ["grep", "-n", "-I", "-E", "--no-color"]
    if ignore_case:
        args.append("-i")
    if files_only:
        args.append("-l")
    elif context:
        args += ["-C", str(max(0, min(context, 5)))]
    args += ["-e", pattern, "--"]
    spec = _safe_rel(path) if path else "."
    if glob and not (_repo() / spec).is_file():
        prefix = "" if spec == "." else spec.rstrip("/") + "/"
        args.append(f":(glob){prefix}**/{glob}")
    else:
        args.append(spec)
    out = _git(*args)
    if not out.strip():
        return "No matches."
    lines = out.splitlines()
    if len(lines) > 400:
        return _cut("\n".join(lines[:400]) + f"\n[... {len(lines) - 400} more matches; narrow the pattern or path]")
    return _cut(out)


async def t_glob(ctx: RunContext, pattern: str) -> str:
    files = _git("ls-files").splitlines()
    pat = pattern.lstrip("./")
    hits = [f for f in files if fnmatch.fnmatch(f, pat) or Path(f).match(pat) or
            (pat.startswith("**/") and fnmatch.fnmatch(f, pat[3:]))]
    if not hits:
        return "No files."
    return _cut("\n".join(hits[:1000]) + (f"\n[... {len(hits) - 1000} more]" if len(hits) > 1000 else ""))


async def t_git_log(ctx: RunContext, path: str | None = None, max_count: int = 20) -> str:
    args = ["log", f"-{max(1, min(max_count or 20, 200))}", "--format=%h %cI %s", "--stat=120,80"]
    if path:
        args += ["--", _safe_rel(path)]
    return _cut(_git(*args) or "No commits yet.")


async def t_git_diff(ctx: RunContext, from_rev: str, to_rev: str = "HEAD", path: str | None = None,
                     stat_only: bool = False) -> str:
    for r in (from_rev, to_rev):
        if r.startswith("-"):
            return "ERROR: bad revision"
    args = ["diff", "--stat" if stat_only else "-U3", from_rev, to_rev]
    if path:
        args += ["--", _safe_rel(path)]
    return _cut(_git(*args) or "No differences.")


async def t_git_show(ctx: RunContext, rev: str, path: str | None = None) -> str:
    if rev.startswith("-"):
        return "ERROR: bad revision"
    if path:
        rel = _safe_rel(path)
        if is_secret_file(rel):
            return "ERROR: secret files are not readable"
        return _cut(_git("show", f"{rev}:{rel}"))
    return _cut(_git("show", "--stat", "-U3", rev))


async def t_run_script(ctx: RunContext, language: str, code: str) -> str:
    r = await sandbox.run_script(_repo(), language, code, timeout=config.load().agent.script_timeout_s)
    return mask(r.text(MAX_RESULT))


def _record_seen(ctx: RunContext, vps: str, command: str) -> None:
    seen = ctx.seen_paths.setdefault(vps, set())
    for c in parse(command).commands:
        for a in c.argv[1:]:
            if a.startswith("/") and not any(ch in a for ch in "*?["):
                seen.add(posixpath.normpath(a))


async def t_ssh_read(ctx: RunContext, vps: str, command: str) -> str:
    cfg = config.load()
    try:
        cfg.get_vps(vps)
    except KeyError:
        return f"ERROR: unknown server {vps}. Servers: {', '.join(v.name for v in cfg.vps)}"
    ok, why = readallow.check(command, cfg.ssh.extra_read_commands)
    if not ok:
        return f"REFUSED: {why}"
    try:
        r = await ssh.run(vps, command)
    except Exception as e:
        return f"ERROR: {e}"
    if r.exit_status == 0:
        _record_seen(ctx, vps, command)
    return _cut(r.text(MAX_RESULT))


async def t_prometheus_query(ctx: RunContext, kind: str, match: str | None = None) -> str:
    try:
        return _cut(await prom.describe(kind, match))
    except Exception as e:
        return f"ERROR: {e}"


async def t_web_search(ctx: RunContext, query: str, count: int = 5) -> str:
    try:
        return await web.search(query, count)
    except Exception as e:
        return f"ERROR: {e}"


async def t_web_fetch(ctx: RunContext, url: str, max_chars: int = 20000) -> str:
    try:
        return await web.fetch(url, max(1000, min(max_chars or 20000, 60000)))
    except Exception as e:
        return f"ERROR: {e}"


async def t_graph_upsert_node(ctx: RunContext, **kw: Any) -> str:
    try:
        n = store.upsert_node(**kw, run_id=ctx.run_id, commit=ctx.commit)
    except store.GraphError as e:
        return f"ERROR: {e}"
    return f"saved node {n['id']} ({n['type']}/{n['kind']}, level {n['level']})"


async def t_graph_upsert_edge(ctx: RunContext, src: str, dst: str, type: str, details: dict | None = None) -> str:
    try:
        store.upsert_edge(src, dst, type, details)
    except store.GraphError as e:
        return f"ERROR: {e}"
    return f"saved edge {src} -{type}-> {dst}"


async def t_graph_delete(ctx: RunContext, node_id: str | None = None, src: str | None = None, dst: str | None = None,
                         type: str | None = None) -> str:
    if node_id:
        return "deleted" if store.delete_node(node_id) else "no such node"
    if src and dst and type:
        return "deleted" if store.delete_edge(src, dst, type) else "no such edge"
    return "ERROR: give node_id, or src + dst + type"


async def t_graph_query(ctx: RunContext, action: str, service: str | None = None, id: str | None = None,
                        q: str | None = None, type: str | None = None, kind: str | None = None) -> str:
    if action == "system_map":
        return _cut(render.system_markdown())
    if action == "service_map":
        return _cut(render.service_markdown(service or "")) if service else "ERROR: service needed"
    if action == "node":
        n = store.get_node(id or "")
        if not n:
            return "no such node"
        out, inn = store.edges_of(n["id"])
        return _cut(json.dumps({"node": n, "edges_out": out, "edges_in": inn}, indent=1, default=str))
    if action == "search":
        return _cut("\n".join(f"{n['id']} ({n['type']}/{n['kind']}): {n['summary']}" for n in store.search(q or "")) or "nothing found")
    if action == "list":
        ns = store.nodes(service=service, type=type, kind=kind)
        return _cut("\n".join(f"{n['id']} ({n['type']}/{n['kind']}){' [' + (n['source_file'] or '') + ']' if n['source_file'] else ''}"
                              for n in ns) or "nothing")
    return "ERROR: unknown action"


SERVICE_SUMMARY_MAX = 4000


async def t_write_summary(ctx: RunContext, scope: str, content: str) -> str:
    cfg = config.load()
    content = mask(content.strip())
    if scope == "system":
        if len(content) > cfg.agent.system_md_max_chars:
            return (f"ERROR: system.md is {len(content)} characters; the limit is {cfg.agent.system_md_max_chars}. "
                    "Shorten it: it is loaded at every investigation.")
        (paths.memory_dir() / "system.md").write_text(content + "\n")
    else:
        if store.service_node(scope) is None:
            return f"ERROR: no Level 1 service named {scope}"
        if len(content) > SERVICE_SUMMARY_MAX:
            return f"ERROR: {len(content)} characters; keep service summaries under {SERVICE_SUMMARY_MAX}"
        store.set_incomplete(scope, False)
        ctx.summarized.add(scope)
    db.execute("""INSERT INTO summaries(scope, content, updated_at) VALUES(?,?,?)
                  ON CONFLICT(scope) DO UPDATE SET content=excluded.content, updated_at=excluded.updated_at""",
               (scope, content, db.now()))
    return f"saved summary for {scope} ({len(content)} characters)"


async def t_suggest_config_log(ctx: RunContext, vps: str, service: str, title: str, reason: str, commands: list[str],
                               explanation: str, test_command: str, health_check_command: str,
                               revises: int | None = None) -> str:
    try:
        return await suggestions.suggest_config(
            run_id=ctx.run_id, vps=vps, service=service, title=title, reason=reason, commands=commands,
            explanation=explanation, test_command=test_command, health_check_command=health_check_command,
            seen=ctx.seen_paths.get(vps, set()), revises=revises)
    except KeyError as e:
        return f"ERROR: {e}"


async def t_suggest_code_log(ctx: RunContext, service: str, title: str, reason: str, patch: str,
                             revises: int | None = None) -> str:
    return await suggestions.suggest_code(run_id=ctx.run_id, service=service, title=title, reason=reason,
                                          patch=patch, revises=revises)


async def t_update_plan(ctx: RunContext, items: list[dict]) -> str:
    ctx.plan = [{"step": i.get("step", ""), "status": i.get("status", "pending"), "note": i.get("note", "")} for i in items]
    return "plan saved:\n" + plan_text(ctx.plan)


def plan_text(plan: list[dict]) -> str:
    mark = {"done": "[x]", "in_progress": "[~]", "skipped": "[-]", "pending": "[ ]"}
    return "\n".join(f"{mark.get(i['status'], '[ ]')} {i['step']}{' - ' + i['note'] if i.get('note') else ''}" for i in plan) or "(empty)"


HANDLERS: dict[str, Callable[..., Awaitable[str]]] = {
    "list_dir": t_list_dir, "read_file": t_read_file, "grep": t_grep, "glob": t_glob, "git_log": t_git_log,
    "git_diff": t_git_diff, "git_show": t_git_show, "run_script": t_run_script, "ssh_read": t_ssh_read,
    "prometheus_query": t_prometheus_query, "web_search": t_web_search, "web_fetch": t_web_fetch,
    "graph_upsert_node": t_graph_upsert_node, "graph_upsert_edge": t_graph_upsert_edge, "graph_delete": t_graph_delete,
    "graph_query": t_graph_query, "write_summary": t_write_summary, "suggest_config_log": t_suggest_config_log,
    "suggest_code_log": t_suggest_code_log, "update_plan": t_update_plan,
}


async def call(ctx: RunContext, name: str, args_json: str) -> tuple[str, bool]:
    """Run a tool. Returns (result text, is_error)."""
    h = HANDLERS.get(name)
    if h is None:
        return f"ERROR: unknown tool {name}", True
    try:
        args = json.loads(args_json or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be an object")
    except Exception as e:
        return f"ERROR: bad JSON arguments: {e}", True
    try:
        res = await h(ctx, **args)
    except TypeError as e:
        return f"ERROR: wrong arguments for {name}: {e}", True
    except Exception as e:
        return f"ERROR: {type(e).__name__}: {e}", True
    return res, res.startswith(("ERROR", "REFUSED"))
