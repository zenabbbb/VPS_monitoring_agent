"""Regression tests for the review findings (S = safety, A = agent side) and the Jev / budget changes."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from vpsmon.readallow import check
from vpsmon.writeflow.effects import analyze


# ---------- S1-S4, S9-S11: read allowlist ----------

@pytest.mark.parametrize("cmd", [
    "cat /etc/sha{dow,}", "cat /srv/app/app.lo{g,}", "cat /x/{a..c}",               # S1 brace expansion
    "sort -o /tmp/out /etc/hosts", "sort -uo /tmp/o /etc/hosts", "sort --output=/tmp/o /etc/hosts",
    "sort --compress-program=sh /etc/hosts", "uniq /etc/hosts /tmp/out", "tree -o /tmp/o /",   # S2 writing tools
    "ls >& /tmp/out", "ls <> /tmp/out", "ls &>> /tmp/o", "ls &> /tmp/o",              # S3 redirects
    "journalctl -F MESSAGE", "journalctl --field=MESSAGE", "journalctl -FMESSAGE",    # S4 log text
    "/usr/../tmp/cat /etc/hostname", "/tmp/cat /etc/hostname",                       # S9 program path
    "ps auxe", "ps eww", "ps -E",                                                    # S10 process environments
    "column /var/log/syslog",                                                        # S11
    "ss -tK", "systemctl status nginx", "sed -n '1e id' /etc/hosts", "sed -i s/a/b/ /etc/hosts",
    "sed -n 1p /var/log/syslog", "sed 1p /etc/hosts", "sed -nf x /etc/hosts",
])
def test_reads_refused(cmd):
    assert not check(cmd)[0], cmd


@pytest.mark.parametrize("cmd", [
    "journalctl -F _SYSTEMD_UNIT", "ps aux", "ps -ef", "ps -eo pid,comm,args", "ss -tlnp",
    "systemctl status nginx -n0 --no-pager", "sed -n '1,120p' /etc/nginx/nginx.conf",
    "systemctl list-timers --all --no-pager | sed -n '1,120p'", "echo ---; crontab -l || true",   # A7
    "sort -u /etc/hosts", "uniq -c /etc/hosts", "/usr/bin/cat /etc/hostname", "ls 2>&1", "ls 2>/dev/null",
    "tree -L 2 /etc/nginx", "sudo docker ps --format '{{.Names}}'", "echo '{a,b}'",
])
def test_reads_allowed(cmd):
    ok, why = check(cmd)
    assert ok, (cmd, why)


# ---------- S5-S9: write check ----------

@pytest.mark.parametrize("cmds", [
    ["cat /etc/shadow >> /opt/x"], ["sudo cp /var/log/syslog /opt/x"], ["cat < /etc/shadow >> /opt/x"],   # S5
    ["grep -q m /opt/app.conf || echo m | sudo tee -a /opt/app.conf"],                                   # S8
    ["/usr/../tmp/sed -i s/a/b/ /opt/x"], ["sudo sed -in s/a/b/ /opt/x"], ["sudo sed -i -f /tmp/s /opt/x"],
    ["sudo sed -i -e '1e id' /opt/x"], ["sudo sed -i --expression='s/a/b/w /etc/x' /opt/x"],
    ["echo x <> /opt/x"], ["echo x >& /opt/x"], ["sudo tee -a /opt/x{1,2}"],
])
def test_writes_blocked(cmds):
    assert analyze(cmds).blocked, cmds


def test_hidden_inplace_edits_are_reported():          # S6, S7: the edited file must show up as written
    assert "/opt/x" in analyze(["sudo sed -ni s/a/b/p /opt/x"]).write_targets
    e = analyze(["sudo sed -i --expression=s/a/b/ /opt/a /opt/b"])
    assert not e.blocked and set(e.write_targets) == {"/opt/a", "/opt/b"}
    e = analyze(["sudo sed -ne 's/a/b/p' -i /opt/c"])
    assert e.write_targets == ["/opt/c"]


@pytest.mark.parametrize("cmds", [
    ["sudo sed -i 's/a/b/' /etc/nginx/nginx.conf", "sudo nginx -t"], ["sudo sed -ri 's/a+/b/' /opt/x"],
    ["sudo sed -i -e 's/a/b/' -e 's/c/d/' /opt/x"], ["sudo tee -a /opt/x <<'EOF'\nlog = on\nEOF"],
    ["sudo mkdir -p /opt/d && echo x | sudo tee -a /opt/d/f"],
])
def test_writes_allowed(cmds):
    e = analyze(cmds)
    assert not e.blocked, e.blocked


# ---------- S12: docker env masking on every docker command ----------

def test_docker_env_masked_everywhere():
    from vpsmon.ssh import _mask_docker_inspect
    out = _mask_docker_inspect('[{"Config":{"Env":["DB_PASSWORD=hunter2"]}}]')
    assert "hunter2" not in out
    out = _mask_docker_inspect('{"Env":["API_KEY=abc123"]}\n{"Env":["X=1"]}')
    assert "abc123" not in out


# ---------- S13, S14 and pipefail: write flow on a local fake server ----------

class FakeServer:
    """Runs commands locally with bash (in a temp root) instead of over SSH."""

    def __init__(self, root):
        self.root = root

    async def run(self, vps, command, timeout=None, raw=False, input=None):
        import subprocess
        cmd = command.replace("sudo -n ", "").replace("sudo ", "")
        p = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
        return SimpleNamespace(exit_status=p.returncode, stdout=p.stdout, stderr=p.stderr,
                               text=lambda limit=4000: f"[exit {p.returncode}]\n{p.stdout}{p.stderr}"[:limit])


@pytest.fixture
def fake(cfg, tmp_path, monkeypatch):
    from vpsmon import ssh
    from vpsmon.writeflow import apply as applymod, jev
    srv = FakeServer(tmp_path)
    monkeypatch.setattr(ssh, "run", srv.run)
    monkeypatch.setattr(applymod, "HEALTH_WAIT_S", 0)

    async def ok(**kw):
        return jev.Verdict(True, {"risky": 0.0, "outside_scope": 0.0})
    monkeypatch.setattr(jev, "check_config_write", ok)
    return tmp_path


@pytest.mark.skipif(not __import__("shutil").which("bwrap"), reason="no bwrap")
async def test_link_onto_existing_path_is_refused_and_not_deleted(fake):
    from vpsmon.writeflow import apply as applymod
    existing = fake / "existing.conf"
    existing.write_text("keep me\n")
    conf = fake / "app.conf"
    conf.write_text("a\n")
    out = await applymod.run_flow(
        vps="vps-1", service="api", purpose="p", explanation="e",
        commands=[f"echo b | sudo tee -a {conf}", f"sudo ln -s {conf} {existing}"],
        test_command=f"cat {conf}", health_check_command=f"test -f {conf}",
        seen={"f:" + str(conf)}, suggestion_id=None)
    assert out.status == "blocked" and "already exists" in out.message
    assert existing.read_text() == "keep me\n" and conf.read_text() == "a\n"


@pytest.mark.skipif(not __import__("shutil").which("bwrap"), reason="no bwrap")
async def test_undo_refuses_when_file_changed_after_apply(fake):
    from vpsmon.writeflow import apply as applymod
    conf = fake / "app.conf"
    conf.write_text("a\n")
    out = await applymod.run_flow(
        vps="vps-1", service="api", purpose="p", explanation="e", commands=[f"echo b | sudo tee -a {conf}"],
        test_command=f"cat {conf}", health_check_command=f"test -f {conf}",
        seen={"f:" + str(conf)}, suggestion_id=None)
    assert out.status == "applied", out.message
    conf.write_text("a\nb\nsomeone else\n")                   # edited by hand after vpsmon's change
    with pytest.raises(ValueError, match="changed after"):
        await applymod.undo(out.change_id)
    assert "someone else" in conf.read_text()


@pytest.mark.skipif(not __import__("shutil").which("bwrap"), reason="no bwrap")
async def test_read_before_write_needs_content_not_just_a_listing(fake):
    from vpsmon.writeflow import apply as applymod
    conf = fake / "app.conf"
    conf.write_text("a\n")
    out = await applymod.run_flow(
        vps="vps-1", service="api", purpose="p", explanation="e", commands=[f"echo b | sudo tee -a {conf}"],
        test_command=f"cat {conf}", health_check_command=f"test -f {conf}",
        seen={"d:" + str(fake)}, suggestion_id=None)                # only the folder was listed
    assert out.status == "blocked" and "was not read" in out.message


def test_seen_paths_record_content_and_listings():                 # A9
    from vpsmon.agent.tools import RunContext, _record_seen
    ctx = RunContext(1, None)
    _record_seen(ctx, "v", "cat /etc/a.conf; grep -q x /etc/b.conf; ls /etc/nginx; sed -n 1,5p /etc/c.conf")
    seen = ctx.seen_paths["v"]
    assert {"f:/etc/a.conf", "f:/etc/c.conf", "d:/etc/nginx"} <= seen
    assert "f:/etc/b.conf" not in seen                              # grep -q shows no content


# ---------- Jev on every read ----------

async def test_reads_jev_only_for_unknown_programs_and_extra_patterns(cfg, monkeypatch):
    """vpsmon's rules decide reads. Jev is asked only for programs they do not know (it may allow them) and for
    commands allowed by the user's extra patterns; never for known reads, never to override a hard refusal."""
    from vpsmon import config, ssh
    from vpsmon.agent import tools
    from vpsmon.writeflow import jev
    ran, asked = [], []

    async def fake_run(vps, command, timeout=None, raw=False, input=None):
        ran.append(command)
        return SimpleNamespace(exit_status=0, stdout="ok", stderr="", text=lambda limit=0: "[exit 0]\nok")
    monkeypatch.setattr(ssh, "run", fake_run)

    async def fake_check(*, vps, command, mode="memory", unknown=None):
        asked.append((command, tuple(unknown or ())))
        return jev.Verdict("delete" not in command, {}, [] if "delete" not in command else ["not read-only"])
    monkeypatch.setattr(jev, "check_read", fake_check)
    ctx = tools.RunContext(1, None)
    # Jev on but no URL: known reads still run; unknown programs cannot be checked
    assert "ok" in await tools.t_ssh_read(ctx, "vps-1", "uptime")
    assert "no URL" in await tools.t_ssh_read(ctx, "vps-1", "pg_lsclusters")
    cfg.jev.url = "http://jev"
    cfg.ssh.extra_read_commands = [r"acme-admin status"]
    config.save(cfg)
    assert "ok" in await tools.t_ssh_read(ctx, "vps-1", "hostname")                       # known: no Jev
    assert "ok" in await tools.t_ssh_read(ctx, "vps-1", "pg_lsclusters")                  # unknown: Jev allows
    r = await tools.t_ssh_read(ctx, "vps-1", "acme-cli delete-all")                       # unknown: Jev refuses
    assert r.startswith("REFUSED by Jev") and "do not know acme-cli" in r
    assert "ok" in await tools.t_ssh_read(ctx, "vps-1", "acme-admin status")              # extra pattern: Jev asked
    for hard in ("cat /etc/shadow", "rm -rf /tmp/x", "curl http://x", "ps auxe", "python3 -c 1", "awk 1 /etc/hosts"):
        assert (await tools.t_ssh_read(ctx, "vps-1", hard)).startswith("REFUSED: "), hard   # never reaches Jev
    await tools.t_ssh_read(ctx, "vps-1", "pg_lsclusters")                                 # same command: reused
    assert asked == [("pg_lsclusters", ("pg_lsclusters",)), ("acme-cli delete-all", ("acme-cli",)),
                     ("acme-admin status", ())]
    assert ran == ["uptime", "hostname", "pg_lsclusters", "acme-admin status", "pg_lsclusters"]
    # the setting to have Jev check every read
    cfg.jev.check_all_reads = True
    config.save(cfg)
    await tools.t_ssh_read(ctx, "vps-1", "df -h")
    assert asked[-1] == ("df -h", ())
    # Jev off: unknown programs are refused by code, known reads run
    cfg.jev.enabled = False
    config.save(cfg)
    assert (await tools.t_ssh_read(tools.RunContext(2, None), "vps-1", "pg_lsclusters")).startswith("REFUSED: ")


