"""Knowledge graph stored in SQLite.

Level 1 (system): host, process, service, job.
Level 2 (one per service): entry_point, resource, component, dependency.
Kinds are open: the agent may add a new kind if it fits one of the types and is high level.
Node content (details) is free-form JSON; the plan only fixes types, edges and examples.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .. import db

L1_TYPES = {"host", "process", "service", "job"}
L2_TYPES = {"entry_point", "resource", "component", "dependency"}

KNOWN_KINDS: dict[str, str] = {
    # L1 service kinds
    "backend": "service", "frontend": "service", "database": "service", "worker": "service", "cache": "resource",
    "queue": "resource", "proxy": "service",
    # L2
    "backend_route": "entry_point", "frontend_page": "entry_point", "queue_consumer": "entry_point",
    "scheduled_job": "entry_point",
    "module": "component", "middleware": "component", "service_class": "component", "repository": "component",
    "client": "component",
    "table": "resource", "file_store": "resource", "external_api": "resource", "setting": "resource",
    "topic": "resource", "log_source": "resource",
    "library": "dependency", "framework": "dependency",
}
# 'cache' and 'queue' are both a service kind (L1, e.g. redis as a service) and a resource kind (L2).
SERVICE_KINDS = {"backend", "frontend", "database", "worker", "cache", "queue", "proxy"}

EDGE_RULES: dict[str, tuple[set[str], set[str]]] = {
    "runs_on": ({"process", "job"}, {"host"}),
    "part_of": ({"process", "job"}, {"service"}),
    "talks_to": ({"service"}, {"service"}),
    "exposes": ({"service"}, {"entry_point"}),
    "contains": ({"service"}, {"component"}),
    "passes_through": ({"entry_point"}, {"component"}),
    "calls": ({"entry_point", "component"}, {"entry_point"}),
    "uses": ({"entry_point", "component"}, {"resource"}),
    "triggered_by": ({"entry_point"}, {"resource"}),
    "holds": ({"service"}, {"resource"}),
    "depends_on": ({"service"}, {"dependency"}),
    "writes_to": ({"service", "component", "process"}, {"resource"}),
}
USES_ACTIONS = {"read", "write", "publish", "call"}


class GraphError(ValueError):
    pass


def _norm_kind(kind: str) -> str:
    k = re.sub(r"[^a-z0-9]+", "_", kind.strip().lower()).strip("_")
    if not k:
        raise GraphError("kind is empty")
    return k


def _row(r: dict | None) -> dict | None:
    if r is None:
        return None
    r = dict(r)
    r["details"] = json.loads(r["details"] or "{}")
    r["flagged"] = bool(r["flagged"])
    r["incomplete"] = bool(r["incomplete"])
    return r


def _edge(r: dict) -> dict:
    r = dict(r)
    r["details"] = json.loads(r["details"] or "{}")
    return r


def get_node(node_id: str) -> dict | None:
    return _row(db.one("SELECT * FROM nodes WHERE id=?", (node_id,)))


def service_node(name: str) -> dict | None:
    """Find a Level 1 service by its name, its node id ('svc:api') or its id without the prefix ('api')."""
    if not name:
        return None
    r = db.one("SELECT * FROM nodes WHERE type='service' AND name=?", (name,))
    if r is None:
        r = db.one("SELECT * FROM nodes WHERE type='service' AND (id=? OR id=?)", (name, f"svc:{name}"))
    return _row(r)


def upsert_node(*, id: str, type: str, kind: str, name: str, service: str | None = None, summary: str = "",
                details: dict | None = None, source_file: str | None = None, source_line: int | None = None,
                run_id: int | None = None, commit: str | None = None) -> dict:
    id = id.strip()
    if not id or len(id) > 300:
        raise GraphError("id must be 1-300 characters")
    if type not in L1_TYPES | L2_TYPES:
        raise GraphError(f"type must be one of {sorted(L1_TYPES | L2_TYPES)}")
    kind = _norm_kind(kind)
    if type == "service" and kind not in SERVICE_KINDS:
        # services may have new kinds too, but keep them in the service family
        pass
    elif kind in KNOWN_KINDS and KNOWN_KINDS[kind] != type and not (type == "service" and kind in SERVICE_KINDS) \
            and not (type == "resource" and kind == "database"):   # a database inside a database server
        raise GraphError(f"kind '{kind}' belongs to type '{KNOWN_KINDS[kind]}', not '{type}'")
    level = 1 if type in L1_TYPES else 2
    if level == 2:
        if not service:
            raise GraphError("Level 2 nodes need 'service' (the Level 1 service name they belong to)")
        svc = service_node(service)
        if svc is not None:
            service = svc["name"]
        if svc is None:
            names = [r["name"] for r in db.query("SELECT name FROM nodes WHERE type='service' ORDER BY name")]
            raise GraphError(f"no Level 1 service named '{service}'. 'service' is the service NAME, not its id. "
                             f"Existing names: {names or 'none yet; create the service node first'}")
    if type == "service":
        service = name
    if details is not None and not isinstance(details, dict):
        raise GraphError("details must be an object")
    existing = db.one("SELECT type, name FROM nodes WHERE id=?", (id,))
    if existing and type == "service" and existing["name"] != name:
        _move_summary(existing["name"], name)           # a renamed service keeps its summary
    if existing and existing["type"] != type:
        raise GraphError(f"node {id} already exists with type {existing['type']}; delete it first to change type")
    with db.tx() as c:
        c.execute(
            """INSERT INTO nodes(id, level, service, type, kind, name, summary, details, source_file, source_line,
                                 updated_at, updated_commit, run_id)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET level=excluded.level, service=excluded.service, kind=excluded.kind,
                 name=excluded.name, summary=excluded.summary, details=excluded.details,
                 source_file=excluded.source_file, source_line=excluded.source_line, updated_at=excluded.updated_at,
                 updated_commit=excluded.updated_commit, run_id=excluded.run_id, flagged=0, flag_note=NULL""",
            (id, level, service, type, kind, name, summary or "", json.dumps(details or {}), source_file, source_line,
             db.now(), commit, run_id))
    return get_node(id)  # type: ignore[return-value]


def _move_summary(old: str, new: str) -> None:
    """Move a service summary to a new scope, keeping the newest if both exist."""
    a = db.one("SELECT content, updated_at FROM summaries WHERE scope=?", (old,))
    if a is None:
        return
    b = db.one("SELECT content, updated_at FROM summaries WHERE scope=?", (new,))
    with db.tx() as c:
        if b is None or a["updated_at"] > b["updated_at"]:
            c.execute("INSERT INTO summaries(scope, content, updated_at) VALUES(?,?,?) ON CONFLICT(scope) DO UPDATE "
                      "SET content=excluded.content, updated_at=excluded.updated_at", (new, a["content"], a["updated_at"]))
        c.execute("DELETE FROM summaries WHERE scope=?", (old,))


def merge_alias_summaries() -> int:
    """One-time clean-up: summaries stored under a service alias (its id, or the id without 'svc:') are moved to the
    service's name, keeping the newest. Returns how many were moved."""
    moved = 0
    names = {r["name"] for r in db.query("SELECT name FROM nodes WHERE type='service'")}
    for r in db.query("SELECT scope FROM summaries WHERE scope<>'system'"):
        if r["scope"] in names:
            continue
        node = service_node(r["scope"])
        if node is not None:
            _move_summary(r["scope"], node["name"])
            moved += 1
    return moved


