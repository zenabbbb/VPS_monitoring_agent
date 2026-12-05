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
from . import forums, logs, playbooks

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
    refs: dict[str, dict] = field(default_factory=dict)        # "E7" -> what that tool call was, and its output
    ref_n: int = 0
    sendbacks: int = 0                                           # reports sent back by the evidence check
    final: bool = False                                          # the last call (budget used up): no send-back
    playbooks_sent: set[str] = field(default_factory=set)       # loaded by the agent with playbook(name)
    searches: int = 0                                            # forum searches (max forums.MAX_SEARCHES)
    notes: list[str] = field(default_factory=list)               # for the event log (playbooks sent, ...)

    def used(self, kind: str, id: str, label: str) -> None:
        self.memory_used.setdefault(f"{kind}:{id}", label)


SHARED = ["list_dir", "read_file", "grep", "glob", "git_log", "git_diff", "git_show", "run_script", "ssh_read",
          "prometheus_query", "web_fetch", "graph_upsert_node", "graph_upsert_edge", "graph_delete"]
PLAN_STATUSES = ["pending", "in_progress", "done", "ruled_out", "skipped"]
# tool results that get a ref (E1, E2, ...) the report's evidence must point to
REF_TOOLS = {"ssh_read", "read_log", "promql", "prometheus_query", "read_file", "grep", "glob", "list_dir", "git_log",
             "git_diff", "git_show", "run_script", "graph_query", "cheatsheet_search", "web_search", "web_fetch"}
HINT_TOOLS = {"web_search", "web_fetch"}             # their refs are hints, never evidence


def definitions(has_search: bool = True) -> list[dict]:
    shared = {d["function"]["name"]: d for d in base.definitions("read_only", has_search)}
    defs = [shared[n] for n in SHARED if n in shared]
    ssh = next(d for d in defs if d["function"]["name"] == "ssh_read")
    ssh["function"]["description"] = ("Run a read-only command on a server: configs, processes, ports, services, "
                                      "containers (for logs, read_log is easier). Allowlisted, checked by Jev, secrets "
                                      "masked. Long output keeps its first lines and its end.")
    defs += [
        base._fn("read_log", "Read a log on a server. Every answer starts with the log's size, last write and the "
                 "times it covers. Narrow it: a time window (since/until, or around +- minutes), a pattern or level, "
                 "or last=N. A big log with none of these is refused. Modes: lines (default), count (matches over "
                 "time), patterns (similar lines grouped and counted: start here on a busy log), size. Without "
                 "source: the known log sources of a service, with sizes. Lines without their own time (stack "
                 "traces) belong to the timed line above. Long output keeps the first and the newest entries.",
                 {"vps": {**S, "description": "server name"},
                  "source": {**S, "description": "a file (/var/log/app/worker.log, also .1 or .gz), journal:<systemd "
                             "unit> or docker:<container> (a compose service name works too); leave out to list "
                             "known sources and the server's containers"},
                  "service": {**S, "description": "with no source: list this service's log sources"},
                  "since": {**S, "description": "'-1h', '-30m', '10:04' (server time today), '2026-11-30 10:04'"},
                  "until": {**S, "description": "same forms; default now"},
                  "around": {**S, "description": "a time; the window is around it +- minutes"},
                  "minutes": {**I, "description": "for around: minutes each side, default 15"},
                  "pattern": {**S, "description": "regex the entry must contain"},
                  "ignore_case": {**B, "description": "default true"},
                  "level": {"type": "string", "enum": ["error", "warning"]},
                  "mode": {"type": "string", "enum": ["lines", "count", "patterns", "size"]},
                  "last": {**I, "description": "the newest N lines (max 5000)"},
                  "context": {**I, "description": "entries before and after each match, 0-5"},
                  "max_lines": {**I, "description": "most entries shown, default 200, max 1000"},
                  "time_format": {**S, "description": "only if vpsmon says the times aren't recognized: the format "
                                  "in strptime style, e.g. '[%d.%m.%y %Hh%M]'"}}, ["vps"]),
        base._fn("playbook", "Load a playbook: how to organize the investigation of one type of problem (the "
                 "list is in your instructions). Load the ones that fit before you plan.", {"name": S}, ["name"]),
        base._fn("update_plan", "Replace your plan: hypotheses and checks. status: pending | in_progress | done | "
                 "ruled_out | skipped. An item marked done or ruled_out must give the ref (e.g. E12) of the result "
                 "that showed it; skipped needs a note saying why.",
                 {"items": {"type": "array", "items": {"type": "object", "properties": {
                     "step": S, "status": {"type": "string", "enum": PLAN_STATUSES}, "note": S,
                     "ref": {**S, "description": "for done / ruled_out: the ref of the check, e.g. E12"}},
                     "required": ["step", "status"]}}}, ["items"]),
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
            "evidence": {"type": "array", "description": "each item points to the ref of the tool result it comes "
                         "from ([ref E7] under each result); vpsmon fills in the real source", "items": {
                "type": "object", "properties": {
                    "ref": {**S, "description": "e.g. E7"},
                    "detail": {**S, "description": "what the output shows (the key values or log lines, short)"},
                    "quote": {**S, "description": "optional: one short line copied exactly from that output"},
                    "supports": {**S, "description": "what this shows about the cause"},
                    "kind": {"type": "string", "enum": EVIDENCE_KINDS}},
                "required": ["ref", "detail"]}},
            "recommendation": {**S, "description": "plain text: what to change and where; no patch"},
            "services": {"type": "array", "items": S},
            "no_playbook_reason": {**S, "description": "only if you loaded no playbook: which ones you considered "
                                   "and why none fits"}},
            ["verdict", "confidence", "title", "summary", "evidence", "recommendation", "services"]),
    ]
    if has_search:
        defs.insert(defs.index(next(d for d in defs if d["function"]["name"] == "web_fetch")), base._fn(
            "web_search", f"Search forums for an error message other people hit, or for how a product or setting "
            f"behaves (at most {forums.MAX_SEARCHES} searches per investigation). Give the exact error text, or a "
            "short question such as 'redis maxmemory policy default'; names, IPs, paths and ids are removed "
            "before it is sent. With package, vpsmon also searches that library's own repository and bug tracker. Results "
            "are hints, never evidence.",
            {"error": {**S, "description": "the error message as it appears in the log, or a short question "
                       "about how a product or setting behaves"},
             "package": {**S, "description": "the library or program the error comes from, e.g. django, celery, "
                         "sequelize, postgres"},
             "ecosystem": {"type": "string", "enum": ["python", "node"]},
             "version": {**S, "description": "its installed version, if known"}}, ["error"]))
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


