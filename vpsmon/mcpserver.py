"""MCP server for the developer's own agent (Claude Code, Cursor, ...): HTTP at /mcp, Bearer token made in
the dashboard. Memory, log suggestions, changes, and investigation reports."""
from __future__ import annotations

import contextvars
import json

from mcp.server.mcpserver import MCPServer

from . import auth, db, status, suggestions
from .agent.runner import get_run, runner
from .graph import render, store
from .writeflow import apply as applymod

current_token: contextvars.ContextVar[dict | None] = contextvars.ContextVar("mcp_token", default=None)

mcp = MCPServer(
    name="vpsmon",
    instructions=("VPS Monitor memory of this application: system map, service maps, summaries, log suggestions "
                  "the log of changes made on servers, and investigation reports. Start with get_system_summary; "
                  "use start_investigation to have the monitoring agent look into a problem."),
)


def _j(o) -> str:
    return json.dumps(o, indent=1, default=str)


@mcp.tool()
def get_system_summary() -> str:
    """system.md (short system overview) plus the Level 1 system map (hosts, processes, services, jobs)."""
    s = db.one("SELECT content FROM summaries WHERE scope='system'")
    return f"# system.md\n\n{s['content'] if s else '(not written yet)'}\n\n{render.system_markdown()}"


@mcp.tool()
def list_services() -> str:
    """Services that have a Level 2 map, with node counts."""
    return render.l2_index()


@mcp.tool()
def get_service_details(service: str) -> str:
    """Summary and Level 2 map of one service: entry points, components, resources, dependencies, links."""
    if store.service_node(service) is None:
        return f"No service named {service}. {render.l2_index()}"
    s = db.one("SELECT content FROM summaries WHERE scope=?", (service,))
    return f"# Summary\n\n{s['content'] if s else '(no summary yet)'}\n\n{render.service_markdown(service)}"


@mcp.tool()
def search_graph(text: str) -> str:
    """Find graph nodes by text (id, name, summary, details, file)."""
    hits = store.search(text)
    return "\n".join(f"- {n['id']} ({n['type']}/{n['kind']}, service {n['service']}): {n['summary']}"
                     f"{' [' + n['source_file'] + ']' if n['source_file'] else ''}" for n in hits) or "Nothing found."


@mcp.tool()
def list_log_suggestions(status: str | None = None, kind: str | None = None) -> str:
    """Short list of log suggestions. status: proposed|blocked|applied|failed|undone. kind: config|code."""
    rows = suggestions.list_(status, kind)
    return "\n".join(f"#{r['id']} [{r['kind']}, {r['status']}] {r['title']} (service {r['service']}"
                     f"{', server ' + r['vps'] if r['vps'] else ''})" for r in rows) or "No suggestions."


@mcp.tool()
def get_log_suggestion(id: int) -> str:
    """Full detail of one log suggestion: reason, commands or patch, diff, Jev scores, linked changes."""
    s = suggestions.get(id)
    return _j(s) if s else "No such suggestion."


@mcp.tool()
def list_changes() -> str:
    """Changes vpsmon made on servers (read-write mode): what, where, status."""
    rows = db.query("SELECT id, suggestion_id, vps, service, status, summary, created_at, undone_at FROM changes ORDER BY id DESC")
    return "\n".join(f"#{r['id']} [{r['status']}] {r['vps']}/{r['service']}: {r['summary']} ({r['created_at']})"
                     for r in rows) or "No changes."


@mcp.tool()
async def undo_change(id: int) -> str:
    """Undo an applied change: restore the backed-up files and reload the service."""
    try:
        c = await applymod.undo(id)
    except Exception as e:
        return f"ERROR: {e}"
    return f"Change {id} is now {c['status']}."


@mcp.tool()
async def restore_change(id: int) -> str:
    """Restore the server for a change that was interrupted (vpsmon stopped mid-change) or whose restore failed."""
    try:
        c = await applymod.restore_interrupted(id)
    except Exception as e:
        return f"ERROR: {e}"
    return f"Change {id} is now {c['status']}."


@mcp.tool()
async def get_vps_status() -> str:
    """Status of each server: SSH reachable, OS, Prometheus up/down targets, last discovery."""
    from . import config
    return _j([status.row(v.name) for v in config.load().vps])