def upsert_edge(src: str, dst: str, type: str, details: dict | None = None) -> dict:
    if type not in EDGE_RULES:
        raise GraphError(f"edge type must be one of {sorted(EDGE_RULES)}")
    a, b = get_node(src), get_node(dst)
    if a is None or b is None:
        raise GraphError(f"missing node: {src if a is None else dst}")
    froms, tos = EDGE_RULES[type]
    if a["type"] not in froms or b["type"] not in tos:
        fits = sorted(t for t, (f, to) in EDGE_RULES.items() if a["type"] in f and b["type"] in to)
        raise GraphError(f"{type} goes from {sorted(froms)} to {sorted(tos)}; got {a['type']} -> {b['type']}. "
                         f"Edge types that fit {a['type']} -> {b['type']}: {fits or 'none'}")
    details = details or {}
    if type == "uses" and details.get("action") not in USES_ACTIONS:
        raise GraphError(f"'uses' edges need details.action in {sorted(USES_ACTIONS)}")
    if type == "writes_to" and b["kind"] != "log_source":
        raise GraphError("writes_to must point to a log_source node")
    with db.tx() as c:
        c.execute("""INSERT INTO edges(src,dst,type,details,updated_at) VALUES(?,?,?,?,?)
                     ON CONFLICT(src,dst,type) DO UPDATE SET details=excluded.details, updated_at=excluded.updated_at""",
                  (src, dst, type, json.dumps(details), db.now()))
    return _edge(db.one("SELECT * FROM edges WHERE src=? AND dst=? AND type=?", (src, dst, type)))  # type: ignore[arg-type]