def _norm_ref(r: Any) -> str:
    m = re.search(r"E\s*(\d+)", str(r or ""), re.I)
    return f"E{m.group(1)}" if m else str(r or "").strip()[:20]


def _squash(t: str) -> str:
    return re.sub(r"\s+", " ", t).strip().lower()


def refs_text(ctx: InvContext) -> str:
    if not ctx.refs:
        return "you have no refs yet: run a check first"
    ev = [k for k, v in ctx.refs.items() if not v["hint"]]
    hints = [k for k, v in ctx.refs.items() if v["hint"]]
    return (f"your refs are {ev[0]}-{ev[-1]}" if ev else "you have no evidence refs") + \
        (f" ({', '.join(hints)} are web hints, not evidence)" if hints else "")


_MARK = {"done": "[x]", "ruled_out": "[ruled out]", "in_progress": "[~]", "skipped": "[-]", "pending": "[ ]"}


def _plan_checks(ctx: InvContext) -> list[dict]:
    """The plan's finished items (done / ruled out), each with its ref checked like evidence."""
    out = []
    for i in ctx.plan:
        if i.get("status") not in ("done", "ruled_out"):
            continue
        ref = _norm_ref(i.get("ref"))
        r = ctx.refs.get(ref)
        ok = bool(r) and not r["hint"]
        out.append({"step": mask(str(i.get("step", "")))[:300], "status": i["status"],
                    "note": mask(str(i.get("note", "")))[:500], "ref": ref if i.get("ref") else "",
                    "checked": ok, "source": r["source"] if ok else ""})
    return out


async def t_update_plan(ctx: InvContext, items: list[dict]) -> str:
    plan = []
    for i in items or []:
        if not isinstance(i, dict):
            continue
        st = i.get("status") if i.get("status") in PLAN_STATUSES else "pending"
        plan.append({"step": str(i.get("step", "")), "status": st, "note": str(i.get("note", "")),
                     "ref": str(i.get("ref", "") or "")})
    ctx.plan = plan
    lines = [f"{_MARK[i['status']]} {i['step']}" + (f" ({i['ref']})" if i["ref"] else "")
             + (f" - {i['note']}" if i["note"] else "") for i in plan]
    missing = [i["step"][:60] for i in _plan_checks(ctx) if not i["checked"]]
    skipped = [i["step"][:60] for i in plan if i["status"] == "skipped" and not i["note"].strip()]
    warn = ""
    if missing:
        warn += ("\nNot checked (no valid ref): " + "; ".join(missing) + ". Give the ref of the result that showed "
                 f"it ({refs_text(ctx)}), or set the item back to pending.")
    if skipped:
        warn += "\nSkipped without a note: " + "; ".join(skipped) + ". Say why."
    return "plan saved:\n" + ("\n".join(lines) or "(empty)") + warn


