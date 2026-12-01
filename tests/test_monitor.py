"""Monitoring agent: the investigation loop (scripted model), queue, Alertmanager intake, feedback, API and MCP."""
from __future__ import annotations

import asyncio
import json

import pytest

from vpsmon import db, ssh
from vpsmon.graph import store
from vpsmon.llm import Reply
from vpsmon.monitor import intake, prompts
from vpsmon.monitor import runner as inv
from vpsmon.monitor import tools as mtools
from vpsmon.writeflow import jev

REPORT = {"verdict": "root_cause", "confidence": 0.9, "title": "DB pool exhausted",
          "summary": "The pool is too small.", "services": ["api"], "recommendation": "Raise pool_size in api/db.py.",
          "evidence": [{"ref": "E1", "kind": "log",
                        "detail": "QueuePool limit reached password=hunter2secret", "supports": "pool is full"}],
          "no_playbook_reason": "a test"}


@pytest.fixture(autouse=True)
def _no_real_ssh(monkeypatch):
    """The start snapshot reads the servers: answer it without a network (tests that need more replace ssh.run)."""
    async def fake_run(vps, command, timeout=None, raw=False, **kw):
        return ssh.Result(0, "0 UTC +0000\n" if command.startswith("date") else "ok\n", "")
    monkeypatch.setattr(ssh, "run", fake_run)


