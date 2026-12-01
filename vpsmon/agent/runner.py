"""Runs the memory agent: one agent per run, with context compaction, a token budget that pauses the run
and asks the user to continue, and live events for the dashboard."""
from __future__ import annotations

import asyncio
import json
import logging
import subprocess

from .. import config, db, llm, paths, repocopy, secrets_store
from ..graph import store
from . import prompts, questions, stages, tools

log = logging.getLogger("vpsmon.agent")

MAX_NUDGES = 2
CACHED_WEIGHT = 0.1   # cached input tokens count at 10% toward the budget (roughly what providers charge)
EVENT_TEXT_MAX = 20_000


def _event(run_id: int, type: str, content: dict) -> None:
    db.execute("INSERT INTO run_events(run_id, ts, type, content) VALUES(?,?,?,?)",
               (run_id, db.now(), type, json.dumps(content, default=str)))


def get_run(run_id: int) -> dict | None:
    r = db.one("SELECT id, kind, status, tokens_used, token_budget, tokens_raw, tokens_cached, started_at, ended_at, from_commit, to_commit, "
               "error, pause_reason FROM runs WHERE id=?", (run_id,))
    return r


def list_runs(limit: int = 100) -> list[dict]:
    return db.query("SELECT id, kind, status, tokens_used, token_budget, tokens_raw, tokens_cached, started_at, ended_at, from_commit, to_commit, "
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
        config_log_text=prompts.CONFIG_LOG_TEXT[cfg.access_mode]) + (
        "" if secrets_store.get("brave_api_key") else
        "\nNote: web_search is not available in this setup (no search key). Use web_fetch on official URLs you know, "
        "or the default/sample config files installed on the server (e.g. under /usr/share).\n") + (
        "" if cfg.jev.enabled else
        "\nNote: Jev is turned off in this setup. Server commands are checked by code only (allowlist, parser, dry "
        "run, backup, test, auto-restore), so be especially careful and minimal.\n")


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


def _services_without_summary() -> list[str]:
    have = {r["scope"] for r in db.query("SELECT scope FROM summaries")}
    return [s["name"] for s in store.nodes(type="service") if s["name"] not in have]


TRIM_KEEP_CHARS = 400
TRIM_BATCH = 8
TRIM_MARK = "[older result trimmed to save tokens; run the tool again if you need it]"


def _trim_old_results(messages: list[dict], keep_turns: int, trim_after_tokens: int) -> bool:
    """Trim old tool results only when the history is really big, and then all at once. Trimming changes old
    messages, which breaks the provider's prompt cache and can make the agent re-read what it just saw, so it should
    happen rarely. Results from the last `keep_turns` model turns are never trimmed. Returns True if it trimmed."""
    if sum(len(m.get("content") or "") for m in messages if isinstance(m.get("content"), str)) // 4 < trim_after_tokens:
        return False
    turns = [i for i, m in enumerate(messages) if m.get("role") == "assistant"]
    cutoff = turns[-keep_turns] if len(turns) >= keep_turns else 0
    trimmed = False
    for i, m in enumerate(messages[:cutoff]):
        c = m.get("content") or ""
        if m.get("role") == "tool" and isinstance(c, str) and len(c) > TRIM_KEEP_CHARS + 200 and TRIM_MARK not in c:
            m["content"] = c[:TRIM_KEEP_CHARS] + f"\n... {TRIM_MARK}"
            trimmed = True
    return trimmed