async def t_submit_report(ctx: InvContext, verdict: str, confidence: float, title: str, summary: str,
                          evidence: list[dict], recommendation: str, services: list[str],
                          no_playbook_reason: str | None = None) -> str:
    """Saves the report after the evidence check: every item must point to a ref of this investigation (vpsmon fills
    in the real source from it). Problems send the report back with what to fix, at most twice and never on the last
    call; after that it is saved with the unchecked items marked. Nothing the agent wrote is dropped."""
    if verdict not in VERDICTS:
        return f"ERROR: verdict must be one of {VERDICTS}"
    try:
        confidence = max(0.0, min(1.0, float(confidence)))
    except (TypeError, ValueError):
        return "ERROR: confidence must be a number from 0 to 1"
    ev, problems = [], []
    for i, e in enumerate(evidence or [], 1):
        if not isinstance(e, dict):
            continue
        ref = _norm_ref(e.get("ref"))
        r = ctx.refs.get(ref)
        item = {"ref": ref, "detail": mask(str(e.get("detail", "")))[:3000],
                "supports": mask(str(e.get("supports", "")))[:500], "checked": False, "note": ""}
        if r and not r["hint"]:
            item.update(checked=True, source=r["source"],
                        kind=e.get("kind") if e.get("kind") in EVIDENCE_KINDS else r["kind"])
        else:
            item.update(source=mask(str(e.get("source") or (r["source"] if r else "")))[:500],
                        kind=e.get("kind") if e.get("kind") in EVIDENCE_KINDS else (r["kind"] if r else "command"))
            if r:
                item["note"] = "web hint, not evidence"
                problems.append(f"evidence {i}: {ref} is a web result: a hint, not evidence. Cite what you saw on "
                                "this system, or move it to the summary as a hint")
            else:
                item["note"] = f"not checked: {ref or 'no ref'} is not a result of this investigation"
                problems.append(f"evidence {i}: ref {ref or '(none)'} doesn't exist")
        q = str(e.get("quote") or "").strip()
        if q:
            item["quote"] = mask(q)[:500]
            if r:
                item["quote_found"] = _squash(q)[:300] in _squash(r["text"])
                if not item["quote_found"]:
                    item["note"] = (item["note"] + "; " if item["note"] else "") + f"quote not found in {ref}"
        ev.append(item)
    checked = sum(1 for x in ev if x["checked"])
    if verdict == "root_cause" and not checked:
        problems.append("a root_cause needs at least one evidence item with a valid ref (or use likely_cause)")
    reason = mask(str(no_playbook_reason or "")).strip()[:1000]
    if not ctx.playbooks_sent and not reason:
        problems.append("you loaded no playbook: load the ones that fit with playbook(name) and follow them, or give "
                        "no_playbook_reason (which ones you considered and why none fits)")
    if problems and not ctx.final and ctx.sendbacks < 2:
        ctx.sendbacks += 1
        ctx.notes.append(f"report sent back by the evidence check ({ctx.sendbacks} of 2): {'; '.join(problems)}")
        return ("ERROR: the report was not saved. " + "; ".join(problems) + f". ({refs_text(ctx)}.) Fix these and "
                "call submit_report again.")
    note = ""
    if verdict == "root_cause" and not checked:
        verdict = "likely_cause"
        note = ("[vpsmon: lowered from root cause to likely cause: none of the evidence points to a result of this "
                "investigation, so it could not be checked.]\n\n")
        ctx.notes.append("verdict lowered to likely_cause: no checked evidence")
    ctx.report = {"verdict": verdict, "confidence": round(confidence, 3), "title": mask(title)[:200],
                  "summary": note + mask(summary)[:6000], "evidence": ev, "recommendation": mask(recommendation)[:6000],
                  "services": [str(s) for s in (services or [])][:20],
                  "checks": {"playbooks": sorted(ctx.playbooks_sent), "no_playbook_reason": reason,
                             "plan": _plan_checks(ctx)}}
    return "report saved; the investigation is finished."


