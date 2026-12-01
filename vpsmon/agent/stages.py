"""Staged full builds and coverage tracking.

A full build runs as stages inside one run: discovery (Level 1 for the whole system), then one stage per service
(Level 2 map, logs, summary), then a wrap-up (cross-service links, system.md). Each stage starts a fresh, small
conversation with the graph so far, so a big system never needs one huge conversation. Each stage gets a share of
the token budget; vpsmon reminds the agent near the end of it and moves on when it is used up.

Coverage: vpsmon itself tracks which code folders the agent has looked at and how far each service is mapped, and
shows that to the agent regularly, so nothing depends on the model remembering it (or surviving a compaction).
"""
from __future__ import annotations

import json
import os
import posixpath
import re
from pathlib import Path

from .. import config, db, paths
from ..graph import render, store

CODE_EXT = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rb", ".php", ".java", ".kt", ".cs", ".rs",
            ".ex", ".exs", ".scala", ".vue", ".svelte", ".c", ".cc", ".cpp", ".h", ".hpp", ".swift", ".dart", ".lua",
            ".pl", ".sh", ".sql"}
# folders the agent is told to skip unless needed; never listed as "not looked at"
LOW_VALUE = re.compile(r"(^|/)(tests?|__tests__|spec|specs|e2e|fixtures?|mocks?|migrations?|alembic|generated|"
                       r"__generated__|vendor|third_party|dist|build|coverage|docs?|examples?|scripts?|\.[^/]+)(/|$)",
                       re.I)
EXPAND_OVER = 30          # a folder with more code files than this is shown by its subfolders
MAX_DEPTH = 3
DISCOVERY_SHARE = 0.25    # max share of the budget for discovery
WRAPUP_SHARE = 0.08       # kept back for the wrap-up stage
OWN_WEIGHT, THIRD_WEIGHT = 3, 1
NOTES_MAX = 1500          # per stage
NOTES_TOTAL_MAX = 6000


# ---------- code folders ----------

def code_folders(root: Path | None = None) -> list[tuple[str, int]]:
    """Folders of the code copy worth mapping, with their number of code files. Big folders are split into
    subfolders (down to depth 3); tests, migrations, generated and vendored code are left out."""
    root = root or paths.repo_dir()
    counts: dict[str, int] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        if rel == ".":
            continue
        n = sum(1 for f in filenames if os.path.splitext(f)[1].lower() in CODE_EXT)
        if n:
            parts = rel.split(os.sep)
            for i in range(1, min(len(parts), MAX_DEPTH) + 1):
                key = "/".join(parts[:i])
                counts[key] = counts.get(key, 0) + n
    out: list[tuple[str, int]] = []

    def walk(prefix: str, depth: int) -> None:
        kids = sorted(k for k in counts if k.count("/") == depth - 1 and (not prefix or k.startswith(prefix + "/")))
        for k in kids:
            if LOW_VALUE.search(k):
                continue
            if counts[k] > EXPAND_OVER and depth < MAX_DEPTH and any(
                    c.startswith(k + "/") and c.count("/") == depth for c in counts):
                walk(k, depth + 1)
            else:
                out.append((k, counts[k]))
    walk("", 1)
    return out


def mark_looked(ctx, tool: str, args: dict) -> None:
    """Remember which repo paths the agent really looked at (reads and targeted searches)."""
    p = None
    if tool == "read_file":
        p = args.get("path")
    elif tool in ("grep", "list_dir"):
        p = args.get("path")
    elif tool == "glob":
        pat = str(args.get("pattern") or "")
        p = pat.split("*", 1)[0].rsplit("/", 1)[0] if "/" in pat.split("*", 1)[0] else None
    if not p:
        return
    p = posixpath.normpath(str(p).lstrip("/"))
    if p in (".", ""):
        return
    ctx.looked.add(p)


def _is_looked(folder: str, looked: set[str]) -> bool:
    return any(p == folder or p.startswith(folder + "/") or folder.startswith(p + "/") for p in looked)