def delete_node(node_id: str) -> bool:
    with db.tx() as c:
        return c.execute("DELETE FROM nodes WHERE id=?", (node_id,)).rowcount > 0


def delete_edge(src: str, dst: str, type: str) -> bool:
    with db.tx() as c:
        return c.execute("DELETE FROM edges WHERE src=? AND dst=? AND type=?", (src, dst, type)).rowcount > 0


def nodes(level: int | None = None, service: str | None = None, type: str | None = None,
          kind: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM nodes WHERE 1=1", []
    for col, val in (("level", level), ("service", service), ("type", type), ("kind", kind)):
        if val is not None:
            sql += f" AND {col}=?"
            args.append(val)
    return [_row(r) for r in db.query(sql + " ORDER BY type, kind, name", args)]  # type: ignore[misc]


def edges_for(ids: set[str]) -> list[dict]:
    if not ids:
        return []
    out = []
    for e in db.query("SELECT * FROM edges ORDER BY type, src, dst"):
        if e["src"] in ids or e["dst"] in ids:
            out.append(_edge(e))
    return out


def edges_of(node_id: str) -> tuple[list[dict], list[dict]]:
    out = [_edge(r) for r in db.query("SELECT * FROM edges WHERE src=?", (node_id,))]
    inn = [_edge(r) for r in db.query("SELECT * FROM edges WHERE dst=?", (node_id,))]
    return out, inn


def level1() -> tuple[list[dict], list[dict]]:
    ns = nodes(level=1)
    ids = {n["id"] for n in ns}
    es = [e for e in edges_for(ids) if e["src"] in ids and e["dst"] in ids]
    return ns, es


def level2(service: str) -> tuple[list[dict], list[dict]]:
    ns = nodes(level=2, service=service)
    ids = {n["id"] for n in ns}
    svc = service_node(service)
    if svc:
        ids.add(svc["id"])
    es = [e for e in edges_for(ids) if e["src"] in ids and e["dst"] in ids]
    return ns, es


def services() -> list[dict]:
    out = []
    for s in nodes(type="service"):
        cnt = db.one("SELECT COUNT(*) AS n FROM nodes WHERE level=2 AND service=?", (s["name"],))["n"]  # type: ignore[index]
        out.append({"name": s["name"], "id": s["id"], "kind": s["kind"], "summary": s["summary"],
                    "node_count": cnt, "incomplete": s["incomplete"]})
    return out


def search(q: str, limit: int = 50) -> list[dict]:
    esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like = f"%{esc}%"
    rows = db.query("""SELECT * FROM nodes WHERE id LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\'
                       OR summary LIKE ? ESCAPE '\\' OR kind LIKE ? ESCAPE '\\' OR details LIKE ? ESCAPE '\\'
                       OR source_file LIKE ? ESCAPE '\\' ORDER BY level, name LIMIT ?""",
                    (like, like, like, like, like, like, limit))
    return [_row(r) for r in rows]  # type: ignore[misc]


def nodes_for_files(files: list[str]) -> list[dict]:
    if not files:
        return []
    marks = ",".join("?" * len(files))
    return [_row(r) for r in db.query(f"SELECT * FROM nodes WHERE source_file IN ({marks})", files)]  # type: ignore[misc]


def set_incomplete(service: str, value: bool) -> None:
    db.execute("UPDATE nodes SET incomplete=? WHERE type='service' AND name=?", (int(value), service))


def flag(node_ids: list[str], note: str) -> None:
    with db.tx() as c:
        for nid in node_ids:
            c.execute("UPDATE nodes SET flagged=1, flag_note=? WHERE id=?", (note, nid))


def stats() -> dict[str, Any]:
    return {"nodes": db.one("SELECT COUNT(*) n FROM nodes")["n"], "edges": db.one("SELECT COUNT(*) n FROM edges")["n"]}  # type: ignore[index]
