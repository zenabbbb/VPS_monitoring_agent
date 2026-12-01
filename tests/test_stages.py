"""Staged full builds (discovery, one stage per service, wrap-up), stage allowances, coverage tracking, and the
instructions for third-party services and config includes."""
from __future__ import annotations

import asyncio
import json

import pytest

from vpsmon import config, db
from vpsmon.agent import prompts, stages, tools
from vpsmon.agent import runner as runner_mod
from vpsmon.graph import store
from vpsmon.llm import Reply


def _write(code, rel, text):
    p = code / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def node(id, type, kind, name, **kw):
    return ("graph_upsert_node", {"id": id, "type": type, "kind": kind, "name": name, **kw})


API = node("svc:api", "service", "backend", "api", details={"code_folder": "api"})
DB = node("svc:db", "service", "database", "db", details={"code_folder": "none (third-party)"})
WEB = node("svc:web", "service", "frontend", "web", details={"code_folder": "web"})
EDGES = [("graph_upsert_edge", {"src": "svc:web", "dst": "svc:api", "type": "talks_to"}),
         ("graph_upsert_edge", {"src": "svc:api", "dst": "svc:db", "type": "talks_to"})]


class StageModel:
    """Answers by stage: script[key] is a list of steps; a step is a list of (tool, args), or a str (final text)."""

    def __init__(self, script, tokens=100):
        self.script, self.tokens, self.seen = {k: list(v) for k, v in script.items()}, tokens, []

    def key(self, messages):
        task = messages[1]["content"]
        if "discovery (Level 1" in task.split("\n", 1)[0]:
            return "discovery"
        if "wrap-up" in task.split("\n", 1)[0]:
            return "wrapup"
        return task.split('service "', 1)[1].split('"', 1)[0]

    async def complete(self, messages, tools=None, max_tokens=16000, **kw):
        if tools is None:
            return Reply({"role": "assistant", "content": "SUMMARY"}, 10, 0)
        k = self.key(messages)
        self.seen.append((k, len(messages), messages[1]["content"], messages[-1].get("content")))
        steps = self.script.get(k) or []
        step = steps.pop(0) if steps else f"done with {k}"
        if isinstance(step, str):
            return Reply({"role": "assistant", "content": step}, self.tokens, 0)
        calls = [{"id": f"c{len(self.seen)}_{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
                 for i, (n, a) in enumerate(step)]
        return Reply({"role": "assistant", "content": "", "tool_calls": calls}, self.tokens, 0)


@pytest.fixture
def staged(cfg, tmp_path, monkeypatch):
    cfg.agent.staged_builds = True
    cfg.limits.memory_max_tokens = 100_000
    config.save(cfg)
    _write(tmp_path / "code", "api/main.py", "x = 1\n")
    _write(tmp_path / "code", "web/app.js", "fetch('/api')\n")
    monkeypatch.setattr(runner_mod.llm, "context_window", lambda *a: 1_000_000)

    def use(model):
        monkeypatch.setattr(runner_mod.llm, "complete", model.complete)
        return model
    return use


async def _wait(run_id, t=10):
    for _ in range(int(t / 0.02)):
        r = runner_mod.get_run(run_id)
        if r["status"] != "running":
            return r
        await asyncio.sleep(0.02)
    raise AssertionError("run did not finish")


def _infos(run_id):
    return [e["content"]["message"] for e in runner_mod.events(run_id) if e["type"] == "info"]


def summary(scope):
    return [("write_summary", {"scope": scope, "content": f"{scope} summary"})]


def answered(svc, done=("starts",)):
    """mark_none for the map questions the script does not answer with nodes."""
    from vpsmon.agent import questions
    return [("mark_none", {"service": svc, "question": q, "checked": f"looked through the {svc} code: nothing of this kind"})
            for q in questions.QUESTIONS if q not in done]


async def test_staged_build_order_fresh_conversations_and_notes(staged):
    m = staged(StageModel({
        "discovery": [[API, DB, WEB], EDGES, "Found api, db, web. NOTE-FROM-DISCOVERY: deploy is deploy/x.sh"],
        "db": [[node("db:listener:5432", "entry_point", "listener", "postgres 5432", service="db"),
                node("db:database:app", "resource", "database", "app", service="db")], summary("db"), "db mapped"],
        "api": [[node("api:route:GET /items", "entry_point", "backend_route", "GET /items", service="api")],
                answered("api"), summary("api"), "api mapped"],
        "web": [[node("web:page:/", "entry_point", "frontend_page", "/", service="web"),
                 ("graph_upsert_edge", {"src": "web:page:/", "dst": "api:route:GET /items", "type": "calls"})],
                answered("web"), summary("web"), "web mapped"],
        "wrapup": [summary("system"), "all done"],
    }))
    r = runner_mod.Runner()
    run = await _wait((await r.start("initial"))["id"])
    assert run["status"] == "done", run
    order = []
    for k, *_ in m.seen:
        if not order or order[-1] != k:
            order.append(k)
    assert order == ["discovery", "db", "api", "web", "wrapup"]          # called services before their callers
    firsts = {}
    for k, n, task, _ in m.seen:
        firsts.setdefault(k, (n, task))
    for k in ("db", "api", "web", "wrapup"):
        n, task = firsts[k]
        assert n == 2                                                      # a fresh conversation: system + task
        assert "NOTE-FROM-DISCOVERY" in task                               # notes passed forward
        assert "svc:api" in task                                           # the graph so far
        assert "[vpsmon coverage]" in task
    assert "- api: api:route:GET /items" in firsts["web"][1]               # it sees the API's entry points by id
    assert "third-party" in firsts["db"][1] and "include" in firsts["db"][1]
    assert db.one("SELECT 1 FROM edges WHERE src='web:page:/' AND dst='api:route:GET /items'")
    infos = _infos(run["id"])
    assert any("services to map, one stage each: db (third-party), api (your code), web (your code)" in i for i in infos)
    assert any(i.startswith("stage 5 of 5: wrap-up") for i in infos)
    assert not any(s["incomplete"] for s in store.nodes(type="service"))


async def test_stage_allowance_reminds_then_moves_on(staged, cfg):
    cfg.limits.memory_max_tokens = 30_000
    config.save(cfg)
    busy = [[("list_dir", {"path": "api"})]] * 200
    m = staged(StageModel({
        "discovery": [[API], "found api"],
        "api": busy,                                                        # never finishes on its own
        "wrapup": [summary("system"), "done"],
    }, tokens=300))
    r = runner_mod.Runner()
    run = await _wait((await r.start("initial"))["id"])
    assert run["status"] == "done", run
    texts = [x[3] or "" for x in m.seen if x[0] == "api"]
    assert any("80% of this stage's allowance" in t for t in texts)
    assert any("allowance" in t and "is used up" in t for t in texts)
    assert any("vpsmon moves on from the service" in i for i in _infos(run["id"]))
    assert store.service_node("api")["incomplete"]                          # no summary: shown as incomplete
    api_calls = sum(1 for x in m.seen if x[0] == "api")
    assert api_calls < 200                                                   # it was stopped
    assert any(x[0] == "wrapup" for x in m.seen)


async def test_service_stage_nudges_only_for_its_own_summary(staged):
    m = staged(StageModel({
        "discovery": [[API, DB], "found"],
        "db": ["finished without summary", summary("db"), "ok"],
        "api": [summary("api"), "ok"],
        "wrapup": [summary("system"), "ok"],
    }))
    r = runner_mod.Runner()
    run = await _wait((await r.start("initial"))["id"])
    assert run["status"] == "done"
    db_msgs = [x[3] or "" for x in m.seen if x[0] == "db"]
    assert any("No summary yet for: db" in t for t in db_msgs)
    assert not any("api" in t.split("No summary yet for:", 1)[-1] for t in db_msgs if "No summary yet" in t)


async def test_pause_and_resume_inside_a_stage(staged, cfg):
    cfg.limits.memory_max_tokens = 700
    config.save(cfg)
    m = staged(StageModel({
        "discovery": [[API], "found"],
        "api": [[("list_dir", {"path": "api"})]] * 3 + [summary("api"), "ok"],
        "wrapup": [summary("system"), "ok"],
    }, tokens=150))
    r = runner_mod.Runner()
    run = await _wait((await r.start("initial"))["id"])
    assert run["status"] == "paused"
    state = json.loads(db.one("SELECT state FROM runs WHERE id=?", (run["id"],))["state"])
    assert state["ctx"]["stage"]["index"] >= 1                              # stage state is saved
    run = await r.resume(run["id"], 5000)
    run = await _wait(run["id"])
    assert run["status"] == "done", run
    assert db.one("SELECT 1 FROM summaries WHERE scope='system'")


# ---------- coverage ----------

def test_code_folders_split_big_and_skip_low_value(tmp_path):
    for i in range(35):
        _write(tmp_path, f"backend/app/api/r{i}.py", "x")
    _write(tmp_path, "backend/app/models.py", "x")
    for i in range(3):
        _write(tmp_path, f"backend/tests/t{i}.py", "x")
        _write(tmp_path, f"backend/app/alembic/versions/v{i}.py", "x")
    _write(tmp_path, "worker/main.go", "x")
    _write(tmp_path, "docs/readme.md", "x")
    _write(tmp_path, "node_like/.hidden/x.py", "x")
    f = dict(stages.code_folders(tmp_path))
    assert f["worker"] == 1
    assert "backend" not in f and "backend/app" not in f                   # big: shown by subfolder
    assert f["backend/app/api"] == 35
    assert not any("tests" in k or "alembic" in k or "docs" in k for k in f)


def test_coverage_text_and_marking(cfg, tmp_path):
    _write(tmp_path / "code", "api/main.py", "x")
    _write(tmp_path / "code", "billing/pay.py", "x")
    store.upsert_node(id="svc:api", type="service", kind="backend", name="api", details={"code_folder": "api"})
    store.upsert_node(id="svc:pg", type="service", kind="database", name="pg", details={"code_folder": "none"})
    ctx = tools.RunContext(1, None)
    ctx._folders = [("api", 1), ("billing", 1)]
    stages.mark_looked(ctx, "read_file", {"path": "api/main.py"})
    stages.mark_looked(ctx, "grep", {"pattern": "x"})                      # whole-repo search: not "looked at"
    t = stages.coverage_text(ctx, 0, 1000)
    assert "api: L2 0, logs 0, summary NO" in t and "pg (3rd-party)" in t
    assert "looked at: 1 of 2" in t and "billing (1)" in t


async def test_coverage_note_every_n_turns(cfg, tmp_path, monkeypatch):
    cfg.agent.coverage_every_turns = 2
    config.save(cfg)
    _write(tmp_path / "code", "api/main.py", "x = 1\n")
    monkeypatch.setattr(runner_mod.llm, "context_window", lambda *a: 1_000_000)
    seen = []

    class M:
        n = 0

        async def complete(self, messages, tools=None, **kw):
            seen.append(messages[-1].get("content") or "")
            M.n += 1
            if M.n <= 4:
                return Reply({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{M.n}", "type": "function",
                              "function": {"name": "list_dir", "arguments": "{}"}}]}, 10, 0)
            return Reply({"role": "assistant", "content": "done"}, 10, 0)
    monkeypatch.setattr(runner_mod.llm, "complete", M().complete)
    run = await _wait((await runner_mod.Runner().start("initial"))["id"])
    assert run["status"] == "done"
    marks = ["[vpsmon coverage]" in s for s in seen]
    assert marks[2] and marks[4] and not marks[1] and not marks[3]


