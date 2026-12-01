"""Claims about what a program does by default: config suggestions must say where today's behavior was checked
in this run, wrong suggestions can be withdrawn, and the wrap-up checks suggestions as well as summaries."""
from __future__ import annotations

from vpsmon import db, suggestions
from vpsmon.agent import prompts, stages, tools

ARGS = dict(vps="vps-1", service="postgres", title="Enable log_checkpoints", reason="checkpoints are not logged",
            commands=["echo 'log_checkpoints = on' | sudo tee -a /etc/postgresql/16/main/conf.d/x.conf"],
            explanation="adds one line", test_command="true", health_check_command="true")


def test_default_source_must_point_to_something_checked_in_this_run(cfg):
    ctx = tools.RunContext(1, None)
    assert "default_source is required" in tools.default_source_problem(ctx, "")
    why = tools.default_source_problem(ctx, "log_checkpoints defaults to off and is not set in the config")
    assert "does not point to anything you checked" in why and "only means the default applies" in why
    ctx.ran.append("sudo -u postgres psql -tAc 'show log_checkpoints'")
    assert tools.default_source_problem(ctx, "live value: `sudo -u postgres psql -tAc 'show log_checkpoints'` "
                                             "prints on") == ""
    ctx2 = tools.RunContext(2, None)
    ctx2.fetched.add("https://www.postgresql.org/docs/16/runtime-config-logging.html")
    assert tools.default_source_problem(ctx2, "docs say on by default: https://www.postgresql.org/docs/16/"
                                              "runtime-config-logging.html#GUC-LOG-CHECKPOINTS") == ""
    ctx3 = tools.RunContext(3, None)
    ctx3.seen_paths["vps-1"] = {"f:/usr/share/postgresql/16/postgresql.conf.sample"}
    assert tools.default_source_problem(ctx3, "the sample file /usr/share/postgresql/16/postgresql.conf.sample "
                                              "says #log_checkpoints = on") == ""


async def test_config_suggestion_without_a_checked_source_is_refused(cfg):
    ctx = tools.RunContext(1, None)
    r = await tools.t_suggest_config_log(ctx, **ARGS, default_source="it is off by default, not in the config")
    assert r.startswith("ERROR: default_source does not point") and not db.query("SELECT 1 FROM log_suggestions")
    ctx.ran.append("grep -r log_checkpoints /etc/postgresql/16/main")
    r = await tools.t_suggest_config_log(ctx, **ARGS, default_source="ran `grep -r log_checkpoints "
                                         "/etc/postgresql/16/main`: not set")
    assert r.startswith("Suggestion") and "saved" in r
    s = suggestions.get(int(r.split()[1]))
    assert s["default_source"].startswith("ran `grep")


async def test_withdraw(cfg):
    ctx = tools.RunContext(1, None)
    ctx.ran.append("cat /etc/supervisor/conf.d/app.conf")
    r = await tools.t_suggest_config_log(ctx, **ARGS, default_source="cat /etc/supervisor/conf.d/app.conf shows it")
    sid = int(r.split()[1])
    assert (await tools.t_withdraw_suggestion(ctx, sid, "no")).startswith("ERROR")              # needs a reason
    assert await tools.t_withdraw_suggestion(ctx, sid, "PG16 logs checkpoints by default") == f"suggestion {sid} withdrawn"
    s = suggestions.get(sid)
    assert s["status"] == "withdrawn" and "by default" in s["withdraw_reason"]
    assert f"#{sid} " not in suggestions.export_markdown()                                       # not offered
    db.execute("UPDATE log_suggestions SET status='applied' WHERE id=?", (sid,))
    assert "cannot be withdrawn" in suggestions.withdraw(sid, "too late")


async def test_wrapup_task_lists_suggestions_with_their_claims(cfg):
    ctx = tools.RunContext(1, None)
    ctx.ran.append("cat /etc/supervisor/conf.d/app.conf")
    await tools.t_suggest_config_log(ctx, **ARGS, default_source="cat /etc/supervisor/conf.d/app.conf: no maxbytes")
    text = stages.suggestions_text()
    assert "Enable log_checkpoints" in text and "reason: checkpoints are not logged" in text
    assert "checked in: cat /etc/supervisor/conf.d/app.conf" in text
    assert "withdraw_suggestion(id, reason)" in prompts.STAGE_WRAPUP and "log suggestions" in prompts.STAGE_WRAPUP
    assert "tells you nothing about what the" in prompts.SYSTEM and "rotate that file itself" in prompts.SYSTEM
