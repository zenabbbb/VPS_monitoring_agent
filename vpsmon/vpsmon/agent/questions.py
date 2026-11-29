"""The 7 map questions of an own-code service stage, and whether each one is answered.

A question is answered by nodes in the service's Level 2 map, or by a "none found" answer (mark_none) that says
what was checked. vpsmon checks this before it lets an own-code service stage finish, so "done" no longer depends
only on the model's own plan. The check only looks at whether each question has an answer, never at how it was
found. Thin answers (one library where ten matter) are not caught here; the stage instructions ask for detail.
"""
from __future__ import annotations

import json
import re

from .. import db
from ..graph import store

QUESTIONS: dict[str, str] = {
    "starts": "What gives the service work to do?",
    "passes": "Which main parts of the code handle the work after it comes in?",
    "stores": "What does it store, and where?",
    "calls": "What does it call outside itself?",
    "settings": "What settings change how it behaves, and where are they set?",
    "depends": "What does it depend on?",
    "logs": "Where does it log?",
}

STORE_KINDS = {"table", "cache", "queue", "topic", "file_store", "data_dir", "database", "collection", "bucket"}
TABLE_KINDS = {"table", "collection"}             # what a link to a database server needs
CACHE_KINDS = {"cache", "queue", "topic"}         # what a link to a cache or queue server needs
CALL_KINDS = {"external_api"}
SETTING_KINDS = {"setting", "config_file"}
DB_SERVICE_KINDS = {"database"}
CACHE_SERVICE_KINDS = {"cache", "queue"}
CHECKED_MIN = 15


def _details(n: dict) -> dict:
    d = n.get("details") or {}
    if isinstance(d, str):
        try:
            d = json.loads(d)
        except ValueError:
            d = {}
    return d if isinstance(d, dict) else {}


def _tag(n: dict) -> str:
    return str(_details(n).get("answers") or "").strip().lower()


def _answers_by_nodes(q: str, n: dict) -> bool:
    t, k = n["type"], n["kind"]
    if _tag(n) == q:
        return True
    return {
        "starts": t == "entry_point",
        "passes": t == "component",
        "stores": t == "resource" and k in STORE_KINDS,
        "calls": t == "resource" and k in CALL_KINDS,
        "settings": t == "resource" and k in SETTING_KINDS,
        "depends": t == "dependency",
        "logs": t == "resource" and k == "log_source",
    }[q]


def none_answers(service: str) -> dict[str, str]:
    return {r["question"]: r["checked"] for r in db.query(
        "SELECT question, checked FROM service_answers WHERE service=?", (service,))}


def _linked_kinds(service: str) -> list[tuple[str, str]]:
    """(name, kind) of the services this one talks_to at Level 1."""
    node = store.service_node(service)
    if not node:
        return []
    rows = db.query("SELECT n.name, n.kind FROM edges e JOIN nodes n ON n.id = e.dst "
                    "WHERE e.src=? AND e.type='talks_to' AND n.type='service'", (node["id"],))
    return [(r["name"], r["kind"]) for r in rows]


def _link_gap(service: str, hits: list[dict]) -> str:
    """The Level 1 links say what the service touches: a link to a database server needs table nodes, a link to a
    cache or queue server needs cache or queue nodes. A tagged node of a new kind counts for either."""
    def new_kind(n: dict) -> bool:
        return _tag(n) == "stores" and n["kind"] not in STORE_KINDS
    gaps = []
    for name, kind in sorted(_linked_kinds(service)):
        if kind in DB_SERVICE_KINDS and not any(n["kind"] in TABLE_KINDS or new_kind(n) for n in hits):
            gaps.append(f"it talks to {name} but has no table nodes")
        if kind in CACHE_SERVICE_KINDS and not any(n["kind"] in CACHE_KINDS or new_kind(n) for n in hits):
            gaps.append(f"it talks to {name} but has no cache or queue nodes")
    return "; ".join(gaps)


# A table or outside-API node only counts as an answer when its details say where to look: the monitoring agent
# uses these nodes to jump straight to the code or the remote end, and a bare name does not let it.
CODE_REF = re.compile(r"[\w./-]+\.(?:py|js|mjs|cjs|ts|tsx|jsx|go|rb|php|java|kt|cs|rs|ex|exs|scala|sql|vue|svelte)\b")
TARGET_KEYS = ("host", "hosts", "url", "urls", "target", "endpoint", "base_url", "env_var", "address")
SHOW_MAX = 8


_FILES: dict = {"at": 0.0, "files": set()}
FILES_TTL = 60


def _repo_files() -> set[str]:
    """Code file paths of the repository copy and the codebase folder (relative), cached for a minute."""
    import os
    import time
    from .stages import _code_roots
    if time.time() - _FILES["at"] < FILES_TTL and _FILES["files"]:
        return _FILES["files"]
    out: set[str] = set()
    for root in _code_roots():
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "node_modules"]
            rel = os.path.relpath(dirpath, root)
            for f in filenames:
                out.add(f if rel == "." else f"{rel}/{f}".replace(os.sep, "/"))
    _FILES.update(at=time.time(), files=out)
    return out