def test_order_by_calls_handles_cycles(cfg):
    for n in ("a", "b", "c"):
        store.upsert_node(id=f"svc:{n}", type="service", kind="backend", name=n)
    store.upsert_edge("svc:a", "svc:b", "talks_to")
    store.upsert_edge("svc:b", "svc:a", "talks_to")
    store.upsert_edge("svc:c", "svc:a", "talks_to")
    names = [r["name"] for r in stages.order_by_calls(stages.service_rows())]
    assert sorted(names) == ["a", "b", "c"] and names[-1] == "c"


def _order(names, links):
    for n in names:
        store.upsert_node(id=f"svc:{n}", type="service", kind="backend", name=n)
    for a, b in links:
        store.upsert_edge(f"svc:{a}", f"svc:{b}", "talks_to")
    return [r["name"] for r in stages.order_by_calls(stages.service_rows())]


def test_order_caller_outside_a_loop_waits_for_the_loop(cfg):
    # "api" sorts first by name, but it calls into the x <-> y loop: the loop must be mapped first
    assert _order(["api", "x", "y"], [("api", "x"), ("x", "y"), ("y", "x")]) == ["x", "y", "api"]


def test_order_two_separate_loops(cfg):
    # gw calls both loops; loop {d, e} also calls loop {a, b}
    order = _order(["a", "b", "d", "e", "gw"],
                   [("a", "b"), ("b", "a"), ("d", "e"), ("e", "d"), ("d", "a"), ("gw", "d"), ("gw", "a")])
    assert order == ["a", "b", "d", "e", "gw"]


