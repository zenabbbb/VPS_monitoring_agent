"""code_folder decides whether a service is mapped from your code or from its config: its format is checked when
saved, discovery may not finish without a usable one for every service (and at least one service that is yours),
and the result is shown in the run log and the dashboard."""
from __future__ import annotations

from pathlib import Path

import pytest

from vpsmon.agent import runner as runner_mod
from vpsmon.agent import stages, tools
from vpsmon.agent.stages import THIRD_PARTY, is_own, parse_code_folder
from vpsmon.graph import store

from test_stages import API, DB, StageModel, _infos, _wait, answered, node, staged, summary  # noqa: F401


@pytest.fixture
def code(cfg):
    root = Path(cfg.codebase_path)
    for f in ("src/app/main.py", "src/worker/tasks.py", "deploy/run.sh"):
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text("x\n")
    return root


@pytest.mark.parametrize("value,expected", [
    ("src/app", "src/app"),
    ("./src/app/", "src/app"),
    ("src/app, src/worker", "src/app, src/worker"),
    ("src/app/main.py", "src/app"),                         # a file: its folder
    (".", "."),
    ("repo root", "."),
    ("Repository root", "."),
    ("none (third-party)", THIRD_PARTY),
    ("None", THIRD_PARTY),
    ("third-party", THIRD_PARTY),
])
def test_accepted_forms(code, value, expected):
    norm, _, err = parse_code_folder(value)
    assert err == "" and norm == expected


def test_run3_wording_becomes_the_whole_repo_with_a_note(code):
    norm, note, err = parse_code_folder("repo root (code on server at /srv/pretix/src, venv at /var/pretix/venv)")
    assert (norm, err) == (".", "") and note.startswith("(code on server")


def test_absolute_path_inside_the_codebase_becomes_a_repo_path(code):
    assert parse_code_folder(str(code / "src" / "worker"))[0] == "src/worker"
    assert parse_code_folder(str(code))[0] == "."


@pytest.mark.parametrize("value,why", [
    ("/srv/elsewhere/app", "path on the server"),
    ("app code", "not a folder path"),
    ("src/missing", "no folder 'src/missing'"),
    ("../outside", "not a folder path"),
    ("", "empty"),
])
def test_refused_forms(code, value, why):
    norm, _, err = parse_code_folder(value)
    assert norm is None and why in err
    msg = stages.code_folder_error(value)
    assert "top-level folders: deploy, src" in msg and THIRD_PARTY in msg


def test_old_free_text_is_read_leniently(code):
    def own(v):
        return is_own({"details": {"code_folder": v}})
    assert own("repo root (same pretix code at /srv/pretix/src, venv /var/pretix/venv)")   # run 3
    assert own("src/app (Django project; entry point app.wsgi)")                          # run 1 style
    assert own("the API lives in src/app")
    assert not own("none (third-party)") and not own("") and not own("/etc/nginx")
    assert not own("installed from the ubuntu package, config in /etc/nginx")


# ---------- saving a service node ----------

async def _save(ctx, **kw):
    return await tools.t_graph_upsert_node(ctx, **kw)


async def test_saving_a_service_checks_and_cleans_code_folder(code):
    ctx = tools.RunContext(1, None)
    r = await _save(ctx, id="svc:app", type="service", kind="backend", name="app",
                    details={"code_folder": "repo root (code on server at /srv/x)"})
    assert r.startswith("saved")
    d = store.get_node("svc:app")["details"]
    assert d["code_folder"] == "." and d["code_folder_note"].startswith("(code on server")
    r = await _save(ctx, id="svc:w", type="service", kind="worker", name="w", details={"code_folder": "app code"})
    assert r.startswith("ERROR: code_folder \"app code\" cannot be used") and "deploy, src" in r
    assert store.get_node("svc:w") is None                                     # nothing saved


async def test_new_details_keep_the_old_code_folder(code):
    ctx = tools.RunContext(1, None)
    await _save(ctx, id="svc:app", type="service", kind="backend", name="app", details={"code_folder": "src/app"})
    await _save(ctx, id="svc:app", type="service", kind="backend", name="app", details={"logs": ["app.log"]})
    d = store.get_node("svc:app")["details"]
    assert d == {"logs": ["app.log"], "code_folder": "src/app"} and is_own(store.get_node("svc:app"))


async def test_an_old_unusable_value_does_not_block_other_updates(code):
    store.upsert_node(id="svc:old", type="service", kind="backend", name="old",
                      details={"code_folder": "/srv/somewhere/else"})
    r = await _save(tools.RunContext(1, None), id="svc:old", type="service", kind="backend", name="old",
                    summary="new summary")
    assert r.startswith("saved")


# ---------- discovery check and labels ----------

NO_FOLDER = node("svc:api", "service", "backend", "api", details={"version": "1"})


async def test_discovery_must_give_every_service_a_code_folder(staged):
    m = staged(StageModel({
        "discovery": [[NO_FOLDER], "found api", [API], "fixed"],
        "api": [answered("api", done=()), summary("api"), "ok"],
        "wrapup": [summary("system"), "done"],
    }))
    run = await _wait((await runner_mod.Runner().start("initial"))["id"])
    assert run["status"] == "done", run
    texts = [x[3] or "" for x in m.seen if x[0] == "discovery"]
    assert any("Fix code_folder before finishing" in t and "api: no code_folder" in t for t in texts)
    assert any("services to map, one stage each: api (your code)" in i for i in _infos(run["id"]))


async def test_discovery_with_no_service_of_yours_is_sent_back(staged):
    m = staged(StageModel({
        "discovery": [[DB], "found db", [API], "found api too"],
        "api": [answered("api", done=()), summary("api"), "ok"],
        "db": [summary("db"), "ok"],
        "wrapup": [summary("system"), "done"],
    }))
    run = await _wait((await runner_mod.Runner().start("initial"))["id"])
    assert run["status"] == "done", run
    texts = [x[3] or "" for x in m.seen if x[0] == "discovery"]
    assert any("at least one service runs the code in this repository" in t for t in texts)
    infos = _infos(run["id"])
    assert any("your code)" in i and 'service "api"' in i for i in infos)   # stage start says how it is mapped
    assert any("third-party)" in i and 'service "db"' in i for i in infos)


def test_service_list_says_your_code_or_third_party(code):
    from fastapi.testclient import TestClient
    from vpsmon import auth
    from vpsmon.main import app
    auth.create_user("admin", "correct-horse-1")
    store.upsert_node(id="svc:app", type="service", kind="backend", name="app", details={"code_folder": "src/app"})
    store.upsert_node(id="svc:pg", type="service", kind="database", name="pg", details={"code_folder": THIRD_PARTY})
    with TestClient(app) as c:
        assert c.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-1"}).status_code == 200
        own = {s["name"]: s["own"] for s in c.get("/api/graph/services").json()}
        assert own == {"app": True, "pg": False}
