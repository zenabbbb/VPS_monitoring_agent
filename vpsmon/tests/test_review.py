"""Tests added during review: tool path rules, watcher, Jev failure handling, agent run loop
(budget pause/resume, incomplete marking, compaction, nudges), update task, write flow with a local fake server,
and API/MCP auth gates."""
from __future__ import annotations

import asyncio
import json
import shlex
import subprocess
from types import SimpleNamespace

import pytest

from vpsmon import config, db, paths, repocopy, ssh
from vpsmon.agent import runner as runner_mod
from vpsmon.agent import tools
from vpsmon.graph import store
from vpsmon.writeflow import apply as applymod
from vpsmon.writeflow import jev


# ---------- code-copy tools ----------

def _write(code, rel, text):
    p = code / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


async def test_tools_block_git_prefixed_paths(cfg, tmp_path):
    """Decision: any path starting with '.git' (.git, .github, .gitignore, ...) stays off limits to the agent."""
    code = tmp_path / "code"
    _write(code, ".github/workflows/ci.yml", "name: ci\n")
    _write(code, ".gitignore", "dist/\n")
    _write(code, "api/main.py", "x = 1\n")
    repocopy.sync_now()
    ctx = tools.RunContext(1, repocopy.head())
    assert "x = 1" in await tools.t_read_file(ctx, "api/main.py")
    for bad in (".git/config", ".github/workflows/ci.yml", ".gitignore", "../etc/passwd", "api/../../x", ".git"):
        res, err = await tools.call(ctx, "read_file", json.dumps({"path": bad}))
        assert err, (bad, res)


async def test_tools_grep_glob_git(cfg, tmp_path):
    code = tmp_path / "code"
    _write(code, "api/main.py", "def get_orders():\n    pass\n")
    _write(code, "web/app.js", "fetch('/orders')\n")
    first = repocopy.sync_now()
    ctx = tools.RunContext(1, first)
    assert "api/main.py:1" in await tools.t_grep(ctx, "def get_", glob="*.py")
    assert "web/app.js" not in await tools.t_grep(ctx, "orders", glob="*.py")
    assert await tools.t_glob(ctx, "**/*.js") == "web/app.js"
    _write(code, "api/main.py", "def get_orders():\n    return []\n")
    repocopy.sync_now()
    d = await tools.t_git_diff(ctx, first)
    assert "+    return []" in d
    assert (await tools.t_git_diff(ctx, "--output=/tmp/x")).startswith("ERROR")


async def test_tool_errors_are_flagged(cfg):
    ctx = tools.RunContext(1, None)
    assert (await tools.call(ctx, "nope", "{}"))[1]
    assert (await tools.call(ctx, "read_file", "not json"))[1]
    assert (await tools.call(ctx, "read_file", json.dumps({"wrong": 1})))[1]
    res, err = await tools.call(ctx, "ssh_read", json.dumps({"vps": "vps-1", "command": "cat /var/log/syslog"}))
    assert err and res.startswith("REFUSED")
    res, err = await tools.call(ctx, "ssh_read", json.dumps({"vps": "nope", "command": "uptime"}))
    assert err and "unknown server" in res


async def test_write_summary_rules(cfg):
    ctx = tools.RunContext(1, None)
    assert (await tools.t_write_summary(ctx, "ghost", "x")).startswith("ERROR")
    store.upsert_node(id="svc:api", type="service", kind="backend", name="api")
    store.set_incomplete("api", True)
    assert "saved" in await tools.t_write_summary(ctx, "api", "password = hunter2abc\nOrders API")
    row = db.one("SELECT content FROM summaries WHERE scope='api'")
    assert "hunter2abc" not in row["content"]
    assert store.service_node("api")["incomplete"] in (0, False)
    big = "x" * (cfg.agent.system_md_max_chars + 1)
    assert (await tools.t_write_summary(ctx, "system", big)).startswith("ERROR")
    await tools.t_write_summary(ctx, "system", "One server.")
    assert (paths.memory_dir() / "system.md").read_text() == "One server.\n"


# ---------- watcher ----------