class Model:
    """Each step: a list of (tool, args) calls, a str (text reply, no tools), or an Exception to raise."""

    def __init__(self, steps, tokens=100):
        self.steps, self.tokens, self.calls, self.seen = list(steps), tokens, 0, []

    async def complete(self, messages, tools=None, max_tokens=16000, **kw):
        self.seen.append({"messages": [dict(m) for m in messages], "tools": [t["function"]["name"] for t in tools or []],
                          "kw": kw})
        if tools is None:
            return Reply({"role": "assistant", "content": "SUMMARY"}, 10, 10)
        self.calls += 1
        step = self.steps.pop(0) if self.steps else "nothing more"
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            return Reply({"role": "assistant", "content": step}, self.tokens, 0)
        if callable(step):
            step = step()
        calls = [{"id": f"c{self.calls}_{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
                 for i, (n, a) in enumerate(step)]
        return Reply({"role": "assistant", "content": "", "tool_calls": calls}, self.tokens, 0)


@pytest.fixture
async def mon(cfg, monkeypatch):
    cfg.jev.enabled = False
    from vpsmon import config
    config.save(cfg)
    monkeypatch.setattr(inv.llm, "context_window", lambda model=None: 100_000)
    inv.manager.tasks.clear()

    def use(model):
        monkeypatch.setattr(inv.llm, "complete", model.complete)
        return model
    yield use
    for t in list(inv.manager.tasks.values()):
        t.cancel()
        try:
            await t
        except BaseException:
            pass


async def _done(iid, t=10):
    for _ in range(int(t / 0.02)):
        r = inv.get(iid)
        if r["status"] not in ("queued", "running"):
            await asyncio.sleep(0.05)      # let the after-hook run
            return inv.get(iid)
        await asyncio.sleep(0.02)
    raise AssertionError(f"investigation {iid} did not finish: {inv.get(iid)}")


def _alerts(group, *names, status="firing", fp_prefix="fp"):
    return {"groupKey": group, "alerts": [
        {"status": status, "labels": {"alertname": n, "instance": "vps-1:9100", "token": "x"},
         "annotations": {"summary": f"{n} on vps-1 api_key=sk-abcdefghijklmnopqrstuvwxyz123456"},
         "startsAt": "2026-11-27T10:00:00Z", "endsAt": "0001-01-01T00:00:00Z", "fingerprint": f"{fp_prefix}-{n}"}
        for n in names]}


# ---------- the loop ----------

async def test_manual_investigation_full_report(mon, monkeypatch, cfg):
    store.upsert_node(id="svc:api", type="service", kind="backend", name="api")
    ran = []

    async def fake_run(vps, command, timeout=None, raw=False, **kw):
        ran.append(command)
        return ssh.Result(0, "ERROR QueuePool limit reached\n", "")
    monkeypatch.setattr(ssh, "run", fake_run)
    m = mon(Model([
        [("graph_query", {"action": "service_map", "service": "api"}),
         ("ssh_read", {"vps": "vps-1", "command": "tail -n 50 /var/log/api.log"})],
        [("ssh_read", {"vps": "vps-1", "command": "cat /etc/shadow"}),
         ("cheatsheet_write", {"title": "Pool errors", "body": "grep QueuePool in /var/log/api.log",
                               "services": ["api"]})],
        [("submit_report", REPORT)],
    ]))
    r = inv.manager.create(trigger="manual", question="why 500s on /items?")
    r = await _done(r["id"])
    assert r["status"] == "done", r
    assert r["verdict"] == "root_cause" and r["confidence"] == 0.9
    assert "hunter2secret" not in json.dumps(r)                       # evidence masked
    assert r["recommendation"].startswith("Raise pool_size")
    assert "tail -n 50 /var/log/api.log" in ran and not any("shadow" in c for c in ran)   # /etc/shadow never ran
    assert "uptime" in ran and "free -m" in ran                       # the start snapshot
    assert r["evidence"][0]["checked"] and r["evidence"][0]["source"] == "ssh vps-1: uptime"
    assert {(x["kind"], x["id"]) for x in r["memory_used"]} >= {("service", "svc:api")}
    assert r["tokens_used"] == 300
    notes = db.query("SELECT * FROM cheatsheet")
    assert len(notes) == 1 and notes[0]["investigation_id"] == r["id"]
    ev = inv.events(r["id"])
    assert any(e["type"] == "tool_result" and "REFUSED" in e["content"]["result"] for e in ev)
    # the task names the question, the system prompt has the memory and budget
    first = m.seen[0]["messages"]
    assert "why 500s on /items?" in first[1]["content"] and "Level" in first[0]["content"]
    assert "submit_report" in m.seen[0]["tools"] and "suggest_config_change" not in m.seen[0]["tools"]


async def test_tools_are_read_only():
    names = {d["function"]["name"] for d in mtools.definitions(True)}
    assert not names & {"suggest_config_change", "suggest_code_change", "write_summary"}
    ctx = mtools.InvContext(0, None)
    out, err = await mtools.call(ctx, "suggest_config_change", "{}")
    assert err and "read-only" in out


async def test_monitor_reads_logs_memory_agent_does_not(cfg, monkeypatch):
    from vpsmon import config
    from vpsmon.agent import tools as base
    cfg.jev.url = "http://jev.test"
    config.save(cfg)
    calls = []

    async def fake_check(*, vps, command, mode="memory", unknown=None):
        calls.append(mode)
        return jev.Verdict(True, {})
    monkeypatch.setattr(jev, "check_read", fake_check)

    async def fake_run(vps, command, timeout=None, raw=False, **kw):
        return ssh.Result(0, "line\n", "")
    monkeypatch.setattr(ssh, "run", fake_run)
    cmd = "journalctl -u nginx --since -1h -n 200 --no-pager"
    assert "REFUSED" in await base.t_ssh_read(base.RunContext(1, None), "vps-1", cmd)
    assert "line" in await base.t_ssh_read(mtools.InvContext(0, None), "vps-1", cmd)
    assert calls == []                                    # a known read: vpsmon's rules decide, Jev is not asked
    await base.t_ssh_read(mtools.InvContext(0, None), "vps-1", "pg_lsclusters")
    assert calls == ["monitor"]                           # an unknown program: Jev decides, with the monitor note
    for bad in ("cat /etc/shadow", "cat /srv/app/.env", "tail -f /var/log/syslog", "cat /root/.bash_history",
                "cat /proc/1/environ"):
        assert (await base.t_ssh_read(mtools.InvContext(0, None), "vps-1", bad)).startswith("REFUSED"), bad


async def test_budget_forces_report_then_auto_report(mon, cfg):
    m = mon(Model([[("cheatsheet_search", {})], [("cheatsheet_search", {})], "I give up"], tokens=400))
    r = inv.manager.create(trigger="manual", question="q", max_tokens=1000)
    r = await _done(r["id"])
    assert r["status"] == "done" and r["verdict"] == "insufficient_evidence"
    assert m.seen[-1]["tools"] == ["submit_report"]                       # last call could only submit
    assert any(x.get("content") == prompts.FINAL_REQUEST for x in m.seen[-1]["messages"])
    assert r["tokens_used"] <= 1200


async def test_budget_final_call_can_submit(mon):
    m = mon(Model([[("cheatsheet_search", {})], [("submit_report", {**REPORT, "verdict": "likely_cause"})]],
                  tokens=600))
    r = await _done(inv.manager.create(trigger="manual", question="q", max_tokens=1000)["id"])
    assert r["verdict"] == "likely_cause" and m.seen[-1]["tools"] == ["submit_report"]


async def test_nudges_then_auto_report(mon):
    m = mon(Model(["hmm", "still thinking", "the db is slow"]))
    r = await _done(inv.manager.create(trigger="manual", question="q")["id"])
    assert r["verdict"] == "insufficient_evidence" and "the db is slow" in r["summary"]
    assert m.calls == 3


async def test_model_error_fails_then_retry(mon):
    mon(Model([RuntimeError("quota exceeded")]))
    r = await _done(inv.manager.create(trigger="manual", question="q", max_tokens=5000)["id"])
    assert r["status"] == "failed" and "quota exceeded" in r["error"]
    mon(Model([[("submit_report", REPORT)]]))
    new = inv.manager.retry(r["id"])
    assert new["id"] != r["id"] and new["question"] == "q" and new["token_budget"] == 5000
    assert (await _done(new["id"]))["status"] == "done"


async def test_stop_and_recover(mon):
    gate = asyncio.Event()

    class Slow(Model):
        async def complete(self, *a, **k):
            await gate.wait()
            return await super().complete(*a, **k)
    mon(Slow([]))
    r = inv.manager.create(trigger="manual", question="q")
    await asyncio.sleep(0.05)
    assert inv.get(r["id"])["status"] == "running"
    r = await inv.manager.stop(r["id"])
    assert r["status"] == "stopped"
    iid = db.execute("INSERT INTO investigations(title, trigger, status, token_budget, created_at) "
                     "VALUES('x','manual','running',10,?)", (db.now(),))
    inv.manager.recover()
    assert inv.get(iid)["status"] == "failed" and "restarted" in inv.get(iid)["error"]


async def test_compacts_when_context_fills(mon, monkeypatch, cfg):
    monkeypatch.setattr(inv.llm, "context_window", lambda model=None: 200)
    m = Model([[("cheatsheet_search", {})], [("submit_report", REPORT)]], tokens=180)
    mon(m)
    r = await _done(inv.manager.create(trigger="manual", question="q")["id"])
    assert r["status"] == "done"
    assert any(e["type"] == "compaction" for e in inv.events(r["id"]))


# ---------- Alertmanager ----------

async def test_alert_token(cfg):
    assert not intake.token_ok("Bearer x") and not intake.token_set()
    tok = intake.new_token()
    assert intake.token_ok(f"Bearer {tok}") and not intake.token_ok(f"Bearer {tok}x") and not intake.token_ok(None)
    tok2 = intake.new_token()
    assert not intake.token_ok(f"Bearer {tok}") and intake.token_ok(f"Bearer {tok2}")


async def test_alert_grouping_and_leftovers(mon):
    gate, reached = asyncio.Event(), asyncio.Event()
    seen_new = []

    class Gated(Model):
        async def complete(self, messages, tools=None, **k):
            if self.calls == 1:
                reached.set()                  # the agent is working (after its start snapshot)
                await gate.wait()
            if "new alerts arrived" in json.dumps(messages):
                seen_new.append(True)
            return await super().complete(messages, tools, **k)
    mon(Gated([[("list_alerts", {})], [("cheatsheet_search", {})], [("submit_report", REPORT)],
               [("submit_report", {**REPORT, "title": "disk"})]]))
    a = intake.receive(_alerts("g1", "HighLatency", "Errors5xx"))
    assert a["new_alerts"] == 2 and a["investigation_id"]
    first = a["investigation_id"]
    await asyncio.wait_for(reached.wait(), 10)
    # same group joins the running investigation; a duplicate is not stored twice
    b = intake.receive(_alerts("g1", "HighLatency", "SlowDB"))
    assert b["new_alerts"] == 1 and b["investigation_id"] == first
    # another group waits (only one investigation at a time by default)
    c = intake.receive(_alerts("g2", "DiskFull"))
    assert c["new_alerts"] == 1 and c["investigation_id"] is None
    gate.set()
    r = await _done(first)
    assert r["alert_count"] == 3 and seen_new                      # the agent was told about DiskFull
    assert "sk-abcdefghijklmnop" not in json.dumps(r["alerts"])    # masked
    # the leftover got its own investigation when the first ended
    rows = inv.list_()
    assert len(rows) == 2 and rows[0]["trigger"] == "alertmanager"
    assert [a["name"] for a in (await _done(rows[0]["id"]))["alerts"]] == ["DiskFull"]
    # resolved updates the stored alert
    d = intake.receive(_alerts("g2", "DiskFull", status="resolved"))
    assert d["resolved"] == 1
    assert db.one("SELECT status FROM alerts WHERE name='DiskFull'")["status"] == "resolved"


async def test_agent_attaches_waiting_alert(mon):
    gate = asyncio.Event()

    class Gated(Model):
        async def complete(self, messages, tools=None, **k):
            if self.calls == 1:
                await gate.wait()
            return await super().complete(messages, tools, **k)
    ids = {}
    mon(Gated([[("list_alerts", {})], lambda: [("attach_alert", {"alert_ids": [ids["disk"]]})],
               [("submit_report", REPORT)]]))
    first = intake.receive(_alerts("g1", "HighLatency"))["investigation_id"]
    await asyncio.sleep(0.05)
    intake.receive(_alerts("g2", "DiskFull"))
    ids["disk"] = db.one("SELECT id FROM alerts WHERE name='DiskFull'")["id"]
    gate.set()
    r = await _done(first)
    assert r["alert_count"] == 2
    await asyncio.sleep(0.05)
    assert len(inv.list_()) == 1                                    # nothing left over


async def test_parallel_setting(mon, cfg):
    from vpsmon import config
    cfg.monitor.max_parallel = 2
    config.save(cfg)
    gate = asyncio.Event()

    class Gated(Model):
        async def complete(self, *a, **k):
            await gate.wait()
            return await super().complete(*a, **k)
    mon(Gated([[("submit_report", REPORT)]] * 3))
    ids = [inv.manager.create(trigger="manual", question=f"q{i}")["id"] for i in range(3)]
    await asyncio.sleep(0.05)
    assert [inv.get(i)["status"] for i in ids] == ["running", "running", "queued"]
    gate.set()
    for i in ids:
        assert (await _done(i))["status"] == "done"


async def test_monitor_model_setting(mon, cfg):
    from vpsmon import config, secrets_store
    cfg.monitor.model = "anthropic/claude-x"
    config.save(cfg)
    secrets_store.set_many({"monitor_llm_api_key": "k-monitor"})
    m = mon(Model([[("submit_report", REPORT)]]))
    await _done(inv.manager.create(trigger="manual", question="q")["id"])
    assert m.seen[0]["kw"]["model"] == "anthropic/claude-x" and m.seen[0]["kw"]["api_key"] == "k-monitor"


# ---------- feedback ----------

async def test_feedback_flags_memory(mon):
    store.upsert_node(id="svc:api", type="service", kind="backend", name="api")
    nid = db.execute("INSERT INTO cheatsheet(title, body, created_at, updated_at) VALUES('t','b',?,?)",
                     (db.now(), db.now()))
    mon(Model([[("graph_query", {"action": "node", "id": "svc:api"}), ("cheatsheet_search", {})],
               [("submit_report", REPORT)]]))
    r = await _done(inv.manager.create(trigger="manual", question="q")["id"])
    kinds = {(m["kind"], m["id"]) for m in r["memory_used"]}
    assert ("node", "svc:api") in kinds and ("cheatsheet", str(nid)) in kinds
    r = intake.feedback(r["id"], True, "wrong service", ["svc:api", str(nid), "not-used"])
    assert r["feedback"]["wrong"] and set(r["feedback"]["wrong_entries"]) == {"svc:api", str(nid)}
    assert store.get_node("svc:api")["flagged"]
    assert db.one("SELECT flagged FROM cheatsheet WHERE id=?", (nid,))["flagged"] == 1


# ---------- API and MCP ----------

@pytest.fixture
def client(cfg, monkeypatch):
    from fastapi.testclient import TestClient
    from vpsmon import auth, config
    from vpsmon.main import app
    cfg.jev.enabled = False
    config.save(cfg)
    monkeypatch.setattr(inv.llm, "context_window", lambda model=None: 100_000)
    monkeypatch.setattr(inv.llm, "complete", Model([[("submit_report", REPORT)]] * 5).complete)
    auth.create_user("admin", "correct-horse-1")
    with TestClient(app) as c:
        yield c


def _wait_sync(client, iid):
    import time
    for _ in range(200):
        r = client.get(f"/api/investigations/{iid}").json()
        if r["status"] not in ("queued", "running"):
            return r
        time.sleep(0.02)
    raise AssertionError(r)


def test_api_and_mcp(client):
    for p in ("/api/investigations", "/api/cheatsheet", "/api/alertmanager/info"):
        assert client.get(p).status_code == 401
    assert client.post("/api/alertmanager", json=_alerts("g", "X")).status_code == 401
    client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-1"})
    assert client.get("/api/alertmanager/info").json() == {"url": "/api/alertmanager", "token_set": False}
    tok = client.post("/api/alertmanager/token").json()["token"]
    assert client.get("/api/alertmanager/info").json()["token_set"]
    assert client.post("/api/investigations", json={"question": " "}).status_code == 422
    assert client.post("/api/investigations", json={"question": "q", "max_tokens": 0}).status_code == 422
    r = client.post("/api/investigations", json={"question": "why slow?", "max_tokens": 5000}).json()
    assert r["token_budget"] == 5000
    r = _wait_sync(client, r["id"])
    assert r["status"] == "done" and r["evidence"]
    assert client.get(f"/api/investigations/{r['id']}/events").json()
    assert client.get("/api/investigations/999").status_code == 404
    fb = client.post(f"/api/investigations/{r['id']}/feedback", json={"wrong": True, "comment": "no"}).json()
    assert fb["feedback"]["comment"] == "no"
    new = client.post(f"/api/investigations/{r['id']}/retry").json()
    assert new["id"] != r["id"]
    _wait_sync(client, new["id"])
    # Alertmanager with the token, from outside (no login cookie needed)
    client.cookies.clear()
    assert client.post("/api/alertmanager", headers={"Authorization": f"Bearer {tok}"}, content=b"[]").status_code == 400
    a = client.post("/api/alertmanager", headers={"Authorization": f"Bearer {tok}"}, json=_alerts("g", "X")).json()
    assert a["new_alerts"] == 1
    client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-1"})
    assert _wait_sync(client, a["investigation_id"])["alert_count"] == 1
    assert [x["trigger"] for x in client.get("/api/investigations?trigger=alertmanager").json()] == ["alertmanager"]
    # cheatsheet
    nid = db.execute("INSERT INTO cheatsheet(title, body, flagged, created_at, updated_at) VALUES('t','b',1,?,?)",
                     (db.now(), db.now()))
    n = client.put(f"/api/cheatsheet/{nid}", json={"title": "T", "body": "B", "services": ["api"]}).json()
    assert n["title"] == "T" and n["flagged"] is False and n["services"] == ["api"]
    assert client.delete(f"/api/cheatsheet/{nid}").json() == {"ok": True}
    assert client.delete(f"/api/cheatsheet/{nid}").status_code == 404
    # settings: monitor block and secret
    s = client.get("/api/settings").json()
    assert s["config"]["monitor"]["max_parallel"] == 1 and s["secrets_set"]["monitor_llm_api_key"] is False
    client.put("/api/settings/secrets", json={"monitor_llm_api_key": "k"})
    assert client.get("/api/settings").json()["secrets_set"]["monitor_llm_api_key"]
    s["config"]["monitor"]["max_parallel"] = 0
    assert client.put("/api/settings", json={"config": s["config"]}).status_code == 422

    # MCP (same client: the MCP session manager runs once per process)
    tok = client.post("/api/mcp-tokens", json={"name": "a"}).json()["token"]
    h = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {tok}"}

    def call(name, args):
        r = client.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                 "params": {"name": name, "arguments": args}})
        return r.json()["result"]["content"][0]["text"]
    out = call("start_investigation", {"question": "why slow?"})
    iid = int(out.split("#")[1].split()[0])
    _wait_sync(client, iid)
    assert "DB pool exhausted" in call("list_reports", {}) and "Root cause found" in call("list_reports", {})
    rep = call("get_report", {"id": iid})
    assert "Raise pool_size" in rep and "hunter2secret" not in rep
    assert call("give_feedback", {"id": iid, "wrong": True, "comment": "x"}) == "Feedback saved."
    assert call("get_report", {"id": 999}) == "No such investigation."


def test_recursive_secret_hunt_refused():
    from vpsmon.readallow import check
    for c in ("grep -r password /srv/app", "grep -R -e API_KEY /opt/app", "grep -rni token /srv",
              "grep -rn 'PRIVATE KEY' /srv", "egrep -r secret /opt"):
        assert not check(c, allow_logs=True)[0], c
    for c in ("grep -rn proxy_pass /etc/nginx", "grep -rn auth_basic /etc/nginx", "grep password /etc/nginx/nginx.conf",
              "grep -rn upstream /etc/nginx"):
        assert check(c, allow_logs=True)[0], c
