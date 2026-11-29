"""Regression tests for the issues found in the live stress test (FIXES.md)."""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from vpsmon.readallow import check

HAS_BWRAP = __import__("shutil").which("bwrap") is not None
ROOT = Path(__file__).resolve().parents[1]


class FakeServer:
    """Runs commands locally with bash instead of over SSH."""

    async def run(self, vps, command, timeout=None, raw=False, input=None):
        cmd = command.replace("sudo -n ", "").replace("sudo ", "")
        p = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
        return SimpleNamespace(exit_status=p.returncode, stdout=p.stdout, stderr=p.stderr,
                               text=lambda limit=4000: f"[exit {p.returncode}]\n{p.stdout}{p.stderr}"[:limit])


@pytest.fixture
def server(cfg, tmp_path, monkeypatch):
    from vpsmon import ssh
    from vpsmon.writeflow import apply as applymod, jev
    monkeypatch.setattr(ssh, "run", FakeServer().run)
    monkeypatch.setattr(applymod, "HEALTH_WAIT_S", 0)
    monkeypatch.setattr(applymod, "BACKUP_ROOT", str(tmp_path / "backups"))

    async def ok(**kw):
        return jev.Verdict(True, {"risky": 0.0, "outside_scope": 0.0})
    monkeypatch.setattr(jev, "check_config_write", ok)
    return tmp_path


def _flow(conf, **kw):
    from vpsmon.writeflow import apply as applymod
    return applymod.run_flow(vps="vps-1", service="api", purpose="p", explanation="e",
                             commands=[f"echo new | sudo tee -a {conf}"], test_command=f"cat {conf}",
                             health_check_command=f"test -f {conf}", seen={"f:" + str(conf)}, suggestion_id=None, **kw)


# ---------- 1. sandbox under systemd ----------

def test_service_unit_does_not_block_bwrap_proc():
    unit = (ROOT / "deploy" / "vpsmon.service").read_text()
    assert "ProtectKernelTunables=yes" not in unit
    assert "LITELLM_LOCAL_MODEL_COST_MAP=True" in unit
    assert "systemd-run" in (ROOT / "deploy" / "install.sh").read_text()


def test_sandbox_self_test_reports_real_breakage(monkeypatch):
    from vpsmon import sandbox
    if HAS_BWRAP:
        assert sandbox.self_test() == (True, "ok")
    monkeypatch.setattr(sandbox, "_base_args", lambda: ["bwrap", "--no-such-option"])
    monkeypatch.setattr(sandbox, "available", lambda: True)
    ok, msg = sandbox.self_test()
    assert not ok and "cannot start" in msg


# ---------- 2 + 10j. a change is recorded before it runs; interrupted changes can be restored ----------

@pytest.mark.skipif(not HAS_BWRAP, reason="no bwrap")
async def test_change_row_exists_while_applying_and_backups_go_to_backup_dir(server, monkeypatch):
    from vpsmon import db
    from vpsmon.writeflow import apply as applymod
    conf = server / "app.conf"
    conf.write_text("old\n")
    seen_status = []
    real_sleep = asyncio.sleep

    async def spy_sleep(s):
        r = db.one("SELECT status, backups FROM changes ORDER BY id DESC LIMIT 1")
        seen_status.append((r["status"], json.loads(r["backups"])))
        await real_sleep(0)
    monkeypatch.setattr(applymod.asyncio, "sleep", spy_sleep)
    out = await _flow(conf)
    assert out.status == "applied"
    status, info = seen_status[0]                       # during the health wait
    assert status == "applying" and info["step"] == "health wait"
    bak = info["backups"][str(conf)]
    assert bak.startswith(str(server / "backups")) and Path(bak).read_text() == "old\n"   # not next to the file
    assert not list(server.glob("app.conf.vpsmon-bak*"))
    assert db.one("SELECT COUNT(*) n FROM changes")["n"] == 1                               # one row, updated