async def test_watcher_sees_change_right_after_start(cfg, tmp_path, monkeypatch):
    """A file changed between the start-up sync and the first scan must still be committed."""
    code = tmp_path / "code"
    _write(code, "a.py", "1\n")
    commits = []

    async def on_commit(before, after):
        commits.append(after)

    w = repocopy.Watcher(on_commit)
    monkeypatch.setattr(repocopy, "SCAN_INTERVAL_S", 0)
    cfg.repo.quiet_minutes = 0
    await w.startup()                   # start-up catch-up (as in loop())
    _write(code, "a.py", "2\n")         # change before the first scan
    await w._tick()
    await w._tick()
    assert len(commits) == 2, "the change after start-up was never committed"


async def test_watcher_waits_for_quiet(cfg, tmp_path):
    code = tmp_path / "code"
    _write(code, "a.py", "1\n")
    commits = []

    async def on_commit(before, after):
        commits.append(after)

    w = repocopy.Watcher(on_commit)
    await w.startup()
    await w._tick()
    _write(code, "a.py", "22\n")
    await w._tick()                       # change seen, quiet period (5 min) not over
    assert len(commits) == 1 and w.pending_since


# ---------- Jev ----------

_OKNOUL = {"type": "noul", "noul": 0.0}
_FULL = {"probabilities": {"read_only": 0.5, "safe_config_change": 0.5}}
@pytest.mark.parametrize("answers", [
    {}, {"outside": {"noul": "x"}, "risk": _FULL}, {"outside": {"type": "noul"}, "risk": _FULL},
    {"outside": _OKNOUL, "risk": {"probabilities": {}}},                                  # empty -> not "safe"
    {"outside": {"noul": 1.5}, "risk": _FULL},                                            # out of range
    {"outside": _OKNOUL, "risk": {"probabilities": {"read_only": 0.3}}},                  # partial
    {"read_only": {"noul": "x"}, "harmful": _OKNOUL}, {"read_only": {"noul": 0.99}},      # bad read answers
])
async def test_jev_bad_answers_fail_closed(cfg, monkeypatch, answers):
    async def fake_ask(state, questions, timeout=None):
        return answers
    monkeypatch.setattr(jev, "ask", fake_ask)
    v = await jev.check_config_write(vps="vps-1", service="api", commands=["x"], test_command="t",
                                     health_check_command="h", effects_plain=[], diff="d")
    assert not v.passed and v.reasons
    v = await jev.check_read(vps="vps-1", command="ls")
    assert not v.passed and v.reasons
    v = await jev.check_code_patch(service="api", purpose="p", patch="d")
    assert not v.passed and v.reasons


async def test_jev_unreachable_blocks_code_patch(cfg, tmp_path):
    code = tmp_path / "code"
    _write(code, "api/main.py", "def f():\n    return 1\n")
    repocopy.sync_now()
    from vpsmon import suggestions
    edits = [{"file": "api/main.py", "old_text": "def f():\n", "new_text": "def f():\n    print('f')\n"}]
    out = await suggestions.suggest_code(run_id=None, service="api", title="t", reason="r", edits=edits)
    assert "BLOCKED" in out
    s = suggestions.list_()[0]
    assert s["status"] == "blocked"
    assert not (paths.patches_dir() / f"{s['id']}.patch").exists()
    bad = await suggestions.suggest_code(run_id=None, service="api", title="t", reason="r",
                                         edits=[{"file": "api/main.py", "old_text": "nope", "new_text": "x"}])
    assert bad.startswith("ERROR")


async def test_revise_attempt_limit(cfg, monkeypatch):
    from vpsmon import suggestions
    cfg.vps[0].name = "vps-1"
    out = await suggestions.suggest_config(run_id=None, vps="vps-1", service="api", title="t", reason="r",
                                           commands=["sudo rm -rf /etc/x"], explanation="e", test_command="true",
                                           health_check_command="true", seen=set())
    sid = suggestions.list_()[0]["id"]
    assert "BLOCKED" in out
    for _ in range(cfg.jev.max_attempts - 1):
        assert "BLOCKED" in await suggestions.suggest_config(
            run_id=None, vps="vps-1", service="api", title="t", reason="r", commands=["sudo rm /etc/x"],
            explanation="e", test_command="true", health_check_command="true", seen=set(), revises=sid)
    out = await suggestions.suggest_config(run_id=None, vps="vps-1", service="api", title="t", reason="r",
                                           commands=["sudo rm /etc/x"], explanation="e", test_command="true",
                                           health_check_command="true", seen=set(), revises=sid)
    assert out.startswith("ERROR") and "attempts" in out


