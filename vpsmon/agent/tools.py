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
from ..writeflow import jev
from ..shellparse import parse

MAX_RESULT = 12_000


@dataclass
class RunContext:
    run_id: int
    commit: str | None
    seen_paths: dict[str, set[str]] = field(default_factory=dict)   # vps -> absolute paths read
    plan: list[dict] = field(default_factory=list)
    summarized: set[str] = field(default_factory=set)               # services summarized in this run
    jev_reads: dict[str, str | None] = field(default_factory=dict)  # (vps, command) -> None if passed, else reason
    looked: set[str] = field(default_factory=set)                   # repo paths read or searched (coverage)
    stage: dict | None = None                                       # staged full build state (see stages.py)
    turns: int = 0
    fetched: set[str] = field(default_factory=set)                  # web pages fetched in this run
    ran: list[str] = field(default_factory=list)                    # server commands that ran in this run

    def dump(self) -> dict:
        return {"commit": self.commit, "seen_paths": {k: sorted(v) for k, v in self.seen_paths.items()},
                "plan": self.plan, "summarized": sorted(self.summarized), "looked": sorted(self.looked),
                "stage": self.stage, "turns": self.turns, "fetched": sorted(self.fetched), "ran": self.ran[-500:]}

    @classmethod
    def load(cls, run_id: int, d: dict) -> "RunContext":
        c = cls(run_id, d.get("commit"), {k: set(v) for k, v in d.get("seen_paths", {}).items()},
                d.get("plan", []), set(d.get("summarized", [])))
        c.looked, c.stage, c.turns = set(d.get("looked", [])), d.get("stage"), d.get("turns", 0)
        c.fetched, c.ran = set(d.get("fetched", [])), list(d.get("ran", []))
        return c


