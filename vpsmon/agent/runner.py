"""Runs the memory agent: one agent per run, with context compaction, a token budget that pauses the run
and asks the user to continue, and live events for the dashboard."""
from __future__ import annotations

import asyncio
import json
import logging
import subprocess

from .. import config, db, llm, paths, repocopy
from ..graph import store
from . import prompts, tools

log = logging.getLogger("vpsmon.agent")

MAX_NUDGES = 2
EVENT_TEXT_MAX = 20_000


def _event(run_id: int, type: str, content: dict) -> None:
    db.execute("INSERT INTO run_events(run_id, ts, type, content) VALUES(?,?,?,?)",
               (run_id, db.now(), type, json.dumps(content, default=str)))


def get_run(run_id: int) -> dict | None:
    r = db.one("SELECT id, kind, status, tokens_used, token_budget, started_at, ended_at, from_commit, to_commit, "
               "error, pause_reason FROM runs WHERE id=?", (run_id,))
    return r


def list_runs(limit: int = 100) -> list[dict]:
    return db.query("SELECT id, kind, status, tokens_used, token_budget, started_at, ended_at, from_commit, to_commit, "
                    "error, pause_reason FROM runs ORDER BY id DESC LIMIT ?", (limit,))


def events(run_id: int, after: int = 0, limit: int = 500) -> list[dict]:
    rows = db.query("SELECT id, ts, type, content FROM run_events WHERE run_id=? AND id>? ORDER BY id LIMIT ?",
                    (run_id, after, limit))
    for r in rows:
        r["content"] = json.loads(r["content"])
    return rows


def _system_prompt() -> str:
    cfg = config.load()
    vps_list = "\n".join(f"  - {v.name}: {v.ip}, SSH user {v.user}" + (f". User notes: {v.notes}" if v.notes else "")
                         for v in cfg.vps) or "  (none)"
    return prompts.SYSTEM.format(
        vps_list=vps_list, access_mode=cfg.access_mode, mode_text=prompts.MODE_TEXT[cfg.access_mode],
        prometheus_url=cfg.prometheus_url, budget=f"{cfg.limits.memory_max_tokens:,}",
        script_timeout=cfg.agent.script_timeout_s, system_md_max=cfg.agent.system_md_max_chars,
        config_log_text=prompts.CONFIG_LOG_TEXT[cfg.access_mode])


def _update_task(from_commit: str, to_commit: str) -> str:
    def git(*a: str) -> str:
        return subprocess.run(["git", "-C", str(paths.repo_dir()), *a], capture_output=True, text=True).stdout
    changed = git("diff", "--name-status", from_commit, to_commit).strip()
    # renames/copies list "R100<TAB>old<TAB>new": nodes may point at either path
    files = sorted({p for l in changed.splitlines() if "\t" in l for p in l.split("\t")[1:]})
    affected = store.nodes_for_files(files)
    aff_text = "\n".join(f"- {n['id']} ({n['type']}/{n['kind']}) in {n['source_file']}" for n in affected) or "(none)"
    ids = {n["id"] for n in affected}
    deps = {}
    for e in store.edges_for(ids):
        other = e["src"] if e["dst"] in ids else e["dst"]
        if other not in ids:
            deps.setdefault(other, []).append(f"{e['src']} -{e['type']}-> {e['dst']}")
    dep_text = "\n".join(f"- {nid}: {'; '.join(v[:3])}" for nid, v in sorted(deps.items())[:200]) or "(none)"
    if len(changed) > 8000:
        changed = changed[:8000] + "\n[... more; use git_diff with stat_only]"
    return prompts.UPDATE_TASK.format(from_commit=from_commit[:12], to_commit=to_commit[:12],
                                      changed=changed or "(none)", affected=aff_text,
                                      dependents=dep_text)


TRIM_KEEP_CHARS = 400
TRIM_MARK = "[older result trimmed to save tokens; run the tool again if you need it]"


def _trim_old_results(messages: list[dict], keep: int) -> None:
    """Keep the last `keep` tool results in full; cut older big ones to a preview. Every call resends the whole
    history, so old raw outputs are the main cost of a long run."""
    idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    for i in idx[:-keep] if keep > 0 else idx:
        c = messages[i].get("content") or ""
        if isinstance(c, str) and len(c) > TRIM_KEEP_CHARS + 200 and TRIM_MARK not in c:
            messages[i]["content"] = c[:TRIM_KEEP_CHARS] + f"\n... {TRIM_MARK}"