# ---------- services ----------

def service_rows() -> list[dict]:
    """Every Level 1 service with how far it is mapped."""
    have = {r["scope"] for r in db.query("SELECT scope FROM summaries")}
    rows = []
    for s in store.nodes(type="service"):
        name = s["name"]
        l2 = db.one("SELECT COUNT(*) n FROM nodes WHERE service=? AND level=2", (name,))["n"]  # type: ignore[index]
        logs = db.one("SELECT COUNT(*) n FROM nodes WHERE service=? AND kind='log_source'", (name,))["n"]  # type: ignore[index]
        rows.append({"name": name, "id": s["id"], "l2": l2, "logs": logs, "summary": name in have,
                     "own": is_own(s)})
    return rows


THIRD_PARTY = "none (third-party)"
ROOT_WORDS = {".", "./", "/", "repo root", "root", "repository root", "the repo", "the repository", "repo",
              "repository", "whole repo", "whole repository", "the whole repo", "the whole repository", "repo root dir"}


def _code_roots() -> list[Path]:
    roots = [paths.repo_dir()]
    try:
        cb = config.load().codebase_path
        if cb:
            roots.append(Path(cb))
    except Exception:
        pass
    return roots


def _top_folders(limit: int = 15) -> str:
    for r in _code_roots():
        try:
            names = sorted(p.name for p in r.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            continue
        if names:
            return ", ".join(names[:limit]) + (", ..." if len(names) > limit else "")
    return "(none)"


def parse_code_folder(value) -> tuple[str | None, str, str]:
    """Check and clean a service's code_folder. Returns (value to store, note, error). Accepted: one or more folders
    from the repo root ("src/app", "src/app, worker"), "." for the whole repository (also "repo root" and the like),
    an absolute path inside the codebase folder (turned into a repo path), or "none (third-party)". A short note
    in brackets after a valid path is split off. Anything else is an error the agent can act on."""
    raw = str(value or "").strip().strip("`'\"").strip()
    low = raw.lower()
    if not raw:
        return None, "", "code_folder is empty"
    if low.startswith("none") or low in ("third-party", "third party", "n/a", "-"):
        return THIRD_PARTY, "", ""
    main, note = raw, ""
    if "(" in raw:
        main, note = raw.split("(", 1)[0].strip(), raw[raw.index("("):].strip()
    if main.lower().strip().rstrip("/") in ROOT_WORDS or main.strip() == "/":
        return ".", note, ""
    roots = _code_roots()
    out: list[str] = []
    for part in re.split(r"[,;]", main):
        p = part.strip().strip("`'\"").rstrip("/")
        if p.startswith("./"):
            p = p[2:]
        if not p:
            continue
        if p.startswith("/"):
            rel = None
            for r in roots[1:]:
                try:
                    rel = Path(p).resolve().relative_to(r.resolve()).as_posix()
                    break
                except (ValueError, OSError):
                    continue
            if rel is None:
                return None, "", f"'{p}' is a path on the server, not a folder in the repository"
            if rel in ("", "."):
                return ".", note, ""
            p = rel
        if " " in p or ".." in p.split("/"):
            return None, "", f"'{p}' is not a folder path"
        hit = next((r / p for r in roots if (r / p).exists()), None)
        if hit is None:
            return None, "", f"there is no folder '{p}' in the repository"
        if hit.is_file():
            p = posixpath.dirname(p) or "."
            if p == ".":
                return ".", note, ""
        out.append(p)
    if not out:
        return None, "", "no folder given"
    return ", ".join(dict.fromkeys(out)), note, ""


def code_folder_error(value) -> str:
    """The message the agent gets when a code_folder cannot be used."""
    _, _, err = parse_code_folder(value)
    return (f'code_folder "{str(value)[:100]}" cannot be used: {err}. Write a folder path from the repository root '
            f'(top-level folders: {_top_folders()}), "." if the service runs the whole repository, or '
            f'"{THIRD_PARTY}" for software you did not write. Only the path; put server paths in deploy_path.')


def _details_of(node: dict) -> dict:
    d = node.get("details") or {}
    if isinstance(d, str):
        try:
            d = json.loads(d)
        except ValueError:
            d = {}
    return d if isinstance(d, dict) else {}


def is_own(node: dict) -> bool:
    """A service whose code is in the repository (vs third-party software like postgres or nginx), from its
    code_folder. New values are checked when saved (see parse_code_folder); older free-text values are read
    leniently: "repo root", or any word that is a repo folder or a path inside the codebase folder."""
    folder = str(_details_of(node).get("code_folder") or "")
    norm, _, _ = parse_code_folder(folder)
    if norm:
        return norm != THIRD_PARTY
    low = folder.lower()
    if not folder or low.startswith("none"):
        return False
    if re.search(r"\b(repo|repository) root\b|\bwhole (repo|repository)\b", low):
        return True
    for tok in re.split(r"[\s,;()]+", folder):
        tok = tok.strip().strip("'\"`").rstrip("/")
        if tok and tok not in (".", "none") and parse_code_folder(tok)[0] not in (None, THIRD_PARTY):
            return True
    return False


def own_label(node: dict | None) -> str:
    return "your code" if node and is_own(node) else "third-party"


def code_folder_problems() -> list[str]:
    """What discovery must fix before it may finish: services without a usable code_folder, and no service at
    all running the repository's code (vpsmon is always given a repository)."""
    out, own = [], 0
    for s in store.nodes(type="service"):
        v = _details_of(s).get("code_folder")
        if v is None or not parse_code_folder(v)[0]:
            out.append(f"{s['name']}: " + ("no code_folder" if v is None else code_folder_error(v)))
        elif is_own(s):
            own += 1
    if not out and store.nodes(type="service") and own == 0:
        out.append("every service has code_folder none (third-party), but at least one service runs the code in "
                   "this repository: check which one and give it its repo folder (or \".\")")
    return out


def other_entry_points(service: str | None, limit: int = 200) -> str:
    """Entry points of the other services, by id, so a stage can link to them exactly."""
    rows = db.query("SELECT id, service, name FROM nodes WHERE type='entry_point' AND service IS NOT ? "
                    "ORDER BY service, id LIMIT ?", (service, limit + 1))
    out = [f"- {r['service']}: {r['id']}" for r in rows[:limit]]
    if len(rows) > limit:
        out.append("[... more; use graph_query]")
    return "\n".join(out) or "(none yet)"


def coverage_text(ctx, used: int, budget: int) -> str:
    rows = service_rows()
    svc = " | ".join(f"{r['name']}{'' if r['own'] else ' (3rd-party)'}: L2 {r['l2']}, logs {r['logs']}, "
                     f"summary {'yes' if r['summary'] else 'NO'}" for r in rows) or "none yet"
    lines = ["[vpsmon coverage]", f"Services: {svc}"]
    st = ctx.stage
    if st:
        cur = st["list"][st["index"]]
        spent = used - cur["start_tokens"]
        lines.append(f"Stage {st['index'] + 1} of {len(st['list'])}: {stage_label(cur)}; {spent:,} of "
                     f"{cur['allowance']:,} stage tokens used.")
    folders = getattr(ctx, "_folders", None)
    if folders is None:
        try:
            folders = code_folders()
        except OSError:
            folders = []
        ctx._folders = folders
    todo = sorted(((f, n) for f, n in folders if not _is_looked(f, ctx.looked)), key=lambda x: -x[1])
    if folders:
        done = len(folders) - len(todo)
        shown = ", ".join(f"{f} ({n})" for f, n in todo[:20]) + (f", and {len(todo) - 20} more" if len(todo) > 20 else "")
        lines.append(f"Code folders looked at: {done} of {len(folders)}." + (
            f" Not yet (code files): {shown}" if todo else ""))
    return "\n".join(lines)


# ---------- stages ----------

def stage_label(s: dict) -> str:
    return {"discovery": "discovery (Level 1, all servers)", "wrapup": "wrap-up (links between services, system.md)"
            }.get(s["kind"], f"service \"{s.get('service')}\"")


def new_state() -> dict:
    return {"index": 0, "list": [{"kind": "discovery", "status": "running", "allowance": 0, "start_tokens": 0}],
            "notes": [], "warned": False, "over_turns": 0}


def _weight(row: dict) -> int:
    return OWN_WEIGHT if row["own"] else THIRD_WEIGHT


def add_service_stages(state: dict) -> list[str]:
    """After discovery (and again before wrap-up): one stage per service that has none yet."""
    staged = {s.get("service") for s in state["list"] if s["kind"] == "service"}
    rows = order_by_calls([r for r in service_rows() if r["name"] not in staged])
    wrap = next((i for i, s in enumerate(state["list"]) if s["kind"] == "wrapup"), None)
    new = [{"kind": "service", "service": r["name"], "weight": _weight(r), "status": "pending",
            "allowance": 0, "start_tokens": 0} for r in rows]
    if wrap is None:
        state["list"] += new + [{"kind": "wrapup", "status": "pending", "allowance": 0, "start_tokens": 0}]
    else:
        state["list"][wrap:wrap] = new
    return [f"{r['name']} ({'your code' if r['own'] else 'third-party'})" for r in rows]


def _loops(ids: list[str], calls: dict[str, set[str]]) -> list[list[str]]:
    """Strongly connected components (Tarjan, without recursion): groups of services that can all reach each other
    through talks_to links. A service in no loop is a group of one."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    groups: list[list[str]] = []
    n = 0
    for start in ids:
        if start in index:
            continue
        index[start] = low[start] = n
        n += 1
        stack.append(start)
        on_stack.add(start)
        work = [(start, iter(sorted(calls[start])))]
        while work:
            v, it = work[-1]
            w = next(it, None)
            if w is not None:
                if w not in index:
                    index[w] = low[w] = n
                    n += 1
                    stack.append(w)
                    on_stack.add(w)
                    work.append((w, iter(sorted(calls[w]))))
                elif w in on_stack:
                    low[v] = min(low[v], index[w])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == index[v]:
                group = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    group.append(w)
                    if w == v:
                        break
                groups.append(group)
    return groups


def order_by_calls(rows: list[dict]) -> list[dict]:
    """Services that get called first (talks_to targets before their callers), so when a caller is mapped, the
    entry points it calls already exist and can be linked. Loops: services that call each other form one group
    (a strongly connected component); groups are ordered called-first like single services, so a service outside
    a loop never jumps ahead of the loop it calls. Ties, and the order inside a loop: own services first, then by
    name. Without loops this is a plain called-first order."""
    by_id = {r["id"]: r for r in rows}
    calls: dict[str, set[str]] = {r["id"]: set() for r in rows}   # id -> ids it talks to (must come first)
    for e in db.query("SELECT src, dst FROM edges WHERE type='talks_to'"):
        if e["src"] in calls and e["dst"] in by_id and e["dst"] != e["src"]:
            calls[e["src"]].add(e["dst"])
    key = lambda r: (not r["own"], r["name"])
    groups = [sorted((by_id[i] for i in g), key=key) for g in _loops(sorted(by_id), calls)]
    group_of = {r["id"]: gi for gi, g in enumerate(groups) for r in g}
    needs = [{group_of[d] for r in g for d in calls[r["id"]]} - {gi} for gi, g in enumerate(groups)]
    out: list[dict] = []
    done: set[int] = set()
    while len(done) < len(groups):
        ready = [gi for gi in range(len(groups)) if gi not in done and needs[gi] <= done]
        nxt = min(ready, key=lambda gi: key(groups[gi][0]))   # never empty: the groups have no loops between them
        out += groups[nxt]
        done.add(nxt)
    return out


def allowance(state: dict, used: int, budget: int) -> int:
    """Token allowance for the current stage: a fair share of what is left, by weight (own services 3, third-party
    1), with a reserve kept for the wrap-up. Unused tokens of earlier stages flow to the later ones."""
    cur = state["list"][state["index"]]
    left = max(budget - used, 0)
    if cur["kind"] == "discovery":
        return int(budget * DISCOVERY_SHARE)
    if cur["kind"] == "wrapup":
        return left
    reserve = int(budget * WRAPUP_SHARE)
    rest = [s for s in state["list"][state["index"]:] if s["kind"] == "service"]
    total_w = sum(s.get("weight", 1) for s in rest) or 1
    return max(int((left - reserve) * cur.get("weight", 1) / total_w), 0)


def add_note(state: dict, label: str, text: str) -> None:
    text = (text or "").strip()
    if text:
        state["notes"].append(f"## From stage {label}\n{text[:NOTES_MAX]}")


def notes_text(state: dict) -> str:
    out, size = [], 0
    for n in reversed(state["notes"]):
        if size + len(n) > NOTES_TOTAL_MAX:
            break
        out.insert(0, n)
        size += len(n)
    return "\n\n".join(out) or "(none)"


def task_for(state: dict, budget: int) -> str:
    from . import prompts
    cur = state["list"][state["index"]]
    head = (f"Staged full build: stage {state['index'] + 1} of {len(state['list'])}, {stage_label(cur)}. "
            f"Token allowance for this stage: {cur['allowance']:,} (whole run: {budget:,}). Use update_plan for this "
            f"stage's steps only.")
    if cur["kind"] == "discovery":
        return head + "\n\n" + prompts.STAGE_DISCOVERY
    graph = render.system_markdown()
    if len(graph) > 12000:
        graph = graph[:12000] + "\n[... more; use graph_query]"
    ctx = (f"\n\n# The graph so far (Level 1)\n{graph}\n\n# Level 2 maps so far\n{render.l2_index()}\n\n"
           f"# Entry points of other services (link to these ids)\n{other_entry_points(cur.get('service'))}\n\n"
           f"# Notes from earlier stages\n{notes_text(state)}")
    if cur["kind"] == "service":
        node = store.service_node(cur["service"]) or {}
        own = is_own(node) if node else True
        body = (prompts.STAGE_OWN_SERVICE if own else prompts.STAGE_THIRD_PARTY).format(service=cur["service"])
        return head + ctx + "\n\n" + body
    sums = db.query("SELECT scope, content FROM summaries WHERE scope<>'system' ORDER BY scope")
    sums_text = "\n\n".join(f"## {r['scope']}\n{r['content']}" for r in sums) or "(none yet)"
    return (head + ctx + "\n\n# Service summaries written so far (check their claims)\n" + sums_text
            + "\n\n# Log suggestions so far (check their claims too)\n" + suggestions_text() + "\n\n"
            + prompts.STAGE_WRAPUP)


SUGGESTION_REASON_MAX = 600


def suggestions_text() -> str:
    """The suggestions the wrap-up checks: each with the claim it rests on and what it says today's behavior is."""
    rows = db.query("SELECT id, kind, status, service, title, reason, default_source FROM log_suggestions "
                    "WHERE status NOT IN ('withdrawn', 'undone') ORDER BY id")
    out = []
    for r in rows:
        line = f"- #{r['id']} [{r['kind']}, {r['status']}] {r['service'] or '-'}: {r['title']}\n  reason: " \
               f"{(r['reason'] or '')[:SUGGESTION_REASON_MAX]}"
        if r["default_source"]:
            line += f"\n  today's behavior, checked in: {r['default_source'][:SUGGESTION_REASON_MAX]}"
        out.append(line)
    return "\n".join(out) or "(none)"