def _file_exists(ref: str) -> bool:
    """A file named in details: a path from the repo root, or the end of one ("services/orders.py", "orders.py")."""
    ref = ref.lstrip("./")
    files = _repo_files()
    return ref in files or any(f.endswith("/" + ref) for f in files)


def _flat(d) -> str:
    return json.dumps(d, default=str) if d else ""


def _detail_gap(n: dict) -> str:
    """What a node's details lack for it to count as an answer, or "" if nothing."""
    d = _details(n)
    if n["kind"] in TABLE_KINDS:
        refs = CODE_REF.findall(_flat(d))
        if not refs:
            return "functions"
        if not any(_file_exists(r) for r in refs):
            return "files"
    elif n["kind"] in CALL_KINDS:
        if not any(d.get(k) for k in TARGET_KEYS) and "://" not in _flat(d):
            return "host"
    return ""


def _detail_text(bad: list[dict], what: str) -> str:
    names = ", ".join(n["name"] for n in bad[:SHOW_MAX]) + (f" and {len(bad) - SHOW_MAX} more" if len(bad) > SHOW_MAX else "")
    if what == "files":
        return (f"{len(bad)} table node(s) name files that are not in the repository: {names}. Name the real files "
                "of the functions that read or write them (paths from the repo root)")
    if what == "functions":
        return (f"{len(bad)} table node(s) do not say which functions read or write them: {names}. Add "
                "details.functions with the main 3-5, with their files (e.g. \"create_order in services/orders.py\")")
    return (f"{len(bad)} outside-API node(s) do not say where they call: {names}. Add details.host (or details.url, "
            "or the env var or setting that holds it in details.env_var)")


def status(service: str) -> list[dict]:
    """One row per question: id, question, state ('nodes' | 'none' | 'open'), and why (what is missing, or what
    was checked for a none-found answer). Table and outside-API nodes without the details that say where to look
    keep their question open, whatever mark_none says (they exist; they are just not usable yet)."""
    nodes = [n for n in store.nodes(service=service) if n["level"] == 2]
    nones = none_answers(service)
    out = []
    for q, text in QUESTIONS.items():
        hits = [n for n in nodes if _answers_by_nodes(q, n)]
        missing = _link_gap(service, hits) if q == "stores" else ""
        thin = {}
        for n in hits:
            g = _detail_gap(n)
            if g:
                thin.setdefault(g, []).append(n)
        detail = "; ".join(_detail_text(v, k) for k, v in thin.items())
        if hits and not missing and not detail:
            out.append({"id": q, "question": text, "state": "nodes", "why": f"{len(hits)} node(s)"})
        elif detail:
            out.append({"id": q, "question": text, "state": "open", "why": "; ".join(x for x in (missing, detail) if x)})
        elif q in nones:
            out.append({"id": q, "question": text, "state": "none", "why": nones[q]})
        else:
            out.append({"id": q, "question": text, "state": "open", "why": missing or "no nodes and no mark_none"})
    return out


def open_questions(service: str) -> list[dict]:
    return [r for r in status(service) if r["state"] == "open"]


def nudge_text(service: str, rows: list[dict]) -> str:
    lines = "\n".join(f"- [{r['id']}] {r['question']} ({r['why']})" for r in rows)
    return (f"Before finishing \"{service}\", these questions have no answer:\n{lines}\n\n"
            "Save nodes for them, or call mark_none(service, question, checked) with what you checked. If it does "
            "not exist here, use mark_none. Never save a node you have no evidence for.")


_PATH = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)+[\w.*-]*|[\w-]+\.(?:py|js|ts|tsx|jsx|go|rb|php|java|kt|cs|rs|toml|"
                   r"json|ya?ml|cfg|ini|conf|txt|lock|xml|gradle|mod))(?![\w/-])")


def repo_paths(text: str) -> list[str]:
    """Repo-relative paths named in a mark_none 'checked' text (absolute server paths are left out)."""
    return [m.group(1).rstrip("/.").rstrip("*").rstrip("/") for m in _PATH.finditer(text)
            if not m.group(1).startswith("/") and not m.group(0).startswith("http")]


def mark_none(ctx, service: str, question: str, checked: str) -> str:
    from .stages import _is_looked
    q = (question or "").strip().lower().strip("[]")
    if q not in QUESTIONS:
        return f"ERROR: question must be one of: {', '.join(QUESTIONS)}"
    node = store.service_node(service)
    if node is None:
        return f"ERROR: no Level 1 service named {service}"
    service = node["name"]
    checked = (checked or "").strip()
    if len(checked) < CHECKED_MIN:
        return ("ERROR: say what you checked (the files or folders you read or searched, or the commands you ran), "
                "so a person can judge it")
    named = repo_paths(checked)
    if named and not any(_is_looked(p, ctx.looked) for p in named):
        return (f"ERROR: you name {', '.join(named[:5])} but have not read or searched there in this run. Check it "
                "first, then call mark_none again.")
    db.execute("""INSERT INTO service_answers(service, question, checked, run_id, updated_at) VALUES(?,?,?,?,?)
                  ON CONFLICT(service, question) DO UPDATE SET checked=excluded.checked, run_id=excluded.run_id,
                  updated_at=excluded.updated_at""", (service, q, checked[:1000], ctx.run_id, db.now()))
    return f"saved: {service} [{q}] none found ({checked[:120]})"