@mcp.tool()
async def approve_continue(run_id: int, extra_tokens: int) -> str:
    """Continue a graph build that paused at its token limit. Only works if this MCP token was allowed to
    approve continuing in the dashboard."""
    tok = current_token.get()
    if not tok or not tok.get("can_approve_continue"):
        return "REFUSED: this MCP token may not approve continuing builds. A dashboard user can allow it."
    try:
        r = await runner.resume(run_id, extra_tokens)
    except Exception as e:
        return f"ERROR: {e}"
    return _j(r)


@mcp.tool()
def list_paused_builds() -> str:
    """Graph builds waiting for approval to continue."""
    rows = [get_run(r["id"]) for r in db.query("SELECT id FROM runs WHERE status='paused'")]
    return _j(rows) if rows else "None."


# ---------- investigations ----------

VERDICT_TEXT = {"root_cause": "Root cause found", "likely_cause": "Likely cause",
                "insufficient_evidence": "Not enough evidence", "infrastructure": "Looks like infrastructure"}


@mcp.tool()
async def start_investigation(question: str, max_tokens: int | None = None) -> str:
    """Ask the monitoring agent to investigate a problem (read-only on servers). Returns the investigation id;
    read the result later with get_report. max_tokens defaults to the investigation limit in settings."""
    from .monitor.runner import manager
    if not question.strip():
        return "ERROR: write what to investigate"
    if max_tokens is not None and max_tokens <= 0:
        return "ERROR: max_tokens must be positive"
    r = manager.create(trigger="manual", question=question.strip()[:4000], max_tokens=max_tokens)
    return f"Investigation #{r['id']} is {r['status']}. Check it with get_report({r['id']})."


@mcp.tool()
def list_reports(status: str | None = None) -> str:
    """Investigations, newest first. status: queued|running|done|failed|stopped."""
    from .monitor.runner import list_
    rows = list_(status, None, 50)
    return "\n".join(f"#{r['id']} [{r['status']}] {r['title']}"
                     + (f" - {VERDICT_TEXT.get(r['verdict'], r['verdict'])} ({round((r['confidence'] or 0) * 100)}%)"
                        if r["verdict"] else "") + f" ({r['created_at']})" for r in rows) or "No investigations."


@mcp.tool()
def get_report(id: int) -> str:
    """Full report of one investigation: verdict, confidence, summary, evidence, recommendation, alerts."""
    from .monitor.runner import get
    r = get(id)
    if r is None:
        return "No such investigation."
    if r["status"] in ("queued", "running"):
        return f"Investigation #{id} is still {r['status']} ({r['tokens_used']:,} of {r['token_budget']:,} tokens)."
    if r["status"] != "done":
        return f"Investigation #{id} is {r['status']}: {r['error'] or 'no report'}"
    ev = "\n".join(f"- [{e['kind']}] {e['source']}: {e['detail']}" + (f" -> {e['supports']}" if e.get("supports") else "")
                   for e in r["evidence"]) or "(none)"
    al = "\n".join(f"- {a['name']} [{a['status']}] {a['labels']}" for a in r["alerts"]) or "(none)"
    return (f"# {r['title']}\n{VERDICT_TEXT.get(r['verdict'], r['verdict'])}, confidence "
            f"{round((r['confidence'] or 0) * 100)}%. Services: {', '.join(r['services']) or '-'}\n\n"
            f"## Summary\n{r['summary']}\n\n## Evidence\n{ev}\n\n## Recommendation\n{r['recommendation'] or '-'}"
            f"\n\n## Alerts\n{al}")


@mcp.tool()
def give_feedback(id: int, wrong: bool, comment: str = "") -> str:
    """Tell vpsmon a report was wrong (or right). Wrong reports are kept so people can see the agent missed."""
    from .monitor.intake import feedback
    try:
        feedback(id, wrong, comment, [])
    except KeyError:
        return "No such investigation."
    return "Feedback saved."


def build_app():
    return mcp.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True, host="0.0.0.0")


class BearerAuth:
    """ASGI wrapper: requires 'Authorization: Bearer <token>' made in the dashboard."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        h = headers.get(b"authorization", b"").decode()
        tok = auth.verify_mcp_token(h[7:].strip()) if h.lower().startswith("bearer ") else None
        if tok is None:
            body = b'{"error":"missing or invalid MCP token"}'
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
            await send({"type": "http.response.body", "body": body})
            return
        token_ctx = current_token.set(tok)
        try:
            await self.app(scope, receive, send)
        finally:
            current_token.reset(token_ctx)
