"""Home folders readable only where the app lives; read-only redis-cli INFO / CONFIG GET; the claims check."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from vpsmon import appfolders, config, db, ssh
from vpsmon.agent import prompts, stages, tools
from vpsmon.readallow import classify

AF = ("/home/deploy/app", "/home/user")


@pytest.mark.parametrize("cmd", ["ls /home", "ls -la /home/bob", "cat /home/deploy/app/config.yml",
                                 "cat /home/deploy/app/*.py", "cat /home/user/dump.rdb", "head -n 5 /etc/hosts",
                                 "grep -n x /home/deploy/app/settings.py"])
def test_home_reads_allowed(cmd):
    assert classify(cmd, app_folders=AF).ok, cmd


@pytest.mark.parametrize("cmd", ["cat /home/bob/notes.txt", "grep -r x /home", "cat /home/*/x", "cat ~/x",
                                 "cat /home/deploy/app/../../bob/x", "head /home/deploy/secret-list.csv",
                                 "cat /home/deploy/app/.env"])
def test_home_reads_refused(cmd):
    d = classify(cmd, app_folders=AF)
    assert d.status == "refused", (cmd, d)


def test_home_refusal_is_hard_and_explains():
    d = classify("cat /home/bob/x", app_folders=())
    assert d.status == "refused" and "app folder" in d.reason and "settings" in d.reason


@pytest.mark.parametrize("cmd", ["redis-cli INFO", "redis-cli -p 6379 INFO server", "redis-cli -h 127.0.0.1 INFO memory",
                                 "redis-cli CONFIG GET protected-mode", "redis-cli CONFIG GET bind port",
                                 "redis-cli --version", "sudo redis-cli INFO persistence"])
def test_redis_reads_allowed(cmd):
    assert classify(cmd).status == "allowed", cmd


@pytest.mark.parametrize("cmd", ["redis-cli CONFIG GET requirepass", "redis-cli CONFIG GET masterauth",
                                 "redis-cli CONFIG GET '*'", "redis-cli KEYS '*'", "redis-cli GET session:1",
                                 "redis-cli -a pw INFO", "redis-cli --scan", "redis-cli --bigkeys", "redis-cli MONITOR",
                                 "redis-cli CONFIG SET protected-mode no", "redis-cli FLUSHALL", "redis-cli -r 100 INFO",
                                 "redis-cli --stat", "redis-cli ACL LIST", "redis-cli -n 2 LLEN default", "redis-cli"])
def test_redis_dangerous_refused(cmd):
    assert classify(cmd).status == "refused", cmd


def test_parse_detection_output():
    out = "\n".join(["redis-server|/home/user", "sh|/home/monitor", "bash|/home/monitor", "gunicorn|/var/app",
                     "node|/home/deploy/app", "x|/home", "y|/home/../etc", "directory=/home/deploy/worker",
                     "directory = /var/pretix", "WorkingDirectory=-/home/svc/api", "WorkingDirectory=/"])
    assert appfolders.parse(out) == ["/home/deploy/app", "/home/deploy/worker", "/home/svc/api", "/home/user"]


def test_app_folder_setting_validation(cfg):
    v = config.VPS(name="a", ip="1.2.3.4", user="u", app_folders=["/home/deploy/app/", " "])
    assert v.app_folders == ["/home/deploy/app"]
    for bad in (["/etc"], ["/home/*/app"], ["/home/a/../b"], ["~/app"], ["relative/app"]):
        with pytest.raises(ValueError):
            config.VPS(name="a", ip="1.2.3.4", user="u", app_folders=bad)


async def test_ssh_read_uses_detected_and_configured_folders(cfg, monkeypatch):
    cfg.jev.enabled = False
    cfg.vps[0].app_folders = ["/home/extra/site"]
    config.save(cfg)
    appfolders.clear()
    ran = []

    async def fake_run(vps, command, timeout=None, raw=False, input=None):
        ran.append(command)
        if "ss -tlnpH" in command:
            return SimpleNamespace(exit_status=0, stdout="redis-server|/home/user\nsh|/home/monitor\n", stderr="")
        return SimpleNamespace(exit_status=0, stdout="ok", stderr="", text=lambda limit=0: "[exit 0]\nok")
    monkeypatch.setattr(ssh, "run", fake_run)
    ctx = tools.RunContext(1, None)
    assert "ok" in await tools.t_ssh_read(ctx, "vps-1", "uptime")
    assert len(ran) == 1                                                     # no /home: no detection call
    assert "ok" in await tools.t_ssh_read(ctx, "vps-1", "cat /home/user/dump.rdb")          # detected
    assert "ok" in await tools.t_ssh_read(ctx, "vps-1", "cat /home/extra/site/app.ini")      # configured
    r = await tools.t_ssh_read(ctx, "vps-1", "cat /home/monitor/x")          # the SSH session's own home: not an app
    assert r.startswith("REFUSED") and "app folder" in r
    assert sum("ss -tlnpH" in c for c in ran) == 1                           # cached


def test_claims_rules_and_wrapup_gets_summaries(cfg):
    assert "any security claim" in prompts.SYSTEM and "redis-cli CONFIG GET" in prompts.SYSTEM
    assert "For \"open\" or \"unprotected\", check the program's other protections" in prompts.SYSTEM
    assert "Check your claims" in prompts.STAGE_WRAPUP and "Check your claims" in prompts.INITIAL_TASK
    db.execute("INSERT INTO summaries(scope, content, updated_at) VALUES('redis', 'REDIS-SUMMARY-TEXT', ?)", (db.now(),))
    st = stages.new_state()
    st["list"] = [{"kind": "wrapup", "status": "running", "allowance": 100, "start_tokens": 0}]
    assert "REDIS-SUMMARY-TEXT" in stages.task_for(st, 1000)