def test_order_loop_inside_a_chain(cfg):
    # web -> (svc1 <-> svc2) -> db
    order = _order(["web", "svc1", "svc2", "db"],
                   [("web", "svc1"), ("svc1", "svc2"), ("svc2", "svc1"), ("svc2", "db")])
    assert order == ["db", "svc1", "svc2", "web"]


def test_order_without_loops_is_plain_called_first(cfg):
    # the pretix shape: nginx -> web -> (postgres, redis, worker), worker -> (postgres, redis)
    order = _order(["nginx", "postgres", "redis", "web", "worker"],
                   [("nginx", "web"), ("web", "postgres"), ("web", "redis"), ("web", "worker"),
                    ("worker", "postgres"), ("worker", "redis")])
    assert order == ["postgres", "redis", "worker", "web", "nginx"]


def test_order_is_the_same_every_time(cfg):
    links = [("a", "b"), ("b", "c"), ("c", "a"), ("d", "a"), ("e", "d"), ("e", "b")]
    first = _order(["a", "b", "c", "d", "e"], links)
    for _ in range(5):
        assert [r["name"] for r in stages.order_by_calls(stages.service_rows())] == first
    assert first[:3] == ["a", "b", "c"] and first[3:] == ["d", "e"]


# ---------- instructions and third-party maps ----------