def _fn(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": props, "required": required, "additionalProperties": False}}}


S = {"type": "string"}
I = {"type": "integer"}
B = {"type": "boolean"}
OBJ = {"type": "object", "additionalProperties": True}


def definitions(mode: str, has_search: bool = True) -> list[dict]:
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
        _fn("graph_upsert_node", "Create or update a graph node. Fields you leave out keep their current value; "
            "details, if given, replace the old details.",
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
        _fn("mark_none", "For a service whose code you map: say that one of the stage's map questions has no answer "
            "here (nothing exists), and what you checked. Use it instead of inventing a node.",
            {"service": S, "question": {"type": "string", "enum": ["starts", "passes", "stores", "calls", "settings",
                                                                    "depends", "logs"]},
             "checked": {**S, "description": "what you read, searched or ran, e.g. 'grepped src/ for requests, "
                                             "urlopen and SDK imports; none outside tests'"}},
            ["service", "question", "checked"]),
        _fn("write_summary", "Save the summary of a service (scope=<service name>) or system.md (scope='system').",
            {"scope": S, "content": {**S, "description": "markdown"}}, ["scope", "content"]),
        _fn("suggest_config_log", "Suggest a config change on a server that turns on or improves a log. "
            + ("In read-write mode it is checked and then APPLIED." if mode == "read_write" else "Read-only mode: saved, never run."),
            {"vps": S, "service": S, "title": S, "reason": {**S, "description": "what problems this log would help diagnose"},
             "commands": {"type": "array", "items": S}, "explanation": {**S, "description": "exactly what the commands do"},
             "test_command": {**S, "description": "config test, e.g. sudo nginx -t"},
             "health_check_command": {**S, "description": "e.g. systemctl is-active nginx"},
             "default_source": {**S, "description": "what the program does today without this change, and where "
                                "you checked it in this run: the live value (the command you ran), the docs page "
                                "for this version (a URL you fetched), or its default file or source on the server "
                                "(the path you read). A setting missing from the config is not evidence of the "
                                "default."},
             "revises": {**I, "description": "id of a blocked suggestion to retry"}},
            ["vps", "service", "title", "reason", "commands", "explanation", "test_command", "health_check_command",
             "default_source"]),
        _fn("withdraw_suggestion", "Take back a log suggestion you found to rest on a wrong claim (for example the "
            "log is already on or already rotated by default). Say why.",
            {"id": I, "reason": S}, ["id", "reason"]),
        _fn("suggest_code_log", "Suggest code changes that add log lines, as find-and-replace edits on the code copy. "
            "vpsmon builds the git patch. Never applied by us; offered to the developer.",
            {"service": S, "title": S, "reason": S,
             "edits": {"type": "array", "description": "applied in order", "items": {"type": "object", "properties": {
                 "file": {**S, "description": "path relative to the repo root"},
                 "old_text": {**S, "description": "exact text to replace, copied from the file (unique in it); "
                                                   "empty only to create a new file"},
                 "new_text": {**S, "description": "replacement text"}},
                 "required": ["file", "old_text", "new_text"]}},
             "revises": I}, ["service", "title", "reason", "edits"]),
        _fn("update_plan", "Replace your step list. status: pending | in_progress | done | skipped (add a note).",
            {"items": {"type": "array", "items": {"type": "object", "properties": {
                "step": S, "status": {"type": "string", "enum": ["pending", "in_progress", "done", "skipped"]}, "note": S},
                "required": ["step", "status"]}}}, ["items"]),
    ]
    if not has_search:
        defs = [d for d in defs if d["function"]["name"] != "web_search"]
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
    pat = pattern.removeprefix("./")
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
    r = await sandbox.run_script(_repo(), language, code, timeout=config.load().agent.script_timeout_s,
                                 hide_git=getattr(ctx, "hide_git", False))
    return mask(r.text(MAX_RESULT))


CONTENT_READERS = {"cat", "head", "tail", "grep", "egrep", "fgrep", "zgrep", "zcat", "nl", "jq", "column", "sort",
                   "uniq", "cut", "sed"}
LISTERS = {"ls", "find", "tree"}
NO_CONTENT_FLAGS = {"-q", "--quiet", "--silent", "-l", "-L", "-c", "--count", "--files-with-matches",
                    "--files-without-match"}


def _record_seen(ctx: RunContext, vps: str, command: str) -> None:
    """Remember what the agent really saw: files whose CONTENT was printed ("f:path") and folders that were listed
    ("d:path"). A change may only edit files it saw, or create files in folders it listed."""
    seen = ctx.seen_paths.setdefault(vps, set())
    for c in parse(command).commands:
        args = c.argv[1:]
        paths_ = [a for a in args if a.startswith("/") and not any(ch in a for ch in "*?[")]
        if c.name in CONTENT_READERS:
            if any(a in NO_CONTENT_FLAGS or (a.startswith("-") and not a.startswith("--") and set(a[1:]) & set("qlLc"))
                   for a in args if c.name in ("grep", "egrep", "fgrep", "zgrep")):
                continue
            if c.name == "sed" and not any(a == "-n" or (a.startswith("-") and "n" in a[1:]) for a in args):
                continue
            for a in paths_:
                seen.add("f:" + posixpath.normpath(a))
        elif c.name in LISTERS:
            for a in paths_:
                seen.add("d:" + posixpath.normpath(a))


async def checked_run(ctx: RunContext, vps: str, command: str, **run_kw: Any) -> tuple["ssh.Result | None", str]:
    """Run a server command after lock 1 (vpsmon's rules) and lock 2 (Jev, where it decides). Returns (result, "")
    or (None, the refusal or error text). Every read on a server goes through here."""
    cfg = config.load()
    try:
        cfg.get_vps(vps)
    except KeyError:
        return None, f"ERROR: unknown server {vps}. Servers: {', '.join(v.name for v in cfg.vps)}"
    logs = getattr(ctx, "allow_logs", False)     # monitoring agent: log contents allowed, secrets still blocked
    folders: list[str] = []
    if "/home" in command or "~" in command:    # only then do home folders matter (saves an SSH call)
        from .. import appfolders
        folders = await appfolders.get(vps)
    d = readallow.classify(command, cfg.ssh.extra_read_commands, allow_logs=logs, app_folders=folders)
    # vpsmon's own rules decide. Jev only gets a say where the rules cannot: a program they do not know (Jev may
    # allow it) and commands allowed by the user's own patterns. A hard refusal can never be overridden.
    if d.status == "refused" or (d.status == "unknown" and not cfg.jev.enabled):
        return None, f"REFUSED: {d.reason}"
    ask_jev = cfg.jev.enabled and (d.status in ("unknown", "extra") or cfg.jev.check_all_reads)
    if ask_jev:
        if not cfg.jev.url:
            return None, "REFUSED: Jev is turned on but has no URL, so this command cannot be checked. Ask the user to set it."
        key = f"{vps}\n{command}"
        if key not in ctx.jev_reads:
            v = await jev.check_read(vps=vps, command=command, mode="monitor" if logs else "memory",
                                     unknown=d.unknown)
            ctx.jev_reads[key] = None if v.passed else "; ".join(v.reasons)
        if ctx.jev_reads[key]:
            return None, (f"REFUSED by Jev: {ctx.jev_reads[key]}" + (f" (vpsmon's rules do not know "
                          f"{', '.join(d.unknown)}, so Jev decided; find the fact another way)" if d.unknown else ""))
    try:
        r = await ssh.run(vps, command, **run_kw)
    except Exception as e:
        return None, f"ERROR: {e}"
    if r.exit_status == 0:
        _record_seen(ctx, vps, command)
    ctx.ran.append(command)
    return r, ""


async def t_ssh_read(ctx: RunContext, vps: str, command: str) -> str:
    logs = getattr(ctx, "allow_logs", False)
    # monitoring agent: long output keeps its start and its end (the newest log lines), not only the start
    r, why = await checked_run(ctx, vps, command, **({"keep": "both"} if logs else {}))
    if r is None:
        return why
    return r.text(MAX_RESULT, keep="both") if logs else _cut(r.text(MAX_RESULT))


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
        out = await web.fetch(url, max(1000, min(max_chars or 20000, 60000)))
    except Exception as e:
        return f"ERROR: {e}"
    ctx.fetched.add(url.split("#", 1)[0])
    return out


async def t_graph_upsert_node(ctx: RunContext, **kw: Any) -> str:
    old = store.get_node(str(kw.get("id", "")).strip())
    given = kw.get("details") if isinstance(kw.get("details"), dict) else None   # what this call sets
    if old:  # fields left out keep their current value
        for f in ("service", "summary", "details", "source_file", "source_line"):
            if f not in kw and old.get(f) not in (None, "", {}):
                kw[f] = old[f]
    if kw.get("type") == "service":
        err = _check_code_folder(kw, old, given)
        if err:
            return f"ERROR: {err}"
    try:
        n = store.upsert_node(**kw, run_id=ctx.run_id, commit=ctx.commit)
    except store.GraphError as e:
        return f"ERROR: {e}"
    return f"saved node {n['id']} ({n['type']}/{n['kind']}, level {n['level']})"


def _check_code_folder(kw: dict, old: dict | None, given: dict | None) -> str:
    """A service's code_folder decides whether it is mapped from code or from config, so it is checked and cleaned
    when this call sets it. New details that leave it out keep the old value (new details replace old ones)."""
    from .stages import code_folder_error, parse_code_folder
    if given is None:
        return ""
    d = dict(given)
    if "code_folder" not in d:
        old_d = (old or {}).get("details")
        if isinstance(old_d, dict) and old_d.get("code_folder") is not None:
            d["code_folder"] = old_d["code_folder"]
            kw["details"] = d
        return ""
    norm, note, err = parse_code_folder(d["code_folder"])
    if err:
        return code_folder_error(d["code_folder"])
    d["code_folder"] = norm
    if note and "code_folder_note" not in d:
        d["code_folder_note"] = note
    kw["details"] = d
    return ""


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
        node = store.service_node(scope)
        if node is None:
            return f"ERROR: no Level 1 service named {scope}"
        scope = node["name"]   # always store under the service's real name, never an alias like its id
        if len(content) > SERVICE_SUMMARY_MAX:
            return f"ERROR: {len(content)} characters; keep service summaries under {SERVICE_SUMMARY_MAX}"
        store.set_incomplete(scope, _still_open(ctx, node))
        ctx.summarized.add(scope)
    db.execute("""INSERT INTO summaries(scope, content, updated_at) VALUES(?,?,?)
                  ON CONFLICT(scope) DO UPDATE SET content=excluded.content, updated_at=excluded.updated_at""",
               (scope, content, db.now()))
    return f"saved summary for {scope} ({len(content)} characters)"


def _still_open(ctx: RunContext, node: dict) -> bool:
    """In a staged build, an own-code service stays incomplete while one of its map questions has no answer."""
    if not ctx.stage:
        return False
    from .questions import open_questions
    from .stages import is_own
    return is_own(node) and bool(open_questions(node["name"]))


async def t_mark_none(ctx: RunContext, service: str, question: str, checked: str) -> str:
    from .questions import mark_none
    return mark_none(ctx, service, question, checked)


DEFAULT_SOURCE_MIN = 20


def default_source_problem(ctx: RunContext, text: str) -> str:
    """A config suggestion says what the program does today. That claim must point to something checked in this
    run: a command that ran, a page that was fetched, or a file whose content was read on a server."""
    text = (text or "").strip()
    if len(text) < DEFAULT_SOURCE_MIN:
        return ("default_source is required: say what the program does today without this change and where you "
                "checked it in this run (the command you ran, the docs URL you fetched, or the default file or source "
                "you read on the server)")
    flat = " ".join(text.split())
    if any(len(c) >= 6 and " ".join(c.split()) in flat for c in ctx.ran):
        return ""
    if any(u in text or u.rstrip("/") in text for u in ctx.fetched):
        return ""
    read = {p[2:] for seen in ctx.seen_paths.values() for p in seen if p.startswith("f:")}
    if any(p in text for p in read):
        return ""
    return ("default_source does not point to anything you checked in this run. Name the exact command you ran, the "
            "URL you fetched with web_fetch, or a server file whose content you read; check it first if you have not. "
            "A setting missing from the config file only means the default applies; find the default itself.")


async def t_suggest_config_log(ctx: RunContext, vps: str, service: str, title: str, reason: str, commands: list[str],
                               explanation: str, test_command: str, health_check_command: str,
                               default_source: str = "", revises: int | None = None) -> str:
    why = default_source_problem(ctx, default_source)
    if why:
        return f"ERROR: {why}"
    try:
        return await suggestions.suggest_config(
            run_id=ctx.run_id, vps=vps, service=service, title=title, reason=reason, commands=commands,
            explanation=explanation, test_command=test_command, health_check_command=health_check_command,
            seen=ctx.seen_paths.get(vps, set()), revises=revises, default_source=default_source.strip())
    except KeyError as e:
        return f"ERROR: {e}"


async def t_withdraw_suggestion(ctx: RunContext, id: int, reason: str) -> str:
    if len((reason or "").strip()) < 10:
        return "ERROR: say why the suggestion is wrong"
    return suggestions.withdraw(int(id), reason.strip())


async def t_suggest_code_log(ctx: RunContext, service: str, title: str, reason: str, edits: list[dict],
                             revises: int | None = None) -> str:
    return await suggestions.suggest_code(run_id=ctx.run_id, service=service, title=title, reason=reason,
                                          edits=edits, revises=revises)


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
    "suggest_code_log": t_suggest_code_log, "update_plan": t_update_plan, "mark_none": t_mark_none,
    "withdraw_suggestion": t_withdraw_suggestion,
}


# These do blocking work (files, git, rendering); run them in a thread so the dashboard and other tools stay responsive.
THREADED = {"list_dir", "read_file", "grep", "glob", "git_log", "git_diff", "git_show", "graph_query"}


def _in_thread(h, ctx, args):
    import asyncio as _a
    return _a.run(h(ctx, **args))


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
    from .stages import mark_looked
    mark_looked(ctx, name, args)
    try:
        if name in THREADED:
            import asyncio
            res = await asyncio.to_thread(_in_thread, h, ctx, args)
        else:
            res = await h(ctx, **args)
    except TypeError as e:
        return f"ERROR: wrong arguments for {name}: {e}", True
    except Exception as e:
        return f"ERROR: {type(e).__name__}: {e}", True
    return res, res.startswith(("ERROR", "REFUSED"))