# ---------- write flow against a fake local server ----------

@pytest.fixture
def local_server(cfg, tmp_path, monkeypatch):
    """ssh.run executes on this machine, so the real write flow (backup, edit, test, restore) can be checked."""
    async def run(vps, command, timeout=None, raw=False, **kw):
        cmd = command.replace("sudo -n ", "")
        p = await asyncio.create_subprocess_shell(cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                  executable="/bin/bash")
        out, err = await p.communicate()
        return ssh.Result(p.returncode, out.decode(), err.decode())
    monkeypatch.setattr(ssh, "run", run)
    monkeypatch.setattr(applymod, "HEALTH_WAIT_S", 0)
    calls = []

    async def fake_jev(**kw):
        calls.append(kw)
        return jev.Verdict(True, {"risky": 0.0, "outside_scope": 0.0})
    monkeypatch.setattr(jev, "check_config_write", fake_jev)
    conf = tmp_path / "srv" / "app.conf"
    conf.parent.mkdir()
    conf.write_text("listen = 8000\n")
    return SimpleNamespace(conf=conf, jev_calls=calls)


def _flow(conf, test=None, health=None, seen=None, commands=None):
    return applymod.run_flow(
        vps="vps-1", service="api", purpose="p", explanation="append a log line",
        commands=commands or [f"echo 'log_x = on' | sudo tee -a {conf}"], test_command=test or f"test -f {conf}",
        health_check_command=health or f"test -f {conf}", seen={"f:" + str(conf)} if seen is None else seen, suggestion_id=None)


@pytest.mark.skipif(not __import__("vpsmon.sandbox", fromlist=["x"]).available(), reason="no bwrap")
async def test_flow_applies_and_undoes(local_server):
    conf = local_server.conf
    out = await _flow(conf, test=f"grep -q log_x {conf}")
    assert out.status == "applied", out.message
    assert "+log_x = on" in out.diff and conf.read_text() == "listen = 8000\nlog_x = on\n"
    assert local_server.jev_calls and "+log_x = on" in local_server.jev_calls[0]["diff"]
    ch = await applymod.undo(out.change_id)
    assert ch["status"] == "undone" and conf.read_text() == "listen = 8000\n"
    with pytest.raises(ValueError):
        await applymod.undo(out.change_id)


@pytest.mark.skipif(not __import__("vpsmon.sandbox", fromlist=["x"]).available(), reason="no bwrap")
@pytest.mark.parametrize("which", ["test", "health"])
async def test_flow_restores_on_failure(local_server, which):
    conf = local_server.conf
    bad = f"grep -q nothing-here {conf}"
    out = await _flow(conf, test=bad if which == "test" else None, health=bad if which == "health" else None)
    assert out.status == "restored", out.message
    assert conf.read_text() == "listen = 8000\n"
    assert db.one("SELECT status FROM changes WHERE id=?", (out.change_id,))["status"] == "restored"


@pytest.mark.skipif(not __import__("vpsmon.sandbox", fromlist=["x"]).available(), reason="no bwrap")
async def test_flow_requires_read_first_and_never_runs_blocked(local_server):
    conf = local_server.conf
    out = await _flow(conf, seen=set())
    assert out.status == "blocked" and "was not read" in out.message
    out = await _flow(conf, commands=[f"sudo rm {conf}"])
    assert out.status == "blocked" and conf.exists()
    assert not local_server.jev_calls  # hard blocks never reach Jev
    out = await _flow(conf, test=f"cat {conf} > /tmp/x")
    assert out.status == "blocked"
    assert conf.read_text() == "listen = 8000\n"


async def test_read_only_mode_never_runs(cfg, monkeypatch):
    from vpsmon import suggestions
    async def boom(*a, **k):
        raise AssertionError("ssh must not be used in read-only mode")
    monkeypatch.setattr(ssh, "run", boom)
    out = await suggestions.suggest_config(run_id=None, vps="vps-1", service="api", title="t", reason="r",
                                           commands=["echo 'a = 1' | sudo tee -a /etc/app.conf"], explanation="e",
                                           test_command="true", health_check_command="true", seen=set())
    assert "never applied" in out
    assert suggestions.list_()[0]["status"] == "proposed"