@pytest.mark.skipif(not HAS_BWRAP, reason="no bwrap")
async def test_hard_crash_mid_change_is_interrupted_and_restorable(server, monkeypatch):
    from vpsmon import db
    from vpsmon.writeflow import apply as applymod
    conf = server / "app.conf"
    conf.write_text("old\n")

    async def crash(s):
        raise KeyboardInterrupt("process killed")     # nothing in run_flow catches this: like a kill -9
    monkeypatch.setattr(applymod.asyncio, "sleep", crash)
    with pytest.raises(KeyboardInterrupt):
        await _flow(conf)
    assert conf.read_text() == "old\nnew\n"           # the edit is live on the server
    row = db.one("SELECT id, status FROM changes")
    assert row["status"] == "applying"
    assert applymod.recover_interrupted() == [row["id"]]      # service start
    assert db.one("SELECT status FROM changes")["status"] == "interrupted"
    await applymod.restore_interrupted(row["id"])
    assert conf.read_text() == "old\n"
    assert db.one("SELECT status FROM changes")["status"] == "restored"


@pytest.mark.skipif(not HAS_BWRAP, reason="no bwrap")
async def test_shutdown_mid_change_restores_by_itself(server, monkeypatch):
    from vpsmon import db
    from vpsmon.writeflow import apply as applymod
    conf = server / "app.conf"
    conf.write_text("old\n")
    real_sleep = asyncio.sleep

    async def long_wait(s):
        if s == applymod.HEALTH_WAIT_S:
            await real_sleep(30)
        await real_sleep(0)
    monkeypatch.setattr(applymod.asyncio, "sleep", long_wait)
    task = asyncio.create_task(_flow(conf))
    for _ in range(200):
        await real_sleep(0.01)
        r = db.one("SELECT backups FROM changes")
        if r and json.loads(r["backups"]).get("step") == "health wait":
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert conf.read_text() == "old\n"
    assert db.one("SELECT status FROM changes")["status"] == "restored"


# ---------- 3. a queued update survives a pause ----------

async def test_queued_update_survives_pause_and_runs_after_finish(cfg, monkeypatch):
    from vpsmon import db, repocopy
    from vpsmon.agent import runner as runner_mod
    r = runner_mod.Runner()
    started = []

    async def fake_start(kind):
        if db.one("SELECT id FROM runs WHERE status IN ('running','paused')"):
            raise RuntimeError("a run is already running or paused; continue or stop it first")
        started.append(kind)
        return {}
    monkeypatch.setattr(r, "start", fake_start)
    db.kv_set("graph.commit", "aaa")
    monkeypatch.setattr(repocopy, "head", lambda: "bbb")
    rid = db.execute("INSERT INTO runs(kind,status,token_budget,started_at) VALUES('initial','paused',1,'x')")
    db.kv_set("graph.pending_update", "1")
    r._maybe_pending()                       # a run is paused: do nothing, keep the flag
    await asyncio.sleep(0)
    assert started == [] and db.kv_get("graph.pending_update") == "1"
    db.execute("UPDATE runs SET status='done' WHERE id=?", (rid,))
    r._maybe_pending()
    await asyncio.sleep(0.01)
    assert started == ["update"] and db.kv_get("graph.pending_update") == "0"


async def test_graph_behind_head_starts_update_but_not_after_failure(cfg, monkeypatch):
    from vpsmon import db, repocopy
    from vpsmon.agent import runner as runner_mod
    r = runner_mod.Runner()
    started = []

    async def fake_start(kind):
        started.append(kind)
    monkeypatch.setattr(r, "start", fake_start)
    db.kv_set("graph.commit", "aaa")
    monkeypatch.setattr(repocopy, "head", lambda: "bbb")      # code moved during the build, flag never set
    db.execute("INSERT INTO runs(kind,status,token_budget,started_at) VALUES('update','failed',1,'x')")
    r._maybe_pending()
    await asyncio.sleep(0.01)
    assert started == []                                        # no loop after a failed run
    db.execute("INSERT INTO runs(kind,status,token_budget,started_at) VALUES('initial','done',1,'x')")
    r._maybe_pending()
    await asyncio.sleep(0.01)
    assert started == ["update"]


# ---------- 5. secrets passed as command arguments ----------

