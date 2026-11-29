"""Monitoring agent tools: the memory agent's read tools (with log reading allowed), PromQL, graph fixes,
cheatsheet, alerts, and submit_report. No server writes."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .. import db, prom
from ..agent import tools as base
from ..graph import store
from ..secretfilter import mask

VERDICTS = ["root_cause", "likely_cause", "insufficient_evidence", "infrastructure"]
EVIDENCE_KINDS = ["log", "metric", "code", "command", "config", "graph"]
S, I, B, OBJ = base.S, base.I, base.B, base.OBJ


@dataclass
class InvContext(base.RunContext):
    investigation_id: int = 0
    allow_logs: bool = True                                   # read log contents (secrets still blocked)
    memory_used: dict[str, str] = field(default_factory=dict)  # "kind:id" -> label
    seen_alert_ids: set[int] = field(default_factory=set)
    report: dict | None = None

    def used(self, kind: str, id: str, label: str) -> None:
        self.memory_used.setdefault(f"{kind}:{id}", label)


SHARED = ["list_dir", "read_file", "grep", "glob", "git_log", "git_diff", "git_show", "run_script", "ssh_read",
          "prometheus_query", "web_search", "web_fetch", "graph_upsert_node", "graph_upsert_edge", "graph_delete",
          "update_plan"]


def definitions(has_search: bool = True) -> list[dict]:
    shared = {d["function"]["name"]: d for d in base.definitions("read_only", has_search)}
    defs = [shared[n] for n in SHARED if n in shared]
    ssh = next(d for d in defs if d["function"]["name"] == "ssh_read")
    ssh["function"]["description"] = ("Run a read-only command on a server: logs (time-boxed), configs, processes, "
                                      "ports, services, containers. Allowlisted, checked by Jev, secrets masked.")
    defs += [
        base._fn("graph_query", "Read the memory: system_map, service_map (one service), node (with its edges), "
                 "search (text), list (by service/type/kind).",
                 {"action": {"type": "string", "enum": ["system_map", "service_map", "node", "search", "list"]},
                  "service": S, "id": S, "q": S, "type": S, "kind": S}, ["action"]),
        base._fn("promql", "Run a PromQL query on Prometheus. Instant without start; a range with start like '-1h' "
                 "or an RFC3339 time, optional end and step (e.g. '30s').",
                 {"query": S, "start": S, "end": S, "step": S}, ["query"]),
        base._fn("cheatsheet_search", "Search notes from earlier investigations (empty q lists all titles).",
                 {"q": S}, []),
        base._fn("cheatsheet_write", "Save a short reusable note for future investigations, or update one (id).",
                 {"title": S, "body": {**S, "description": "markdown, a few lines"},
                  "services": {"type": "array", "items": S}, "id": I}, ["title", "body"]),
        base._fn("list_alerts", "Alerts of this investigation, and firing alerts not yet part of any investigation.",
                 {}, []),
        base._fn("attach_alert", "Make alerts part of this investigation (same problem).",
                 {"alert_ids": {"type": "array", "items": I}}, ["alert_ids"]),
        base._fn("submit_report", "Finish the investigation with a report. Call exactly once.", {
            "verdict": {"type": "string", "enum": VERDICTS},
            "confidence": {"type": "number", "description": "0 to 1"},
            "title": {**S, "description": "short title of the problem"},
            "summary": {**S, "description": "what is wrong, the cause, the impact (markdown)"},
            "evidence": {"type": "array", "items": {"type": "object", "properties": {
                "kind": {"type": "string", "enum": EVIDENCE_KINDS}, "source": S, "detail": S, "supports": S},
                "required": ["kind", "source", "detail"]}},
            "recommendation": {**S, "description": "plain text: what to change and where; no patch"},
            "services": {"type": "array", "items": S}},
            ["verdict", "confidence", "title", "summary", "evidence", "recommendation", "services"]),
    ]
    return defs


# ---------- handlers ----------

_ID_LINE = re.compile(r"^(\S+) \(")


async def t_graph_query(ctx: InvContext, action: str, **kw: Any) -> str:
    out = await base.t_graph_query(ctx, action, **kw)
    if action == "system_map":
        ctx.used("map", "system", "System map (Level 1)")
    elif action == "service_map" and kw.get("service"):
        node = store.service_node(kw["service"])
        if node:
            ctx.used("service", node["id"], f"Service map: {node['name']}")
            s = db.one("SELECT scope FROM summaries WHERE scope=?", (node["name"],))
            if s:
                ctx.used("summary", node["name"], f"Summary: {node['name']}")
    elif action == "node" and kw.get("id"):
        n = store.get_node(kw["id"])
        if n:
            ctx.used("node", n["id"], f"{n['name']} ({n['type']}/{n['kind']})")
    elif action in ("search", "list"):
        for line in out.splitlines()[:30]:
            m = _ID_LINE.match(line)
            if m and store.get_node(m.group(1)):
                n = store.get_node(m.group(1))
                ctx.used("node", n["id"], f"{n['name']} ({n['type']}/{n['kind']})")
    return out


async def t_promql(ctx: InvContext, query: str, start: str | None = None, end: str | None = None,
                   step: str | None = None) -> str:
    try:
        return base._cut(await prom.query(query, start, end, step))
    except Exception as e:
        return f"ERROR: {e}"


def _note_row(r: dict) -> dict:
    r = dict(r)
    r["services"] = json.loads(r["services"] or "[]")
    r["flagged"] = bool(r["flagged"])
    return r


async def t_cheatsheet_search(ctx: InvContext, q: str = "") -> str:
    if q:
        esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = db.query("SELECT * FROM cheatsheet WHERE title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\' "
                        "OR services LIKE ? ESCAPE '\\' ORDER BY updated_at DESC LIMIT 20", (f"%{esc}%",) * 3)
    else:
        rows = db.query("SELECT * FROM cheatsheet ORDER BY updated_at DESC LIMIT 50")
    if not rows:
        return "No notes."
    out = []
    for r in map(_note_row, rows):
        ctx.used("cheatsheet", str(r["id"]), f"Cheatsheet: {r['title']}")
        flag = " [FLAGGED AS WRONG: " + (r["flag_note"] or "") + "]" if r["flagged"] else ""
        out.append(f"#{r['id']} {r['title']}{flag} (services: {', '.join(r['services']) or '-'})\n{r['body']}")
    return base._cut("\n\n".join(out))


async def t_cheatsheet_write(ctx: InvContext, title: str, body: str, services: list[str] | None = None,
                             id: int | None = None) -> str:
    title, body = mask(title.strip())[:200], mask(body.strip())[:3000]
    now = db.now()
    if id:
        if not db.one("SELECT id FROM cheatsheet WHERE id=?", (id,)):
            return f"ERROR: no note #{id}"
        db.execute("UPDATE cheatsheet SET title=?, body=?, services=?, flagged=0, flag_note=NULL, updated_at=?, "
                   "investigation_id=? WHERE id=?", (title, body, json.dumps(services or []), now, ctx.investigation_id, id))
        return f"updated note #{id}"
    nid = db.execute("INSERT INTO cheatsheet(title, body, services, investigation_id, created_at, updated_at) "
                     "VALUES(?,?,?,?,?,?)", (title, body, json.dumps(services or []), ctx.investigation_id, now, now))
    return f"saved note #{nid}"


def alert_text(a: dict) -> str:
    labels = json.loads(a["labels"]) if isinstance(a["labels"], str) else a["labels"]
    ann = json.loads(a["annotations"]) if isinstance(a["annotations"], str) else a["annotations"]
    extra = "; ".join(f"{k}: {v}" for k, v in ann.items() if v)
    lab = ", ".join(f"{k}={v}" for k, v in labels.items() if k != "alertname")
    return f"#{a['id']} {a['name']} [{a['status']}] since {a['starts_at'] or '?'} ({lab}){' - ' + extra if extra else ''}"


async def t_list_alerts(ctx: InvContext) -> str:
    mine = db.query("SELECT * FROM alerts WHERE investigation_id=? ORDER BY id", (ctx.investigation_id,))
    free = db.query("SELECT * FROM alerts WHERE investigation_id IS NULL AND status='firing' ORDER BY id")
    for a in free:
        ctx.seen_alert_ids.add(a["id"])
    out = ["This investigation:"] + ([alert_text(a) for a in mine] or ["(none)"])
    out += ["", "Firing, not in any investigation:"] + ([alert_text(a) for a in free] or ["(none)"])
    return mask("\n".join(out))


async def t_attach_alert(ctx: InvContext, alert_ids: list[int]) -> str:
    done = []
    for aid in alert_ids:
        n = db.execute("UPDATE alerts SET investigation_id=? WHERE id=? AND investigation_id IS NULL",
                       (ctx.investigation_id, int(aid)))
        if db.one("SELECT id FROM alerts WHERE id=? AND investigation_id=?", (int(aid), ctx.investigation_id)):
            done.append(int(aid))
    return f"attached: {done or 'none'}"


async def t_submit_report(ctx: InvContext, verdict: str, confidence: float, title: str, summary: str,
                          evidence: list[dict], recommendation: str, services: list[str]) -> str:
    if verdict not in VERDICTS:
        return f"ERROR: verdict must be one of {VERDICTS}"
    try:
        confidence = max(0.0, min(1.0, float(confidence)))
    except (TypeError, ValueError):
        return "ERROR: confidence must be a number from 0 to 1"
    ev = []
    for e in evidence or []:
        if not isinstance(e, dict):
            continue
        ev.append({"kind": e.get("kind") if e.get("kind") in EVIDENCE_KINDS else "command",
                   "source": mask(str(e.get("source", "")))[:500], "detail": mask(str(e.get("detail", "")))[:3000],
                   "supports": mask(str(e.get("supports", "")))[:500]})
    ctx.report = {"verdict": verdict, "confidence": round(confidence, 3), "title": mask(title)[:200],
                  "summary": mask(summary)[:6000], "evidence": ev, "recommendation": mask(recommendation)[:6000],
                  "services": [str(s) for s in (services or [])][:20]}
    return "report saved; the investigation is finished."


HANDLERS = {n: base.HANDLERS[n] for n in SHARED if n in base.HANDLERS}
HANDLERS.update({"graph_query": t_graph_query, "promql": t_promql, "cheatsheet_search": t_cheatsheet_search,
                 "cheatsheet_write": t_cheatsheet_write, "list_alerts": t_list_alerts, "attach_alert": t_attach_alert,
                 "submit_report": t_submit_report})


async def call(ctx: InvContext, name: str, args_json: str) -> tuple[str, bool]:
    h = HANDLERS.get(name)
    if h is None:
        return f"ERROR: unknown tool {name} (investigations are read-only on servers)", True
    try:
        args = json.loads(args_json or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be an object")
    except Exception as e:
        return f"ERROR: bad JSON arguments: {e}", True
    try:
        if name in base.THREADED:
            import asyncio
            res = await asyncio.to_thread(base._in_thread, h, ctx, args)
        else:
            res = await h(ctx, **args)
    except TypeError as e:
        return f"ERROR: wrong arguments for {name}: {e}", True
    except Exception as e:
        return f"ERROR: {type(e).__name__}: {e}", True
    return res, res.startswith(("ERROR", "REFUSED"))