SAVE_TOOLS = {"graph_upsert_node", "graph_upsert_edge", "graph_delete", "write_summary", "suggest_config_log",
              "suggest_code_log"}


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
            if kind == "initial" and cfg.agent.staged_builds:
                ctx.stage = stages.new_state()
                ctx.stage["list"][0]["allowance"] = stages.allowance(ctx.stage, 0, cfg.limits.memory_max_tokens)
                task = stages.task_for(ctx.stage, cfg.limits.memory_max_tokens)
                _event(run_id, "info", {"message": "staged build: discovery first, then one stage per service, "
                                                   "then a wrap-up"})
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
            db.execute("UPDATE runs SET status='running', pause_reason=NULL, error=NULL, token_budget=? WHERE id=?",
                       (new_budget, run_id))
            _event(run_id, "info", {"message": f"continued with {extra_tokens:,} more tokens"})
            ctx = tools.RunContext.load(run_id, state.get("ctx", {}))
            if ctx.stage:   # more budget: give the current stage its fair share of what is now left
                st = ctx.stage
                cur = st["list"][st["index"]]
                spent = run["tokens_used"] - cur["start_tokens"]
                if cur["kind"] == "discovery":
                    cur["allowance"] = max(cur["allowance"], int(new_budget * stages.DISCOVERY_SHARE))
                elif cur["kind"] == "service":
                    cur["allowance"] = spent + stages.allowance(st, run["tokens_used"], new_budget)
                st["warned"], st["over_turns"] = False, 0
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
            self._maybe_pending()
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
        self._add_tokens(run_id, reply)
        summary = reply.message.get("content") or ""
        _event(run_id, "compaction", {"summary": summary})
        run = db.one("SELECT tokens_used, token_budget FROM runs WHERE id=?", (run_id,)) or {}
        return [messages[0], messages[1], {"role": "user", "content":
                "Your earlier history was cleared to free space. Summary of your work so far:\n\n" + summary
                + "\n\nYour current plan:\n" + tools.plan_text(ctx.plan)
                + "\n\n" + stages.coverage_text(ctx, run.get("tokens_used", 0), run.get("token_budget", 0))
                + "\n\nContinue. The graph, summaries and suggestions you saved are in the database (use graph_query)."}]

    def _next_stage(self, run_id: int, ctx: tools.RunContext, final_text: str) -> list[dict] | None:
        """Close the current stage and open the next one with a fresh conversation. None when all are done."""
        st = ctx.stage
        assert st is not None
        run = db.one("SELECT tokens_used, token_budget FROM runs WHERE id=?", (run_id,))
        used, budget = run["tokens_used"], run["token_budget"]  # type: ignore[index]
        cur = st["list"][st["index"]]
        cur["status"], cur["spent"] = "done", used - cur["start_tokens"]
        q_service, open_q = self._open_questions(ctx)
        if open_q:   # the stage ended (nudges or allowance used up) with questions unanswered: say so everywhere
            listed = "; ".join(f"{r['question']} ({r['why']})" for r in open_q)
            final_text = (final_text or "") + f"\n\n[vpsmon] Open questions for {q_service}: {listed}"
            _event(run_id, "info", {"message": f"stage ended with open questions for {q_service}: {listed}"})
            store.set_incomplete(q_service, True)
        stages.add_note(st, stages.stage_label(cur), final_text)
        if cur["kind"] == "service":
            have = {r["scope"] for r in db.query("SELECT scope FROM summaries")}
            if cur["service"] not in have:
                store.set_incomplete(cur["service"], True)
            elif q_service and not open_q:   # answered after the summary was written: complete now
                store.set_incomplete(q_service, False)
        if cur["kind"] == "discovery" or (st["index"] + 1 < len(st["list"])
                                          and st["list"][st["index"] + 1]["kind"] == "wrapup"):
            added = stages.add_service_stages(st)      # services found in discovery, or later ones
            if added:
                _event(run_id, "info", {"message": f"services to map, one stage each: {', '.join(added)}"})
        st["index"] += 1
        if st["index"] >= len(st["list"]):
            return None
        nxt = st["list"][st["index"]]
        nxt["status"], nxt["start_tokens"] = "running", used
        nxt["allowance"] = stages.allowance(st, used, budget)
        st["warned"], st["over_turns"] = False, 0
        ctx.plan = []
        mapped_from = (f", {stages.own_label(store.service_node(nxt['service']))}" if nxt["kind"] == "service" else "")
        _event(run_id, "info", {"message": f"stage {st['index'] + 1} of {len(st['list'])}: {stages.stage_label(nxt)} "
                                           f"(allowance {nxt['allowance']:,} tokens{mapped_from})"})
        task = stages.task_for(st, budget) + "\n\n" + stages.coverage_text(ctx, used, budget)
        return [{"role": "system", "content": _system_prompt()}, {"role": "user", "content": task}]

    def _missing_summaries(self, ctx: tools.RunContext, kind: str) -> list[str]:
        if ctx.stage:
            cur = ctx.stage["list"][ctx.stage["index"]]
            have = {r["scope"] for r in db.query("SELECT scope FROM summaries")}
            if cur["kind"] == "service":
                return [] if cur["service"] in have else [cur["service"]]
            if cur["kind"] == "wrapup":
                return _services_without_summary() + ([] if "system" in have else ["system (system.md)"])
            return []
        return _services_without_summary() if kind == "initial" else []

    def _code_folder_problems(self, ctx: tools.RunContext, kind: str) -> list[str]:
        """Discovery (or a one-conversation first build) may not finish with a service whose code_folder is missing
        or unusable, or with no service running the repository's code."""
        if ctx.stage:
            if ctx.stage["list"][ctx.stage["index"]]["kind"] != "discovery":
                return []
        elif kind != "initial":
            return []
        return stages.code_folder_problems()

    def _open_questions(self, ctx: tools.RunContext) -> tuple[str, list[dict]]:
        """Map questions of the current own-code service stage that have no answer yet (see questions.py)."""
        if not ctx.stage:
            return "", []
        cur = ctx.stage["list"][ctx.stage["index"]]
        if cur["kind"] != "service":
            return "", []
        node = store.service_node(cur["service"])
        if not node or not stages.is_own(node):
            return "", []
        return node["name"], questions.open_questions(node["name"])

    def _stage_check(self, run_id: int, ctx: tools.RunContext, used: int, next_cost: int = 0) -> str | None:
        """Allowance of the current stage: a reminder at 80%, 'finish now' at 100%, then vpsmon moves on.
        Returns a note to append, or 'NEXT' to end the stage now."""
        st = ctx.stage
        if not st:
            return None
        cur = st["list"][st["index"]]
        if cur["kind"] == "wrapup" or not cur["allowance"]:
            return None
        spent = used - cur["start_tokens"] + next_cost   # look one call ahead, like the budget pause
        what = f"the service \"{cur['service']}\"" if cur["kind"] == "service" else "discovery"
        if spent >= cur["allowance"]:
            if st["over_turns"] >= 2:
                _event(run_id, "info", {"message": f"stage allowance used up: vpsmon moves on from {what}"})
                return "NEXT"
            st["over_turns"] += 1
            return (f"\n[vpsmon: this stage's token allowance ({cur['allowance']:,}) is used up. Save what you have"
                    + (f", write_summary(scope=\"{cur['service']}\")" if cur["kind"] == "service" else "")
                    + ", and finish this stage now with a short final message (no tool calls). vpsmon moves to the "
                      f"next stage after {3 - st['over_turns']} more turn(s).]")
        if spent >= 0.8 * cur["allowance"] and not st["warned"]:
            st["warned"] = True
            return (f"\n[vpsmon: 80% of this stage's allowance is used ({spent:,} of {cur['allowance']:,}). Start "
                    f"wrapping up {what}: save what you verified"
                    + (f", write its summary" if cur["kind"] == "service" else "") + ", then finish the stage.]")
        return None

    def _add_tokens(self, run_id: int, reply) -> int:
        """Budget tokens = new input + 10% of cached input + output. Raw and cached totals are kept too."""
        cached = reply.cached_tokens
        weighted = round((reply.prompt_tokens - cached) + cached * CACHED_WEIGHT + reply.completion_tokens)
        db.execute("UPDATE runs SET tokens_used = tokens_used + ?, tokens_raw = tokens_raw + ?, "
                   "tokens_cached = tokens_cached + ? WHERE id=?",
                   (weighted, reply.prompt_tokens + reply.completion_tokens, cached, run_id))
        return db.one("SELECT tokens_used FROM runs WHERE id=?", (run_id,))["tokens_used"]  # type: ignore[index]

    async def _loop(self, run_id: int, ctx: tools.RunContext, messages: list[dict]) -> None:
        cfg = config.load()
        defs = tools.definitions(cfg.access_mode, has_search=bool(secrets_store.get("brave_api_key")))
        window = llm.context_window()
        nudges = 0
        last_prompt = 0
        last_cost = 0   # budget cost of the previous call: the next one costs about the same or a bit more
        calls_since_save = 0
        try:
            while True:
                run = db.one("SELECT tokens_used, token_budget, kind FROM runs WHERE id=?", (run_id,))
                # pause BEFORE a call that would likely go over the budget, not after it
                if run["tokens_used"] + last_cost > run["token_budget"]:  # type: ignore[index]
                    self._pause(run_id, ctx, messages, run["kind"])  # type: ignore[index]
                    return
                _trim_old_results(messages, cfg.agent.keep_recent_turns, cfg.agent.trim_after_tokens)
                if last_prompt > min(cfg.agent.compaction_threshold * window, cfg.agent.compaction_max_tokens):
                    messages = await self._compact(run_id, ctx, messages)
                    last_prompt = 0
                try:
                    reply = await llm.complete(messages, defs)
                except Exception as e:  # rate limit, timeout, provider outage: pause so the user can continue later
                    log.warning("model call failed in run %s: %s", run_id, e)
                    self._save(run_id, ctx, messages)
                    db.execute("UPDATE runs SET status='paused', pause_reason='llm_error', error=? WHERE id=?",
                               (f"{type(e).__name__}: {e}"[:2000], run_id))
                    _event(run_id, "error", {"message": f"The model call failed, so the run is paused (continue it "
                                                        f"later): {type(e).__name__}: {e}"[:4000]})
                    return
                last_prompt = reply.prompt_tokens
                used = self._add_tokens(run_id, reply)
                last_cost = used - run["tokens_used"]  # type: ignore[index]
                msg = reply.message
                messages.append(msg)
                if msg.get("content"):
                    _event(run_id, "assistant", {"text": msg["content"]})
                calls = msg.get("tool_calls") or []
                if not calls:
                    open_steps = [p for p in ctx.plan if p["status"] in ("pending", "in_progress")]
                    missing = self._missing_summaries(ctx, run["kind"])  # type: ignore[index]
                    over = bool(ctx.stage and ctx.stage["over_turns"])   # allowance used up: let it finish
                    q_service, open_q = self._open_questions(ctx)
                    folders = self._code_folder_problems(ctx, run["kind"])  # type: ignore[index]
                    if (open_steps or missing or open_q or folders) and nudges < MAX_NUDGES and not over:
                        nudges += 1
                        text = prompts.NUDGE.format(open_steps=tools.plan_text(open_steps)) if open_steps else ""
                        if folders:
                            text += ("\n\nFix code_folder before finishing (it decides whether a service is mapped "
                                     "from code or from config):\n" + "\n".join(f"- {f}" for f in folders))
                        if open_q:
                            text += "\n\n" + questions.nudge_text(q_service, open_q)
                        if missing:
                            text += ("\n\nNo summary yet for: " + ", ".join(missing)
                                     + ". Write them with write_summary before finishing.")
                        messages.append({"role": "user", "content": text.strip()})
                        continue
                    if ctx.stage:
                        nxt = self._next_stage(run_id, ctx, msg.get("content") or "")
                        if nxt is not None:
                            messages, nudges, last_prompt, calls_since_save = nxt, 0, 0, 0
                            self._save(run_id, ctx, messages)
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
                budget = db.one("SELECT token_budget FROM runs WHERE id=?", (run_id,))["token_budget"]  # type: ignore[index]
                messages[-1]["content"] += f"\n\n[budget: {used:,} of {budget:,} tokens used ({used * 100 // max(budget, 1)}%)]"
                ctx.turns += 1
                every = cfg.agent.coverage_every_turns
                if every > 0 and ctx.turns % every == 0:
                    messages[-1]["content"] += "\n" + stages.coverage_text(ctx, used, budget)
                note = self._stage_check(run_id, ctx, used, last_cost)
                if note == "NEXT":
                    last_text = next((m.get("content") for m in reversed(messages)
                                      if m.get("role") == "assistant" and m.get("content")), "")
                    nxt = self._next_stage(run_id, ctx, "(ended by vpsmon: allowance used up) " + (last_text or ""))
                    if nxt is None:
                        self._finish(run_id, ctx)
                        return
                    messages, nudges, last_prompt, calls_since_save = nxt, 0, 0, 0
                    self._save(run_id, ctx, messages)
                    continue
                if note:
                    messages[-1]["content"] += note
                if any(c["function"]["name"] in SAVE_TOOLS for c in calls):
                    calls_since_save = 0
                else:
                    calls_since_save += 1
                    if calls_since_save >= cfg.agent.save_reminder_calls:
                        calls_since_save = 0
                        messages[-1]["content"] += (
                            f"\n[vpsmon: {cfg.agent.save_reminder_calls} calls without saving anything. Save what you "
                            "have verified so far now (graph_upsert_node / graph_upsert_edge, write_summary), then "
                            "continue. Work you only keep in your head is lost on a pause or compaction.]")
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
        kind = (db.one("SELECT kind FROM runs WHERE id=?", (run_id,)) or {}).get("kind")
        if kind == "initial":
            for name in _services_without_summary():
                store.set_incomplete(name, True)     # the dashboard shows the gap instead of hiding it
            # a full build re-maps everything: nodes it did not confirm are left over from an older graph
            stale = [r["id"] for r in db.query("SELECT id FROM nodes WHERE run_id IS NOT ? ", (run_id,))]
            if stale and len(stale) < len(store.nodes()) :
                for nid in stale:
                    store.delete_node(nid)
                names = {n["name"] for n in store.nodes(type="service")}
                for r in db.query("SELECT scope FROM summaries WHERE scope<>'system'"):
                    if r["scope"] not in names:
                        db.execute("DELETE FROM summaries WHERE scope=?", (r["scope"],))
                _event(run_id, "info", {"message": f"removed {len(stale)} nodes from the old graph that this full "
                                                   f"build did not find again"})
        db.execute("UPDATE runs SET status='done', ended_at=?, state=NULL WHERE id=?", (db.now(), run_id))
        if ctx.commit:
            db.kv_set("graph.commit", ctx.commit)
        now = db.now()
        for v in config.load().vps:
            db.execute("""INSERT INTO vps_status(name, last_discovery) VALUES(?,?)
                          ON CONFLICT(name) DO UPDATE SET last_discovery=excluded.last_discovery""", (v.name, now))
        _event(run_id, "info", {"message": "run finished"})

    def _maybe_pending(self) -> None:
        """Start a queued update only when no run is running or paused; keep the flag until the start succeeds."""
        if self.busy() or db.one("SELECT id FROM runs WHERE status IN ('running','paused')"):
            return
        last = db.one("SELECT status FROM runs ORDER BY id DESC LIMIT 1")
        if last and last["status"] == "failed":
            return  # never chain automatic runs after a failure (it could loop and burn tokens)
        if db.kv_get("graph.pending_update") == "1" or self._graph_behind():
            asyncio.ensure_future(self._start_pending())

    def _graph_behind(self) -> bool:
        """After a finished build: has the code copy moved past the commit the graph was built from?"""
        base = db.kv_get("graph.commit")
        try:
            return bool(base) and repocopy.head() not in (None, base)
        except Exception:
            return False

    async def _start_pending(self) -> None:
        try:
            await self.start("update")
            db.kv_set("graph.pending_update", "0")
        except RuntimeError as e:
            if "already up to date" in str(e):
                db.kv_set("graph.pending_update", "0")
            else:
                db.kv_set("graph.pending_update", "1")
            log.info("pending update not started: %s", e)


runner = Runner()