REDIS_INSPECT = json.dumps([{"Id": "abc", "Path": "docker-entrypoint.sh", "Args": ["redis-server", "--requirepass", "RedisPassw0rd_zz9"],
    "Config": {"Cmd": ["redis-server", "--requirepass", "RedisPassw0rd_zz9"], "Env": ["REDIS_PASSWORD=RedisPassw0rd_zz9"],
               "Entrypoint": ["docker-entrypoint.sh"], "Labels": {"com.example.api-token": "tok_123", "maintainer": "ops"},
               "Healthcheck": {"Test": ["CMD", "redis-cli", "-a", "RedisPassw0rd_zz9", "--auth=RedisPassw0rd_zz9", "ping"]}}}])


def test_docker_inspect_masks_argument_secrets():
    from vpsmon.ssh import _mask_docker_inspect
    out = _mask_docker_inspect(REDIS_INSPECT)
    assert "RedisPassw0rd_zz9" not in out and "tok_123" not in out and '"ops"' in out
    lines = "\n".join(json.dumps(x) for x in json.loads(REDIS_INSPECT))       # docker ... --format '{{json .}}'
    assert "RedisPassw0rd_zz9" not in _mask_docker_inspect(lines)


@pytest.mark.parametrize("line,secret", [
    ("root 1 0.0 redis-server *:6379 --requirepass RedisPassw0rd_zz9", "RedisPassw0rd_zz9"),
    ("app 2 python worker.py --password=hunter2 --port 8000", "hunter2"),
    ("app 3 mysql -u root -pS3cretPW shop", "S3cretPW"),
    ("ExecStart=/usr/bin/app --api-key abcdef123 --workers 4", "abcdef123"),
    ("app 4 redis-cli -h db -a Sup3rS3cret ping", "Sup3rS3cret"),
    ("app 5 /usr/bin/tool --client-secret xyz789 --verbose", "xyz789"),
])
def test_ps_and_execstart_lines_mask_argument_secrets(line, secret):
    from vpsmon.secretfilter import mask
    assert secret not in mask(line)


def test_harmless_flags_are_kept():
    from vpsmon.secretfilter import mask
    assert mask("--port 5432 -p 8080 nginx -T --workers 4") == "--port 5432 -p 8080 nginx -T --workers 4"


# ---------- 6. one summary per service, whatever name the agent uses ----------

def test_summary_alias_resolves_to_service_name(cfg):
    from vpsmon import db
    from vpsmon.agent import tools
    from vpsmon.graph import store
    store.upsert_node(id="svc:healthchecks", type="service", kind="backend", name="Healthchecks Django app")
    ctx = tools.RunContext(1, None)
    for scope in ("healthchecks", "svc:healthchecks", "Healthchecks Django app"):
        assert "saved" in asyncio.run(tools.t_write_summary(ctx, scope, f"summary via {scope}"))
    rows = db.query("SELECT scope, content FROM summaries")
    assert rows == [{"scope": "Healthchecks Django app", "content": "summary via Healthchecks Django app"}]
    assert ctx.summarized == {"Healthchecks Django app"}


def test_alias_rows_are_merged_and_renames_move_the_summary(cfg):
    from vpsmon import db
    from vpsmon.graph import store
    store.upsert_node(id="svc:hc", type="service", kind="backend", name="HC app")
    db.execute("INSERT INTO summaries VALUES('HC app','old','2026-01-01T00:00:00+00:00')")
    db.execute("INSERT INTO summaries VALUES('hc','new','2026-02-01T00:00:00+00:00')")
    assert store.merge_alias_summaries() == 1
    assert db.query("SELECT scope, content FROM summaries") == [{"scope": "HC app", "content": "new"}]
    store.upsert_node(id="svc:hc", type="service", kind="backend", name="Healthchecks")
    assert db.query("SELECT scope FROM summaries") == [{"scope": "Healthchecks"}]


# ---------- 7. read commands the agent and config tests need ----------

@pytest.mark.parametrize("cmd", [
    "supervisorctl status", "supervisorctl status hc-sendalerts", "caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile",
    "caddy adapt --config /etc/caddy/Caddyfile --pretty", "apachectl configtest", "apache2ctl -t",
    "haproxy -c -f /etc/haproxy/haproxy.cfg", "sshd -t", "promtool check config /etc/prometheus/prometheus.yml",
    "named-checkconf", "nginx -t"])