async def t_read_log(ctx: InvContext, vps: str, **kw: Any) -> str:
    return await logs.read_log(ctx, vps, **kw)


async def t_playbook(ctx: InvContext, name: str) -> str:
    books = playbooks.load()
    p = books.get(str(name).strip().lower())
    if not p:
        return f"ERROR: no playbook {name!r}. Playbooks: {', '.join(sorted(books))}"
    ctx.playbooks_sent.add(p.name)
    return playbooks.text(p)


async def t_web_search(ctx: InvContext, error: str, package: str | None = None, ecosystem: str | None = None,
                       version: str | None = None) -> str:
    if ctx.searches >= forums.MAX_SEARCHES:
        return f"ERROR: the {forums.MAX_SEARCHES} forum searches of this investigation are used up"
    ctx.searches += 1
    try:
        return await forums.search(error, package, ecosystem, version)
    except Exception as e:
        return f"ERROR: {e}"


def _source(name: str, a: dict) -> tuple[str, str]:
    """(source text, evidence kind) of a tool call, written by vpsmon from the call itself."""
    g = lambda k: str(a.get(k) or "")
    if name == "ssh_read":
        c = g("command")
        kind = "log" if re.search(r"journalctl|/var/log|\.log\b|(docker|podman)(-compose| compose| container)? logs|dmesg",
                                  c) else \
            "config" if re.search(r"\b(cat|grep|sed|head|tail)\b.*(/etc/|\.conf|\.ya?ml|\.ini|\.cfg|\.toml)", c) \
            else "command"
        return f"ssh {g('vps')}: {c}", kind
    if name == "read_log":
        parts = [f"{k}={a[k]}" for k in ("since", "until", "around", "minutes", "pattern", "level", "mode", "last",
                                          "context") if a.get(k) not in (None, "", 0)]
        return f"log {g('vps')}: {g('source') or '(sources of ' + g('service') + ')'}" + \
            (f" [{', '.join(parts)}]" if parts else ""), "log"
    if name == "promql":
        rng = f" [{g('start')} .. {g('end') or 'now'}]" if a.get("start") else ""
        return f"promql: {g('query')}{rng}", "metric"
    if name == "prometheus_query":
        return f"prometheus: {g('kind')} {g('match')}".strip(), "metric"
    if name == "read_file":
        off = a.get("offset")
        return f"code: {g('path')}" + (f" from line {off}" if off else ""), "code"
    if name == "grep":
        return f"code search: {g('pattern')} in {g('path') or 'the repository'}", "code"
    if name in ("glob", "list_dir"):
        return f"code: {name} {g('pattern') or g('path') or '.'}", "code"
    if name.startswith("git_"):
        return f"git: {name[4:]} {' '.join(g(k) for k in ('rev', 'from_rev', 'to_rev', 'path') if a.get(k))}".strip(), \
            "code"
    if name == "run_script":
        return f"script on the code copy ({g('language')})", "code"
    if name in ("graph_query", "cheatsheet_search"):
        what = " ".join(g(k) for k in ("action", "service", "id", "q") if a.get(k))
        return f"memory: {name.split('_')[0]} {what}".strip(), "graph"
    if name == "web_search":
        return f"web search (hint): {g('error')[:120]}", "command"
    return f"web page (hint): {g('url')}", "command"


def _add_ref(ctx: InvContext, name: str, args: dict, res: str) -> str:
    ctx.ref_n += 1
    rid = f"E{ctx.ref_n}"
    src, kind = _source(name, args)
    hint = name in HINT_TOOLS
    ctx.refs[rid] = {"tool": name, "source": mask(src)[:500], "kind": kind, "hint": hint, "text": res[:200_000]}
    return f"{res}\n[ref {rid}{': a web hint, not evidence' if hint else ''}]"


HANDLERS = {n: base.HANDLERS[n] for n in SHARED if n in base.HANDLERS}
HANDLERS.update({"graph_query": t_graph_query, "promql": t_promql, "cheatsheet_search": t_cheatsheet_search,
                 "cheatsheet_write": t_cheatsheet_write, "list_alerts": t_list_alerts, "attach_alert": t_attach_alert,
                 "submit_report": t_submit_report, "read_log": t_read_log, "playbook": t_playbook,
                 "web_search": t_web_search, "update_plan": t_update_plan})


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
    err = res.startswith(("ERROR", "REFUSED"))
    if not err and name in REF_TOOLS:
        res = _add_ref(ctx, name, args, res)
    return res, err
