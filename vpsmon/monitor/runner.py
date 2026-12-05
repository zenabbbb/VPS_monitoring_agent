"""Investigations: the queue, the monitoring agent's loop, and the report."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from .. import config, db, llm, paths, prom, secrets_store
from ..agent.runner import CACHED_WEIGHT, _trim_old_results
from ..graph import render
from . import playbooks, prompts
from . import tools as mtools
from .logtime import fmt_time

log = logging.getLogger("vpsmon.monitor")
MAX_NUDGES = 2
EVENT_TEXT_MAX = 20_000
LIGHT = ("id, title, trigger, question, status, verdict, confidence, summary, services, token_budget, tokens_used, "
         "tokens_raw, tokens_cached, created_at, started_at, ended_at, error, feedback, group_key")


# ---------- reading ----------

def _row(r: dict | None, full: bool = False) -> dict | None:
    if r is None:
        return None
    r = dict(r)
    for k in ("services", "feedback", "evidence", "memory_used", "checks"):
        if k in r:
            r[k] = json.loads(r[k]) if r[k] else ([] if k in ("services", "evidence", "memory_used") else None)
    r["alert_count"] = db.one("SELECT COUNT(*) n FROM alerts WHERE investigation_id=?", (r["id"],))["n"]  # type: ignore[index]
    if full:
        r["alerts"] = [{**a, "labels": json.loads(a["labels"]), "annotations": json.loads(a["annotations"])}
                       for a in db.query("SELECT id, name, status, labels, annotations, starts_at, ends_at "
                                         "FROM alerts WHERE investigation_id=? ORDER BY id", (r["id"],))]
        r["memory_used"] = [{"kind": k.split(":", 1)[0], "id": k.split(":", 1)[1], "label": v}
                            for k, v in (r.get("memory_used") or {}).items()] if isinstance(r.get("memory_used"), dict) \
            else (r.get("memory_used") or [])
    return r


def get(inv_id: int, full: bool = True) -> dict | None:
    cols = "*" if full else LIGHT
    return _row(db.one(f"SELECT {cols} FROM investigations WHERE id=?", (inv_id,)), full)


def list_(status: str | None = None, trigger: str | None = None, limit: int = 200) -> list[dict]:
    sql, args = f"SELECT {LIGHT} FROM investigations WHERE 1=1", []
    if status:
        sql += " AND status=?"
        args.append(status)
    if trigger:
        sql += " AND trigger=?"
        args.append(trigger)
    return [_row(r) for r in db.query(sql + " ORDER BY id DESC LIMIT ?", [*args, limit])]  # type: ignore[misc]


def events(inv_id: int, after: int = 0, limit: int = 500) -> list[dict]:
    rows = db.query("SELECT id, ts, type, content FROM inv_events WHERE investigation_id=? AND id>? ORDER BY id LIMIT ?",
                    (inv_id, after, limit))
    for r in rows:
        r["content"] = json.loads(r["content"])
    return rows


def _event(inv_id: int, type: str, content: dict) -> None:
    db.execute("INSERT INTO inv_events(investigation_id, ts, type, content) VALUES(?,?,?,?)",
               (inv_id, db.now(), type, json.dumps(content, default=str)))


# ---------- prompt ----------

def _system_prompt(budget: int) -> str:
    cfg = config.load()
    vps_list = "\n".join(f"  - {v.name}: {v.ip}" + (f". Notes: {v.notes}" if v.notes else "") for v in cfg.vps) or "  (none)"
    sysmd = paths.memory_dir() / "system.md"
    notes = db.query("SELECT id, title, services FROM cheatsheet ORDER BY updated_at DESC LIMIT 40")
    cheats = "\n".join(f"- #{n['id']} {n['title']} ({', '.join(json.loads(n['services'] or '[]')) or '-'})" for n in notes)
    return prompts.SYSTEM.format(
        vps_list=vps_list, prometheus_url=cfg.prometheus_url, budget=f"{budget:,}",
        system_md=sysmd.read_text().strip() if sysmd.exists() else "(not written yet)",
        system_map=render.system_markdown().strip(), l2_index=render.l2_index(),
        cheatsheet_index=cheats or "(empty)", playbooks=playbooks.index_text())


def _task(inv: dict) -> str:
    if inv["trigger"] == "manual":
        return prompts.MANUAL_TASK.format(question=inv["question"] or "")
    alerts = db.query("SELECT * FROM alerts WHERE investigation_id=? ORDER BY id", (inv["id"],))
    return prompts.ALERT_TASK.format(alerts="\n".join(mtools.alert_text(a) for a in alerts) or "(none)")


SNAPSHOT_MAX_SERVERS = 5
WINDOW_BEFORE = timedelta(minutes=15)


def _alert_servers(alerts: list[dict]) -> list:
    """The servers an alert names (instance / host / nodename / vps labels, by name or IP)."""
    cfg = config.load()
    found = []
    for a in alerts:
        labels = a["labels"] if isinstance(a["labels"], dict) else json.loads(a["labels"] or "{}")
        for k in ("instance", "host", "hostname", "nodename", "node", "vps", "server"):
            v = str(labels.get(k) or "")
            host = re.sub(r":\d+$", "", v).strip("[]").lower()
            if not host:
                continue
            for vps in cfg.vps:
                if host in (vps.name.lower(), vps.ip.lower()) or (vps.ip in ("127.0.0.1", "::1") and host == "localhost"):
                    if vps not in found:
                        found.append(vps)
    return found


CONTAINER_SNAPSHOT = ("docker ps -a --format 'table {{.Names}}\\t{{.Status}}\\t{{.Image}}' | head -n 41",
                      "docker stats --no-stream --format 'table {{.Name}}\\t{{.CPUPerc}}\\t{{.MemUsage}}' | head -n 41")


async def _container_snapshot(ctx: mtools.InvContext, vps: str) -> list[str]:
    """Containers on the server now (state with restarts and exit codes, CPU and memory), only if it runs docker (or
    podman) and the login user may list them: plain if it is in the docker group, else through sudo. Nothing on
    other servers."""
    for prefix in ("", "sudo -n ", "podman:", "sudo -n podman:"):
        cli = "podman" if prefix.endswith("podman:") else "docker"
        prefix = prefix.replace("podman:", "")
        r, _ = await mtools.base.checked_run(ctx, vps, f"{prefix}{cli} ps -aq")
        if r is not None and r.exit_status == 0 and (r.stdout or "").strip():
            break                                       # this form works and there are containers
    else:
        return []
    out = []
    for cmd in CONTAINER_SNAPSHOT:
        cmd = prefix + cmd.replace("docker ", cli + " ", 1)
        res, err = await mtools.call(ctx, "ssh_read", json.dumps({"vps": vps, "command": cmd}))
        if not err:
            out.append(f"$ {vps}: {cmd}\n{res}")
    return out


async def _start_context(inv: dict, ctx: mtools.InvContext) -> str:
    """What the agent sees first, before the task: the time, each server's clock and time zone, the alert window, a
    snapshot of the server(s) (each with a ref, like any result), and the playbooks that match the alerts."""
    cfg = config.load()
    now = datetime.now(timezone.utc)
    out = [f"Now: {fmt_time(now)}."]
    alerts = inv.get("alerts") or []
    starts: list = []
    servers = _alert_servers(alerts) if alerts else []
    if not servers:
        servers = cfg.vps[:SNAPSHOT_MAX_SERVERS]
    if alerts:
        starts = [datetime.fromisoformat(a["starts_at"].replace("Z", "+00:00")) for a in alerts if a.get("starts_at")]
        ends = [datetime.fromisoformat(a["ends_at"].replace("Z", "+00:00")) for a in alerts if a.get("ends_at")]
        if starts:
            w_end = max(ends) if ends and len(ends) == len(alerts) else now
            out.append(f"Alert window: {fmt_time(min(starts) - WINDOW_BEFORE)} to {fmt_time(w_end)} (15 minutes before "
                       f"the first alert started, until {'it resolved' if w_end != now else 'now'}).")
    for v in servers:
        r, why = await mtools.base.checked_run(ctx, v.name, "date '+%s %Z %z'")
        if r is not None and r.stdout.split():
            parts = r.stdout.split()
            try:
                skew = int(parts[0]) - int(now.timestamp())
            except ValueError:
                skew = 0
            clock = f"{v.name}: time zone {' '.join(parts[1:3])}" + (
                f"; its clock is {abs(skew)} s {'ahead' if skew > 0 else 'behind'} (shift your windows)"
                if abs(skew) > 60 else "; clock in sync")
            out.append(clock)
        else:
            out.append(f"{v.name}: clock not read ({why[:120]})")
    snap = []
    for v in servers:
        for cmd in ("uptime", "free -m", "df -hP -x tmpfs -x devtmpfs -x squashfs -x overlay",
                    "ps -eo pid,user,pcpu,pmem,rss,etime,comm --sort=-pcpu | head -n 8"):
            res, err = await mtools.call(ctx, "ssh_read", json.dumps({"vps": v.name, "command": cmd}))
            snap.append(f"$ {v.name}: {cmd}\n{res}" if not err else f"$ {v.name}: {cmd}\n{res[:200]}")
        snap += await _container_snapshot(ctx, v.name)
    if snap:
        out.append("\nSnapshot now (each result has a ref you can cite):\n" + "\n\n".join(snap))
    if alerts and starts:
        trend = []
        w0 = (min(starts) - WINDOW_BEFORE).strftime("%Y-%m-%dT%H:%M:%SZ")
        for v in servers:
            # a raw string (backticks): in "..." PromQL reads the regex's "\." as a bad escape and refuses the query
            inst = f'instance=~`({re.escape(v.ip)}|{re.escape(v.name)}' + ("|localhost" if v.ip in ("127.0.0.1", "::1")
                                                                         else "") + ')(:[0-9]+)?`'
            # containers (cAdvisor): by name; a cAdvisor that can't talk to docker only has cgroup ids
            # (/system.slice/docker-<id>.scope), so then by id (its first 12 characters = the docker ps id)
            cid = 'id=~`.*(docker|libpod)[-/][0-9a-f]{12,}.*`'
            for label, queries, optional in (
                    ("load (1 min)", [f"node_load1{{{inst}}}"], False),
                    ("CPU busy", [f'1 - avg(rate(node_cpu_seconds_total{{mode="idle",{inst}}}[5m]))'], False),
                    ("memory available", [f"node_memory_MemAvailable_bytes{{{inst}}} / "
                                          f"node_memory_MemTotal_bytes{{{inst}}}"], False),
                    ("top containers by memory (bytes)",
                     [f'topk(5, container_memory_working_set_bytes{{name!="",{inst}}})',
                      f'topk(5, container_memory_working_set_bytes{{{cid},{inst}}})'], True),
                    ("top containers by CPU (cores)",
                     [f'topk(5, sum by (name) (rate(container_cpu_usage_seconds_total{{name!="",{inst}}}[5m])))',
                      f'topk(5, sum by (id) (rate(container_cpu_usage_seconds_total{{{cid},{inst}}}[5m])))'], True)):
                res = q = ""
                try:
                    for q in queries:
                        res = await prom.query(q, w0, None, None, max_series=5 if optional else 3, max_points=8)
                        if not res.startswith("0 series"):
                            break
                except Exception as e:
                    if optional:
                        continue
                    trend.append(f"{v.name} {label}: not available ({str(e)[:80]})")
                    break                                  # Prometheus is down or unreachable: no more queries
                if optional and res.startswith("0 series"):
                    continue                               # this server has no containers in Prometheus
                res = mtools._add_ref(ctx, "promql", {"query": q, "start": w0}, res)
                trend.append(f"{v.name} {label} over the alert window:\n{res}")
        if trend:
            out.append("\nTrend over the alert window (Prometheus):\n" + "\n\n".join(trend))
    return "\n".join(out)


def _llm_kwargs() -> dict:
    cfg = config.load()
    m = cfg.monitor
    kw: dict = {}
    if m.model:
        kw["model"] = m.model
        kw["base_url"] = m.base_url or ""
        key = secrets_store.get("monitor_llm_api_key")
        if key:
            kw["api_key"] = key
    if m.providers is not None:
        kw["providers"] = m.providers
    return kw


# ---------- manager ----------

class Manager:
    def __init__(self) -> None:
        self.tasks: dict[int, asyncio.Task] = {}

    def recover(self) -> None:
        db.execute("UPDATE investigations SET status='failed', error='vpsmon restarted during the investigation; "
                   "retry it', ended_at=? WHERE status='running'", (db.now(),))

    def create(self, *, trigger: str, question: str | None = None, title: str | None = None,
               max_tokens: int | None = None, group_key: str | None = None, alert_ids: list[int] | None = None) -> dict:
        cfg = config.load()
        budget = int(max_tokens or cfg.limits.investigation_max_tokens)
        if budget <= 0:
            raise ValueError("max_tokens must be positive")
        title = title or (question or "Alert")[:120]
        iid = db.execute("INSERT INTO investigations(title, trigger, question, status, token_budget, group_key, "
                         "created_at) VALUES(?,?,?,?,?,?,?)",
                         (title, trigger, question, "queued", budget, group_key, db.now()))
        for aid in alert_ids or []:
            db.execute("UPDATE alerts SET investigation_id=? WHERE id=?", (iid, aid))
        _event(iid, "info", {"message": "queued"})
        self.schedule()
        return get(iid, full=False)  # type: ignore[return-value]

    def has_room(self) -> bool:
        """Fewer queued or running investigations than may run at once."""
        n = db.one("SELECT COUNT(*) n FROM investigations WHERE status IN ('queued','running')")["n"]  # type: ignore[index]
        return n < config.load().monitor.max_parallel

    def running(self) -> int:
        return sum(1 for t in self.tasks.values() if not t.done())

    def schedule(self) -> None:
        """Start queued investigations, newest first, up to the max that may run at once."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        limit = config.load().monitor.max_parallel
        for r in db.query("SELECT id FROM investigations WHERE status='queued' ORDER BY id DESC"):
            if self.running() >= limit:
                break
            db.execute("UPDATE investigations SET status='running', started_at=? WHERE id=? AND status='queued'",
                       (db.now(), r["id"]))
            self.tasks[r["id"]] = loop.create_task(self._loop(r["id"]), name=f"investigation-{r['id']}")

    async def stop(self, inv_id: int) -> dict:
        t = self.tasks.get(inv_id)
        if t and not t.done():
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        db.execute("UPDATE investigations SET status='stopped', ended_at=? WHERE id=? AND status IN ('queued','running')",
                   (db.now(), inv_id))
        self.schedule()
        return get(inv_id, full=False)  # type: ignore[return-value]

    def retry(self, inv_id: int) -> dict:
        old = get(inv_id)
        if old is None:
            raise KeyError("no such investigation")
        new = self.create(trigger=old["trigger"], question=old["question"], title=old["title"],
                          max_tokens=old["token_budget"], group_key=old["group_key"])
        for a in old["alerts"]:
            db.execute("INSERT OR IGNORE INTO alerts(investigation_id, fingerprint, group_key, name, labels, annotations, "
                       "status, starts_at, ends_at, received_at) SELECT ?, fingerprint || ':retry' || ?, group_key, name, "
                       "labels, annotations, status, starts_at, ends_at, ? FROM alerts WHERE id=?",
                       (new["id"], new["id"], db.now(), a["id"]))
        return new

    # ---------- the loop ----------

    def _add_tokens(self, inv_id: int, reply) -> int:
        cached = reply.cached_tokens
        weighted = round((reply.prompt_tokens - cached) + cached * CACHED_WEIGHT + reply.completion_tokens)
        db.execute("UPDATE investigations SET tokens_used=tokens_used+?, tokens_raw=tokens_raw+?, "
                   "tokens_cached=tokens_cached+? WHERE id=?",
                   (weighted, reply.prompt_tokens + reply.completion_tokens, cached, inv_id))
        return db.one("SELECT tokens_used FROM investigations WHERE id=?", (inv_id,))["tokens_used"]  # type: ignore[index]

    async def _loop(self, inv_id: int) -> None:
        cfg = config.load()
        inv = get(inv_id)
        assert inv is not None
        ctx = mtools.InvContext(0, None, investigation_id=inv_id)
        ctx.seen_alert_ids = {a["id"] for a in inv["alerts"]}
        defs = mtools.definitions(has_search=bool(secrets_store.get("brave_api_key")))
        kw = _llm_kwargs()
        try:
            start = await _start_context(inv, ctx)
        except Exception as e:                      # the investigation goes on without the snapshot
            log.warning("start context of investigation %s: %s", inv_id, e)
            start = f"Now: {fmt_time(datetime.now(timezone.utc))}. (The server snapshot failed: {e})"
        self._notes(inv_id, ctx)
        messages = [{"role": "system", "content": _system_prompt(inv["token_budget"])},
                    {"role": "user", "content": start + "\n\n" + _task(inv)}]
        nudges, last_cost, last_prompt, final = 0, 0, 0, False
        window = cfg.monitor.context_window or llm.context_window(kw.get("model"))
        try:
            while True:
                row = db.one("SELECT tokens_used, token_budget FROM investigations WHERE id=?", (inv_id,))
                if not final and row["tokens_used"] + last_cost > row["token_budget"]:  # type: ignore[index]
                    final = True                    # one last call that may only submit the report
                    messages.append({"role": "user", "content": prompts.FINAL_REQUEST})
                    _event(inv_id, "info", {"message": "token budget reached: asking for the report now"})
                _trim_old_results(messages, cfg.agent.keep_recent_turns, cfg.agent.trim_after_tokens)
                if last_prompt > min(cfg.agent.compaction_threshold * window, cfg.agent.compaction_max_tokens):
                    messages = await self._compact(inv_id, messages, kw)
                    last_prompt = 0
                use_defs = [d for d in defs if d["function"]["name"] == "submit_report"] if final else defs
                ctx.final = final
                try:
                    reply = await llm.complete(messages, use_defs, **kw)
                except Exception as e:
                    self._fail(inv_id, f"The model call failed: {type(e).__name__}: {e}")
                    return
                last_prompt = reply.prompt_tokens
                before = row["tokens_used"]  # type: ignore[index]
                used = self._add_tokens(inv_id, reply)
                last_cost = used - before
                msg = reply.message
                messages.append(msg)
                if msg.get("content"):
                    _event(inv_id, "assistant", {"text": msg["content"]})
                calls = msg.get("tool_calls") or []
                if not calls:
                    if final or nudges >= MAX_NUDGES:
                        self._auto_report(inv_id, ctx, msg.get("content") or "")
                        return
                    nudges += 1
                    messages.append({"role": "user", "content": prompts.NUDGE})
                    continue
                for c in calls:
                    try:
                        args = json.loads(c["function"]["arguments"] or "{}")
                    except Exception:
                        args = c["function"]["arguments"]
                    _event(inv_id, "tool_call", {"name": c["function"]["name"], "args": args})
                results = await asyncio.gather(*(mtools.call(ctx, c["function"]["name"], c["function"]["arguments"])
                                                 for c in calls))
                for c, (res, is_err) in zip(calls, results):
                    _event(inv_id, "tool_result", {"name": c["function"]["name"], "result": res[:EVENT_TEXT_MAX],
                                                   "is_error": is_err})
                    messages.append({"role": "tool", "tool_call_id": c["id"], "content": res})
                self._notes(inv_id, ctx)
                if ctx.report:
                    self._finish(inv_id, ctx)
                    return
                if final:
                    self._auto_report(inv_id, ctx, "")
                    return
                budget = row["token_budget"]  # type: ignore[index]
                messages[-1]["content"] += (f"\n\n[budget: {used:,} of {budget:,} tokens used]")
                reminder = self._reminder(inv_id, ctx, used, budget)
                if reminder:
                    messages[-1]["content"] += "\n" + reminder
                new = db.query("SELECT * FROM alerts WHERE investigation_id IS NULL AND status='firing' ORDER BY id")
                fresh = [a for a in new if a["id"] not in ctx.seen_alert_ids]
                if fresh:
                    ctx.seen_alert_ids.update(a["id"] for a in fresh)
                    messages[-1]["content"] += "\n" + prompts.NEW_ALERTS.format(
                        alerts="\n".join(mtools.alert_text(a) for a in fresh))
                self._save_memory_used(inv_id, ctx)
        except asyncio.CancelledError:
            self._save_memory_used(inv_id, ctx)
            raise
        except Exception as e:
            log.exception("investigation %s failed", inv_id)
            self._fail(inv_id, f"{type(e).__name__}: {e}")
        finally:
            try:
                asyncio.get_running_loop().call_soon(self._after)
            except RuntimeError:
                pass            # the event loop is closing (shutdown)

    def _reminder(self, inv_id: int, ctx: mtools.InvContext, used: int, budget: int) -> str | None:
        """Once at 50% (just the fact) and once at 80% (narrow down, submit; the open plan items)."""
        if used >= 0.8 * budget and not ctx.__dict__.get("warned80"):
            ctx.__dict__["warned80"] = ctx.__dict__["noted50"] = True
            open_items = [f"{i['step']} ({i['status']})" for i in ctx.plan if i.get("status") in ("pending", "in_progress")]
            text = prompts.WARN_80.format(used=used, budget=budget, open_items="; ".join(open_items) or
                                          ("none" if ctx.plan else "you have no plan"))
            _event(inv_id, "info", {"message": f"reminder at 80% of the budget ({used:,} of {budget:,} tokens)"})
            return text
        if used >= 0.5 * budget and not ctx.__dict__.get("noted50"):
            ctx.__dict__["noted50"] = True
            _event(inv_id, "info", {"message": f"note at 50% of the budget ({used:,} of {budget:,} tokens)"})
            return prompts.NOTE_50.format(used=used, budget=budget)
        return None

    def _notes(self, inv_id: int, ctx: mtools.InvContext) -> None:
        for n in ctx.notes:
            _event(inv_id, "info", {"message": n})
        ctx.notes.clear()

    async def _compact(self, inv_id: int, messages: list[dict], kw: dict) -> list[dict]:
        from ..agent import prompts as aprompts
        reply = await llm.complete(messages + [{"role": "user", "content": aprompts.COMPACT_REQUEST}], None,
                                   max_tokens=4000, **kw)
        self._add_tokens(inv_id, reply)
        summary = reply.message.get("content") or ""
        _event(inv_id, "compaction", {"summary": summary})
        return [messages[0], messages[1], {"role": "user", "content":
                "Your earlier history was cleared to free space. Summary of your investigation so far:\n\n" + summary
                + "\n\nContinue, and finish with submit_report."}]

    def _save_memory_used(self, inv_id: int, ctx: mtools.InvContext) -> None:
        db.execute("UPDATE investigations SET memory_used=? WHERE id=?", (json.dumps(ctx.memory_used), inv_id))

    def _finish(self, inv_id: int, ctx: mtools.InvContext) -> None:
        r = ctx.report or {}
        db.execute("""UPDATE investigations SET status='done', verdict=?, confidence=?, title=?, summary=?, evidence=?,
                      recommendation=?, services=?, memory_used=?, checks=?, ended_at=? WHERE id=?""",
                   (r.get("verdict"), r.get("confidence"), r.get("title") or "Investigation", r.get("summary"),
                    json.dumps(r.get("evidence", [])), r.get("recommendation"), json.dumps(r.get("services", [])),
                    json.dumps(ctx.memory_used), json.dumps(r.get("checks") or {
                        "playbooks": sorted(ctx.playbooks_sent), "no_playbook_reason": "",
                        "plan": mtools._plan_checks(ctx)}), db.now(), inv_id))
        _event(inv_id, "info", {"message": f"report submitted: {r.get('verdict')}"})

    def _auto_report(self, inv_id: int, ctx: mtools.InvContext, last_text: str) -> None:
        """The model stopped without a report (or the budget ran out): record 'not enough evidence' honestly."""
        ctx.report = {"verdict": "insufficient_evidence", "confidence": 0.0,
                      "title": (get(inv_id, full=False) or {}).get("title", "Investigation"),
                      "summary": "The investigation ended without a report from the agent (budget used up or it "
                                 "stopped). Its last message:\n\n" + (last_text or "(none)"),
                      "evidence": [], "recommendation": "", "services": []}
        self._finish(inv_id, ctx)

    def _fail(self, inv_id: int, error: str) -> None:
        db.execute("UPDATE investigations SET status='failed', error=?, ended_at=? WHERE id=?",
                   (error[:2000], db.now(), inv_id))
        _event(inv_id, "error", {"message": error[:4000]})

    def _after(self) -> None:
        """An investigation ended: alerts nobody attached get their own investigation; start the next ones."""
        for t in [k for k, t in self.tasks.items() if t.done()]:
            self.tasks.pop(t, None)
        free = db.query("SELECT id, group_key, name FROM alerts WHERE investigation_id IS NULL AND status='firing'")
        if free and self.has_room():
            groups: dict[str, list[dict]] = {}
            for a in free:
                groups.setdefault(a["group_key"] or f"alert-{a['id']}", []).append(a)
            for gk, items in groups.items():
                if not self.has_room():
                    break
                names = sorted({a["name"] for a in items})
                self.create(trigger="alertmanager", title=", ".join(names)[:120], group_key=gk,
                            alert_ids=[a["id"] for a in items])
        self.schedule()


manager = Manager()