def test_config_tests_allowed(cmd):
    assert check(cmd)[0], check(cmd)


@pytest.mark.parametrize("cmd", [
    "supervisorctl tail hc-sendalerts", "supervisorctl restart all", "caddy run", "caddy reload --config /etc/caddy/Caddyfile",
    "caddy validate --config /var/log/x", "haproxy -f /etc/haproxy/haproxy.cfg", "apachectl restart", "sshd -D",
    "promtool check rules x", "postfix check"])
def test_config_tests_refused(cmd):
    assert not check(cmd)[0]


# ---------- 8. a full build asks for every service's summary, and marks missing ones ----------

async def test_full_build_nudges_for_missing_summaries_then_marks_incomplete(cfg, tmp_path, monkeypatch):
    from test_review import SVC, SVC2, ScriptedLLM, _wait, _write
    from vpsmon.agent import runner as runner_mod
    from vpsmon.graph import store
    _write(tmp_path / "code", "api/main.py", "x = 1\n")
    monkeypatch.setattr(runner_mod.llm, "context_window", lambda: 100000)
    seen = []
    llm = ScriptedLLM([[SVC, SVC2], [("write_summary", {"scope": "api", "content": "API"})], None,
                       [("write_summary", {"scope": "svc:db", "content": "DB"})], None])
    real = llm.complete

    async def spy(messages, tools=None, **kw):
        seen.append(messages[-1].get("content") if messages[-1].get("role") == "user" else "")
        return await real(messages, tools, **kw)
    monkeypatch.setattr(runner_mod.llm, "complete", spy)
    r = runner_mod.Runner()
    run = await _wait((await r.start("initial"))["id"])
    assert run["status"] == "done"
    assert any("No summary yet for: db" in (x or "") for x in seen)       # nudged once
    assert not store.service_node("db")["incomplete"] and not store.service_node("api")["incomplete"]


async def test_full_build_marks_services_still_missing_a_summary(cfg, tmp_path, monkeypatch):
    from test_review import SVC, SVC2, ScriptedLLM, _wait, _write
    from vpsmon.agent import runner as runner_mod
    from vpsmon.graph import store
    _write(tmp_path / "code", "api/main.py", "x = 1\n")
    monkeypatch.setattr(runner_mod.llm, "context_window", lambda: 100000)
    llm = ScriptedLLM([[SVC, SVC2], [("write_summary", {"scope": "api", "content": "API"})], None, None, None])
    monkeypatch.setattr(runner_mod.llm, "complete", llm.complete)
    run = await _wait((await runner_mod.Runner().start("initial"))["id"])
    assert run["status"] == "done"
    assert store.service_node("db")["incomplete"] and not store.service_node("api")["incomplete"]


# ---------- 10. small issues ----------

def test_search_treats_wildcards_literally(cfg):
    from vpsmon.graph import store
    store.upsert_node(id="host:a_b", type="host", kind="vps", name="a_b")
    store.upsert_node(id="host:axb", type="host", kind="vps", name="axb")
    assert [n["id"] for n in store.search("_")] == ["host:a_b"]
    assert store.search("%") == []


def test_login_lockout_after_five_failures(cfg):
    from vpsmon import auth
    auth._fails.clear()
    for _ in range(5):
        assert not auth.login_blocked("bob", "1.2.3.4")
        auth.login_failed("bob", "1.2.3.4")
    assert auth.login_blocked("bob", "1.2.3.4") > 0
    assert auth.login_blocked("bob", "9.9.9.9") > 0        # per username
    assert auth.login_blocked("alice", "1.2.3.4") > 0      # per IP
    auth._fails.clear()