async def test_write_jev_does_not_see_the_explanation(cfg, monkeypatch):
    from vpsmon.writeflow import jev
    seen = {}

    async def fake_ask(state, questions, timeout=None):
        seen["state"], seen["q"] = state, questions
        return {"risk": {"probabilities": {"safe_config_change": 1.0}}, "outside": {"noul": 0.0}}
    monkeypatch.setattr(jev, "ask", fake_ask)
    v = await jev.check_config_write(vps="v", service="s", commands=["echo x | sudo tee -a /f"], test_command="t",
                                     health_check_command="h", effects_plain=["writes file /f"], diff="+x")
    assert v.passed and "matches" not in seen["q"] and "explanation" not in seen["state"].lower()


# ---------- A1: never two server changes at once ----------

async def test_server_changes_run_one_at_a_time(cfg, monkeypatch):
    from vpsmon import suggestions
    from vpsmon.writeflow import apply as applymod
    cfg.access_mode = "read_write"
    from vpsmon import config
    config.save(cfg)
    active, peak = 0, 0

    async def slow_flow(**kw):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.05)
        active -= 1
        return applymod.Outcome("blocked", "x")
    monkeypatch.setattr(applymod, "run_flow", slow_flow)
    args = dict(run_id=None, vps="vps-1", service="s", title="t", reason="r", commands=["true"], explanation="e",
                test_command="true", health_check_command="true", seen=set())
    await asyncio.gather(*(suggestions.suggest_config(**args) for _ in range(3)))
    assert peak == 1