def test_instructions_cover_includes_third_party_and_reading():
    s = prompts.SYSTEM
    assert "include_dir" in s and "A conclusion of \"off\" or \"default\" needs the included files" in s
    assert "Big codebases" in s and "about a third" in s
    assert "Level 2 maps (one service at a time, yours and third-party)" in prompts.INITIAL_TASK
    assert "Level 1 nodes, logs and\n   version only" not in prompts.INITIAL_TASK
    assert "target_service" in prompts.STAGE_OWN_SERVICE and "loose ends" in prompts.STAGE_WRAPUP


def test_third_party_level2_kinds_are_accepted(cfg):
    store.upsert_node(id="svc:pg", type="service", kind="database", name="pg")
    store.upsert_node(id="pg:db:app", type="resource", kind="database", name="app", service="pg")
    store.upsert_node(id="pg:listener:5432", type="entry_point", kind="listener", name="5432", service="pg")
    store.upsert_node(id="pg:conf", type="resource", kind="config_file", name="postgresql.conf", service="pg",
                      details={"includes": ["conf.d/"]})
    assert store.get_node("pg:db:app")["kind"] == "database"


def test_code_copy_syncs_one_at_a_time(cfg, tmp_path):
    """The watcher's first copy and a build start can sync at the same moment; both must succeed."""
    import threading
    from vpsmon import repocopy
    for i in range(300):
        _write(tmp_path / "code", f"pkg/m{i}.py", f"x = {i}\n")
    errors = []

    def go():
        try:
            repocopy.sync_now()
        except Exception as e:      # before the fix: git's index.lock error (exit 128)
            errors.append(e)
    ts = [threading.Thread(target=go) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors and repocopy.head()