def test_api_small_fixes(cfg, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from vpsmon import auth, db, main
    auth.create_user("admin", "correct-horse-1")
    c = TestClient(main.api)
    assert c.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-1"}).status_code == 200
    assert c.delete("/api/users/999").status_code == 404                                   # a
    assert c.post("/api/users/999/password", json={"password": "another-pass-1"}).status_code == 404
    other = TestClient(main.api)
    other.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-1"})
    uid = db.one("SELECT id FROM users WHERE username='admin'")["id"]
    assert c.post(f"/api/users/{uid}/password", json={"password": "another-pass-1"}).status_code == 200
    assert c.get("/api/auth/me").status_code == 200 and other.get("/api/auth/me").status_code == 401   # b
    r = c.put("/api/settings/secrets", json={"ssh_keys": {"no-such-vps": "KEY"}})
    assert r.status_code == 422                                                            # f
    assert c.post("/api/setup/test-codebase", json={"path": "/srv/does-not-exist"}).json()["ok"] is False   # e
    assert c.post("/api/setup/test-codebase", json={"path": str(tmp_path)}).json()["ok"] is True


async def test_full_build_removes_nodes_it_did_not_confirm(cfg, tmp_path, monkeypatch):
    from test_review import SVC, ScriptedLLM, _wait, _write
    from vpsmon import db
    from vpsmon.agent import runner as runner_mod
    from vpsmon.graph import store
    _write(tmp_path / "code", "api/main.py", "x = 1\n")
    monkeypatch.setattr(runner_mod.llm, "context_window", lambda: 100000)
    store.upsert_node(id="svc:old", type="service", kind="backend", name="old service")      # from an older graph
    db.execute("INSERT INTO summaries VALUES('old service','x','2026-01-01')")
    llm = ScriptedLLM([[SVC], [("write_summary", {"scope": "api", "content": "API"})], None])
    monkeypatch.setattr(runner_mod.llm, "complete", llm.complete)
    run = await _wait((await runner_mod.Runner().start("initial"))["id"])
    assert run["status"] == "done"
    assert store.get_node("svc:old") is None and store.get_node("svc:api") is not None
    assert [r["scope"] for r in db.query("SELECT scope FROM summaries")] == ["api"]


async def test_full_build_that_confirms_nothing_removes_nothing(cfg, tmp_path, monkeypatch):
    from test_review import ScriptedLLM, _wait, _write
    from vpsmon.agent import runner as runner_mod
    from vpsmon.graph import store
    _write(tmp_path / "code", "api/main.py", "x = 1\n")
    monkeypatch.setattr(runner_mod.llm, "context_window", lambda: 100000)
    store.upsert_node(id="svc:old", type="service", kind="backend", name="old service")
    monkeypatch.setattr(runner_mod.llm, "complete", ScriptedLLM([None, None, None]).complete)
    await _wait((await runner_mod.Runner().start("initial"))["id"])
    assert store.get_node("svc:old") is not None


# ---------- check run (gpt-5.5, 24 calls, nothing saved): save reminder ----------

async def test_agent_gets_a_save_reminder_after_n_calls_without_saving(cfg, tmp_path, monkeypatch):
    from test_review import ScriptedLLM, _wait, _write
    from vpsmon import config
    from vpsmon.agent import runner as runner_mod
    _write(tmp_path / "code", "api/main.py", "x = 1\n")
    cfg.agent.save_reminder_calls = 3
    config.save(cfg)
    monkeypatch.setattr(runner_mod.llm, "context_window", lambda: 100000)
    read = ("list_dir", {"path": "."})
    llm = ScriptedLLM([[read], [read], [read], [read], None])
    seen = []
    real = llm.complete

    async def spy(messages, tools=None, **kw):
        seen.append(messages[-1].get("content") or "")
        return await real(messages, tools, **kw)
    monkeypatch.setattr(runner_mod.llm, "complete", spy)
    await _wait((await runner_mod.Runner().start("initial"))["id"])
    reminders = [x for x in seen if "calls without saving anything" in x]
    assert len(reminders) == 1 and "calls without saving anything" in seen[3]     # after the 3rd call, once


def test_version_checks_by_full_path_and_date_formats():
    for c, want in [("/srv/app/.venv/bin/python --version", True), ("/usr/lib/postgresql/16/bin/postgres --version", True),
                    ("/usr/lib/postgresql/*/bin/postgres --version", False), ("/srv/app/.venv/bin/python -c 1", False),
                    ("/tmp/../bin/sh --version", False), ("date '+%Z %z'", True), ("date -s 2020-01-01", False)]:
        assert check(c)[0] == want, c