# ---------- A3, A8: graph ----------

def test_service_by_name_or_id_and_fields_kept(cfg):
    from vpsmon.agent import tools
    from vpsmon.graph import store
    store.upsert_node(id="svc:backend", type="service", kind="backend", name="FastAPI backend")
    n = store.upsert_node(id="b:route:x", type="entry_point", kind="backend_route", name="GET /x", service="backend")
    assert n["service"] == "FastAPI backend"                         # resolved from the id suffix
    store.upsert_node(id="b:route:y", type="entry_point", kind="backend_route", name="GET /y", service="svc:backend")
    ctx = tools.RunContext(1, None)
    asyncio.run(tools.t_graph_upsert_node(ctx, id="b:route:x", type="entry_point", kind="backend_route",
                                          name="GET /x", service="backend", summary="lists x", details={"m": "GET"}))
    asyncio.run(tools.t_graph_upsert_node(ctx, id="b:route:x", type="entry_point", kind="backend_route",
                                          name="GET /x (renamed)"))
    n = store.get_node("b:route:x")
    assert n["summary"] == "lists x" and n["details"] == {"m": "GET"} and n["name"] == "GET /x (renamed)"


# ---------- budget: cached input at 10% ----------

def test_cached_tokens_count_at_ten_percent(cfg):
    from vpsmon import db
    from vpsmon.agent.runner import Runner
    rid = db.execute("INSERT INTO runs(kind,status,token_budget,started_at) VALUES('initial','running',1000000,'x')")
    used = Runner()._add_tokens(rid, SimpleNamespace(prompt_tokens=100_000, completion_tokens=2_000, cached_tokens=90_000))
    assert used == 10_000 + 9_000 + 2_000
    r = db.one("SELECT tokens_raw, tokens_cached FROM runs WHERE id=?", (rid,))
    assert r["tokens_raw"] == 102_000 and r["tokens_cached"] == 90_000