class Runner:
    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.run_id: int | None = None
        self._lock = asyncio.Lock()

    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    # ---------- lifecycle ----------

    def recover(self) -> None:
        """After a restart, running runs become paused so the user can continue them."""
        db.execute("UPDATE runs SET status='paused', pause_reason='restart' WHERE status='running'")

    async def start(self, kind: str) -> dict:
        async with self._lock:
            if self.busy() or db.one("SELECT id FROM runs WHERE status IN ('running','paused')"):
                raise RuntimeError("a run is already running or paused; continue or stop it first")
            cfg = config.load()
            head = await asyncio.to_thread(repocopy.head)
            if head is None:
                await asyncio.to_thread(repocopy.sync_now)
                head = await asyncio.to_thread(repocopy.head)
            if head is None:
                raise RuntimeError("the code copy is empty; check the codebase path")
            if kind == "update":
                base = db.kv_get("graph.commit")
                if not base:
                    raise RuntimeError("no full build has finished yet; start a full build first")
                if base == head:
                    raise RuntimeError("the graph is already up to date with the latest code")
                task = _update_task(base, head)
            else:
                kind, base, task = "initial", None, prompts.INITIAL_TASK
            run_id = db.execute("INSERT INTO runs(kind, status, token_budget, started_at, from_commit, to_commit) "
                                "VALUES(?,?,?,?,?,?)", (kind, "running", cfg.limits.memory_max_tokens, db.now(), base, head))
            ctx = tools.RunContext(run_id, head)
            messages = [{"role": "system", "content": _system_prompt()}, {"role": "user", "content": task}]
            self._launch(run_id, ctx, messages)
            return get_run(run_id)  # type: ignore[return-value]

    async def resume(self, run_id: int, extra_tokens: int) -> dict:
        async with self._lock:
            run = db.one("SELECT * FROM runs WHERE id=?", (run_id,))
            if run is None or run["status"] != "paused":
                raise RuntimeError("only paused runs can be continued")
            if self.busy():
                raise RuntimeError("another run is active")
            if extra_tokens <= 0:
                raise ValueError("extra_tokens must be positive")
            state = json.loads(run["state"] or "{}")
            if not state.get("messages"):
                raise RuntimeError("this run has no saved state; start a new one")
            new_budget = max(run["token_budget"], run["tokens_used"]) + extra_tokens
            db.execute("UPDATE runs SET status='running', pause_reason=NULL, token_budget=? WHERE id=?", (new_budget, run_id))
            _event(run_id, "info", {"message": f"continued with {extra_tokens:,} more tokens"})
            ctx = tools.RunContext.load(run_id, state.get("ctx", {}))
            messages = state["messages"]
            messages[0] = {"role": "system", "content": _system_prompt()}  # settings may have changed
            self._launch(run_id, ctx, messages)
            return get_run(run_id)  # type: ignore[return-value]

    async def stop(self, run_id: int) -> dict:
        run = get_run(run_id)
        if run is None:
            raise KeyError("no such run")
        if self.run_id == run_id and self.busy():
            self.task.cancel()  # type: ignore[union-attr]
            try:
                await self.task  # type: ignore[misc]
            except (asyncio.CancelledError, Exception):
                pass
        if run["status"] in ("running", "paused"):
            db.execute("UPDATE runs SET status='stopped', ended_at=? WHERE id=?", (db.now(), run_id))
            _event(run_id, "info", {"message": "stopped by user"})
        return get_run(run_id)  # type: ignore[return-value]

    async def on_commit(self, before: str | None, after: str) -> None:
        """Code copy got a new commit: update the graph if a full build exists."""
        if not db.kv_get("graph.commit"):
            return
        if self.busy() or db.one("SELECT id FROM runs WHERE status IN ('running','paused')"):
            db.kv_set("graph.pending_update", "1")
            return
        try:
            await self.start("update")
        except RuntimeError as e:
            log.info("no update run: %s", e)

    def _launch(self, run_id: int, ctx: tools.RunContext, messages: list[dict]) -> None:
        self.run_id = run_id
        self.task = asyncio.create_task(self._loop(run_id, ctx, messages), name=f"memory-run-{run_id}")

    # ---------- the loop ----------

    def _save(self, run_id: int, ctx: tools.RunContext, messages: list[dict]) -> None:
        db.execute("UPDATE runs SET state=? WHERE id=?",
                   (json.dumps({"messages": messages, "ctx": ctx.dump()}, default=str), run_id))

    async def _compact(self, run_id: int, ctx: tools.RunContext, messages: list[dict]) -> list[dict]:
        req = messages + [{"role": "user", "content": prompts.COMPACT_REQUEST}]
        reply = await llm.complete(req, tools=None, max_tokens=4000)
        self._add_tokens(run_id, reply.prompt_tokens + reply.completion_tokens)
        summary = reply.message.get("content") or ""
        _event(run_id, "compaction", {"summary": summary})
        return [messages[0], messages[1], {"role": "user", "content":
                "Your earlier history was cleared to free space. Summary of your work so far:\n\n" + summary
                + "\n\nYour current plan:\n" + tools.plan_text(ctx.plan)
                + "\n\nContinue. The graph, summaries and suggestions you saved are in the database (use graph_query)."}]

    def _add_tokens(self, run_id: int, n: int) -> int:
        db.execute("UPDATE runs SET tokens_used = tokens_used + ? WHERE id=?", (n, run_id))
        return db.one("SELECT tokens_used FROM runs WHERE id=?", (run_id,))["tokens_used"]  # type: ignore[index]

    async def _loop(self, run_id: int, ctx: tools.RunContext, messages: list[dict]) -> None:
        cfg = config.load()
        defs = tools.definitions(cfg.access_mode)
        window = llm.context_window()
        nudges = 0
        last_prompt = 0
        try:
            while True:
                run = db.one("SELECT tokens_used, token_budget, kind FROM runs WHERE id=?", (run_id,))
                if run["tokens_used"] >= run["token_budget"]:  # type: ignore[index]
                    self._pause(run_id, ctx, messages, run["kind"])  # type: ignore[index]
                    return
                _trim_old_results(messages, cfg.agent.keep_recent_tool_results)
                if last_prompt > min(cfg.agent.compaction_threshold * window, cfg.agent.compaction_max_tokens):
                    messages = await self._compact(run_id, ctx, messages)
                    last_prompt = 0
                reply = await llm.complete(messages, defs)
                last_prompt = reply.prompt_tokens
                self._add_tokens(run_id, reply.prompt_tokens + reply.completion_tokens)
                msg = reply.message
                messages.append(msg)
                if msg.get("content"):
                    _event(run_id, "assistant", {"text": msg["content"]})
                calls = msg.get("tool_calls") or []
                if not calls:
                    open_steps = [p for p in ctx.plan if p["status"] in ("pending", "in_progress")]
                    if open_steps and nudges < MAX_NUDGES:
                        nudges += 1
                        messages.append({"role": "user", "content": prompts.NUDGE.format(
                            open_steps=tools.plan_text(open_steps))})
                        continue
                    self._finish(run_id, ctx)
                    return
                for c in calls:
                    try:
                        args = json.loads(c["function"]["arguments"] or "{}")
                    except Exception:
                        args = c["function"]["arguments"]
                    _event(run_id, "tool_call", {"name": c["function"]["name"], "args": args})
                results = await asyncio.gather(*(tools.call(ctx, c["function"]["name"], c["function"]["arguments"])
                                                 for c in calls))
                for c, (res, is_err) in zip(calls, results):
                    _event(run_id, "tool_result", {"name": c["function"]["name"], "result": res[:EVENT_TEXT_MAX],
                                                   "is_error": is_err})
                    messages.append({"role": "tool", "tool_call_id": c["id"], "content": res})
                self._save(run_id, ctx, messages)
        except asyncio.CancelledError:
            self._save(run_id, ctx, messages)
            raise
        except Exception as e:
            log.exception("memory run %s failed", run_id)
            self._save(run_id, ctx, messages)
            db.execute("UPDATE runs SET status='failed', error=?, ended_at=? WHERE id=?", (f"{type(e).__name__}: {e}"[:2000], db.now(), run_id))
            _event(run_id, "error", {"message": f"{type(e).__name__}: {e}"[:4000]})
        finally:
            asyncio.get_running_loop().call_soon(self._maybe_pending)

    def _pause(self, run_id: int, ctx: tools.RunContext, messages: list[dict], kind: str) -> None:
        self._save(run_id, ctx, messages)
        if kind == "initial":
            have = {r["scope"] for r in db.query("SELECT scope FROM summaries")}
            for s in store.nodes(type="service"):
                if s["name"] not in ctx.summarized and s["name"] not in have:
                    store.set_incomplete(s["name"], True)
        db.execute("UPDATE runs SET status='paused', pause_reason='token_limit' WHERE id=?", (run_id,))
        _event(run_id, "info", {"message": "token budget reached; the partial graph is saved. Waiting for the user to continue."})

    def _finish(self, run_id: int, ctx: tools.RunContext) -> None:
        db.execute("UPDATE runs SET status='done', ended_at=?, state=NULL WHERE id=?", (db.now(), run_id))
        if ctx.commit:
            db.kv_set("graph.commit", ctx.commit)
        now = db.now()
        for v in config.load().vps:
            db.execute("""INSERT INTO vps_status(name, last_discovery) VALUES(?,?)
                          ON CONFLICT(name) DO UPDATE SET last_discovery=excluded.last_discovery""", (v.name, now))
        _event(run_id, "info", {"message": "run finished"})

    def _maybe_pending(self) -> None:
        if db.kv_get("graph.pending_update") == "1" and not self.busy():
            db.kv_set("graph.pending_update", "0")
            asyncio.ensure_future(self._start_pending())

    async def _start_pending(self) -> None:
        try:
            await self.start("update")
        except RuntimeError as e:
            log.info("pending update skipped: %s", e)


runner = Runner()