# ---------- agent run loop with a scripted LLM ----------

class ScriptedLLM:
    def __init__(self, steps, tokens=100):
        self.steps, self.tokens, self.calls, self.compactions = list(steps), tokens, 0, 0

    async def complete(self, messages, tools=None, max_tokens=8192, **kw):
        from vpsmon.llm import Reply
        if tools is None:
            self.compactions += 1
            return Reply({"role": "assistant", "content": "SUMMARY"}, 10, 10)
        self.calls += 1
        step = self.steps.pop(0) if self.steps else None
        if step is None:
            return Reply({"role": "assistant", "content": "done"}, self.tokens, 0)
        calls = [{"id": f"c{self.calls}_{i}", "type": "function",
                  "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(step)]
        return Reply({"role": "assistant", "content": "", "tool_calls": calls}, self.tokens, 0)


async def _wait(run_id, status_not="running", t=10):
    for _ in range(int(t / 0.02)):
        r = runner_mod.get_run(run_id)
        if r["status"] != status_not:
            return r
        await asyncio.sleep(0.02)
    raise AssertionError("run did not finish")


SVC = ("graph_upsert_node", {"id": "svc:api", "type": "service", "kind": "backend", "name": "api"})
SVC2 = ("graph_upsert_node", {"id": "svc:db", "type": "service", "kind": "database", "name": "db"})


@pytest.fixture
def agent_env(cfg, tmp_path, monkeypatch):
    _write(tmp_path / "code", "api/main.py", "x = 1\n")
    r = runner_mod.Runner()
    monkeypatch.setattr(runner_mod.llm, "context_window", lambda: 1000)
    return r


async def test_run_pauses_at_budget_then_resumes(agent_env, monkeypatch, cfg):
    cfg.limits.memory_max_tokens = 320          # two 150-token calls fit; a third would go over, so it pauses first
    llm = ScriptedLLM([[SVC, SVC2], [("write_summary", {"scope": "api", "content": "API"})], None], tokens=150)
    monkeypatch.setattr(runner_mod.llm, "complete", llm.complete)
    run = await agent_env.start("initial")
    run = await _wait(run["id"])
    assert run["status"] == "paused" and run["pause_reason"] == "token_limit"
    assert store.service_node("db")["incomplete"]          # no summary yet -> marked incomplete
    assert not store.service_node("api")["incomplete"]     # summarized before the pause
    with pytest.raises(RuntimeError):
        await agent_env.start("initial")          # one run at a time
    run = await agent_env.resume(run["id"], 1000)
    run = await _wait(run["id"])
    assert run["status"] == "done", run
    assert db.kv_get("graph.commit") == repocopy.head()
    assert db.one("SELECT state FROM runs WHERE id=?", (run["id"],))["state"] is None


async def test_run_compacts_and_keeps_plan(agent_env, monkeypatch, cfg):
    cfg.limits.memory_max_tokens = 10_000
    plan = ("update_plan", {"items": [{"step": "graph", "status": "in_progress"}]})
    llm = ScriptedLLM([[plan], [SVC], None, [("update_plan", {"items": [{"step": "graph", "status": "done"}]})], None],
                      tokens=900)  # 900 > 0.75 * 1000 -> compaction
    seen = []
    orig = llm.complete

    async def spy(messages, tools=None, **kw):
        seen.append(messages)
        return await orig(messages, tools, **kw)
    monkeypatch.setattr(runner_mod.llm, "complete", spy)
    run = await agent_env.start("initial")
    run = await _wait(run["id"])
    assert run["status"] == "done"
    assert llm.compactions >= 1
    after = [m for m in seen if any("SUMMARY" in str(x.get("content")) for x in m)]
    assert after and "[~] graph" in str(after[0][-1]["content"]) or "[~] graph" in str(after[0])
    # the nudge fired once because the plan still had an open step when the model stopped
    assert any("still has open steps" in str(m.get("content")) for msgs in seen for m in msgs)


async def test_run_failure_and_stop(agent_env, monkeypatch, cfg):
    async def broken(*a, **k):
        raise RuntimeError("LLM down")
    monkeypatch.setattr(runner_mod.llm, "complete", broken)
    run = await agent_env.start("initial")
    run = await _wait(run["id"])
    # a model outage pauses the run (it can be continued later) instead of failing it
    assert run["status"] == "paused" and run["pause_reason"] == "llm_error" and "LLM down" in run["error"]
    await agent_env.stop(run["id"])

    gate = asyncio.Event()

    async def slow(*a, **k):
        await gate.wait()
    monkeypatch.setattr(runner_mod.llm, "complete", slow)
    run = await agent_env.start("initial")
    run = await agent_env.stop(run["id"])
    assert run["status"] == "stopped"


async def test_update_task_lists_renames_and_dependents(agent_env, cfg, tmp_path):
    code = tmp_path / "code"
    _write(code, "api/orders.py", "def get_orders():\n    return [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]\n")
    a = repocopy.sync_now()
    store.upsert_node(id="svc:api", type="service", kind="backend", name="api")
    store.upsert_node(id="api:comp:Orders", type="component", kind="repository", name="Orders", service="api",
                      source_file="api/orders.py")
    store.upsert_node(id="api:route:GET /orders", type="entry_point", kind="backend_route", name="GET /orders",
                      service="api", source_file="api/routes.py")
    store.upsert_edge("api:route:GET /orders", "api:comp:Orders", "passes_through")
    (code / "api/orders.py").rename(code / "api/order_repo.py")
    b = repocopy.sync_now()
    task = runner_mod._update_task(a, b)
    assert "api:comp:Orders" in task, "renamed file's old nodes must be listed"
    assert "api:route:GET /orders" in task, "nodes that depend on changed nodes must be listed"


# ---------- API and MCP gates ----------

@pytest.fixture
def client(cfg):
    from fastapi.testclient import TestClient
    from vpsmon import auth
    from vpsmon.main import app
    auth.create_user("admin", "correct-horse-1")
    with TestClient(app) as c:
        yield c


def test_api_and_mcp_gates(client):
    for path in ("/api/vps", "/api/graph/system", "/api/log-suggestions", "/api/changes", "/api/runs",
                 "/api/settings", "/api/users", "/api/mcp-tokens"):
        assert client.get(path).status_code == 401, path
    assert client.post("/api/changes/1/undo").status_code == 401
    assert client.post("/api/setup", json={"admin": {}, "config": {}}).status_code == 409
    assert client.post("/api/setup/test-ssh", json={"ip": "1", "user": "u", "private_key": "k"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "wrong-password"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-1"}).status_code == 200
    assert client.get("/api/auth/me").json()["username"] == "admin"
    s = client.get("/api/settings").json()
    assert "hunter" not in json.dumps(s)

    # MCP tokens
    plain = client.post("/api/mcp-tokens", json={"name": "a"}).json()["token"]
    power = client.post("/api/mcp-tokens", json={"name": "b", "can_approve_continue": True}).json()["token"]
    h = {"Accept": "application/json, text/event-stream"}

    def call(tok, name, args):
        r = client.post("/mcp", headers={**h, "Authorization": f"Bearer {tok}"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
        return r.json()["result"]["content"][0]["text"]

    assert client.post("/mcp", headers={**h, "Authorization": "Bearer nope"}, json={}).status_code == 401
    assert "REFUSED" in call(plain, "approve_continue", {"run_id": 1, "extra_tokens": 10})
    assert "REFUSED" not in call(power, "approve_continue", {"run_id": 1, "extra_tokens": 10})


@pytest.mark.skipif(not __import__("vpsmon.sandbox", fromlist=["x"]).available(), reason="no bwrap")
async def test_flow_restores_when_ssh_drops_mid_apply(local_server, monkeypatch):
    conf = local_server.conf
    real = ssh.run

    async def flaky(vps, command, timeout=None, raw=False, **kw):
        if "log_x" in command and "tee" in command:
            await real(vps, command, timeout, raw)       # the edit lands, then the connection drops
            raise ConnectionResetError("connection lost")
        return await real(vps, command, timeout, raw)
    monkeypatch.setattr(ssh, "run", flaky)
    out = await _flow(conf)
    assert out.status == "restored", out.message
    assert "connection lost" in out.message
    assert conf.read_text() == "listen = 8000\n"