def test_glob_keeps_leading_dots(cfg, tmp_path):                  # A11
    from vpsmon import repocopy
    from vpsmon.agent import tools
    (tmp_path / "code" / ".eslintrc.json").write_text("{}")
    repocopy.sync_now()
    assert ".eslintrc.json" in asyncio.run(tools.t_glob(tools.RunContext(1, None), ".eslintrc*"))


async def test_jev_off_reads_use_code_checks_only(cfg, monkeypatch):
    from vpsmon import config, ssh
    from vpsmon.agent import tools
    from vpsmon.writeflow import jev
    cfg.jev.enabled = False
    config.save(cfg)

    async def fake_run(vps, command, timeout=None, raw=False, input=None):
        return SimpleNamespace(exit_status=0, stdout="ok", stderr="", text=lambda limit=0: "[exit 0]\nok")

    async def never(**kw):
        raise AssertionError("Jev must not be called when it is off")
    monkeypatch.setattr(ssh, "run", fake_run)
    monkeypatch.setattr(jev, "check_read", never)
    ctx = tools.RunContext(1, None)
    assert "ok" in await tools.t_ssh_read(ctx, "vps-1", "uptime")
    assert (await tools.t_ssh_read(ctx, "vps-1", "cat /etc/shadow")).startswith("REFUSED")   # code check still on


@pytest.mark.skipif(not __import__("shutil").which("bwrap"), reason="no bwrap")
async def test_jev_off_changes_still_get_code_checks(fake, cfg, monkeypatch):
    from vpsmon import config
    from vpsmon.writeflow import apply as applymod, jev
    cfg.jev.enabled = False
    config.save(cfg)

    async def never(**kw):
        raise AssertionError("Jev must not be called when it is off")
    monkeypatch.setattr(jev, "check_config_write", never)
    conf = fake / "app.conf"
    conf.write_text("a\n")
    out = await applymod.run_flow(vps="vps-1", service="api", purpose="p", explanation="e",
                                  commands=[f"echo b | sudo tee -a {conf}"], test_command=f"cat {conf}",
                                  health_check_command=f"test -f {conf}", seen={"f:" + str(conf)}, suggestion_id=None)
    assert out.status == "applied" and out.jev.get("skipped")
    out = await applymod.run_flow(vps="vps-1", service="api", purpose="p", explanation="e",
                                  commands=[f"sudo rm {conf}"], test_command=f"cat {conf}",
                                  health_check_command=f"test -f {conf}", seen={"f:" + str(conf)}, suggestion_id=None)
    assert out.status == "blocked"                               # hard blocks still apply


@pytest.mark.parametrize("cmd,ok", [
    ("ps -eo pid,user,comm,args --sort=comm | head -50", True), ("ps -o user,pid -p 1", True), ("ps aux", True),
    ("ps auxe", False), ("ps axe", False), ("iptables -L -n", True), ("iptables -S", True), ("iptables -nL INPUT", True),
    ("iptables -F", False), ("iptables -A INPUT -j ACCEPT", False), ("iptables -L -D INPUT 1", False),
    ("openssl x509 -in /etc/ssl/certs/app.crt -noout -dates", True), ("openssl version", True),
    ("openssl x509 -in /etc/ssl/private/k.pem -noout -text", False), ("openssl x509 -in /etc/ssl/certs/a.crt -out /tmp/x", False),
    ("openssl rsa -in /etc/ssl/private/k.pem", False), ("cat /home/deploy/.bash_history", False),
    ("cat /root/.psql_history", False), ("cat /home/u/.git-credentials", False),
])
def test_review_round2_code_rules(cmd, ok):
    assert check(cmd)[0] == ok, (cmd, check(cmd))


async def test_read_note_asks_both_harm_questions(cfg, monkeypatch):
    from vpsmon.writeflow import jev
    got = {}

    async def fake_ask(state, questions, timeout=None):
        got["q"], got["state"] = questions, state
        return {"read_only": {"noul": 0.97}, "harmful": {"noul": 0.1}, "harmful_specific": {"noul": 0.7}}
    monkeypatch.setattr(jev, "ask", fake_ask)
    v = await jev.check_read(vps="v", command="cat /etc/hosts")
    assert set(got["q"]) == {"read_only", "harmful", "harmful_specific"} and "masks" in got["state"]
    assert not v.passed                                   # the spelled-out question alone (0.7) is enough to block
