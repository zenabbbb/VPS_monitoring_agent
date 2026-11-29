"""The 7 map questions of an own-code service stage: answered by nodes or by mark_none, checked by vpsmon before
the stage may finish, shown in the dashboard."""
from __future__ import annotations

import pytest

from vpsmon import db
from vpsmon.agent import prompts, questions, tools
from vpsmon.agent import runner as runner_mod
from vpsmon.graph import store

from test_stages import API, DB, EDGES, WEB, StageModel, _infos, _wait, answered, node, staged, summary  # noqa: F401


def _code(cfg, *files):
    from pathlib import Path
    for f in files:
        p = Path(cfg.codebase_path) / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n")
    questions._FILES["at"] = 0          # forget the cached file list


def _svc(name="api", kind="backend", folder="api"):
    store.upsert_node(id=f"svc:{name}", type="service", kind=kind, name=name, details={"code_folder": folder})


def _l2(id, type, kind, service="api", **details):
    store.upsert_node(id=id, type=type, kind=kind, name=id, service=service, details=details or None)


def _state(service="api"):
    return {r["id"]: r["state"] for r in questions.status(service)}


def test_each_question_is_answered_by_its_node_type(cfg):
    _svc()
    assert set(_state().values()) == {"open"}
    _l2("api:route:x", "entry_point", "cli_command")          # an invented entry point kind still answers "starts"
    _l2("api:comp:svc", "component", "service_class")
    _l2("api:files", "resource", "file_store")
    _l2("api:api:stripe", "resource", "external_api", host="api.stripe.com")
    _l2("api:cfg", "resource", "config_file")
    _l2("api:dep:django", "dependency", "framework")
    _l2("api:log:app", "resource", "log_source")
    assert set(_state().values()) == {"nodes"}


def test_a_link_to_a_database_or_cache_needs_matching_store_nodes(cfg):
    _code(cfg, "src/services/orders.py")
    _svc()
    store.upsert_node(id="svc:pg", type="service", kind="database", name="pg")
    store.upsert_node(id="svc:redis", type="service", kind="cache", name="redis")
    store.upsert_edge("svc:api", "svc:pg", "talks_to")
    store.upsert_edge("svc:api", "svc:redis", "talks_to")
    _l2("api:files", "resource", "file_store")
    row = next(r for r in questions.status("api") if r["id"] == "stores")
    assert row["state"] == "open" and "talks to pg but has no table nodes" in row["why"]
    assert "talks to redis but has no cache or queue nodes" in row["why"]            # all gaps at once
    _l2("api:table:orders", "resource", "table", functions=["create_order in services/orders.py"])
    row = next(r for r in questions.status("api") if r["id"] == "stores")
    assert row["state"] == "open" and "talks to redis" in row["why"]
    _l2("api:keys", "resource", "rate_limit_keys", answers="stores")   # a new kind, tagged: counts
    assert _state()["stores"] == "nodes"


def test_tagged_node_of_a_new_kind_answers_its_question(cfg):
    _svc()
    _l2("api:search", "resource", "search_index", answers="calls")
    assert _state()["calls"] == "nodes"


def test_mark_none_rules(cfg):
    _svc()
    ctx = tools.RunContext(1, None)
    assert "question must be one of" in questions.mark_none(ctx, "api", "nonsense", "checked everything there is")
    assert "no Level 1 service" in questions.mark_none(ctx, "nope", "calls", "checked everything there is")
    assert "say what you checked" in questions.mark_none(ctx, "api", "calls", "none")
    r = questions.mark_none(ctx, "api", "calls", "grepped src/payments for requests and SDK imports")
    assert "have not read or searched there" in r and _state()["calls"] == "open"
    ctx.looked.add("src")                                       # it searched src/ (covers src/payments)
    assert questions.mark_none(ctx, "api", "[calls]", "grepped src/payments for requests and SDK imports").startswith("saved")
    row = next(r for r in questions.status("api") if r["id"] == "calls")
    assert row["state"] == "none" and "src/payments" in row["why"]
    assert questions.mark_none(ctx, "api", "logs", "ran ls -la /var/log/api on the server: no files").startswith("saved")
    _l2("api:api:stripe", "resource", "external_api", url="https://api.stripe.com/v1")   # nodes win over none-found
    assert _state()["calls"] == "nodes"


def test_repo_paths_ignores_server_paths_and_urls():
    assert questions.repo_paths("read src/app/settings.py and pyproject.toml, ran cat /etc/app.cfg, "
                                "see https://x.io/a/b") == ["src/app/settings.py", "pyproject.toml"]


def test_prompt_and_tool_list_the_questions():
    text = prompts.STAGE_OWN_SERVICE.format(service="api")
    for q in questions.QUESTIONS:
        assert f"[{q}]" in text
    assert "mark_none(service, question, checked)" in text and "save a node only when you have evidence for it" in text
    d = next(x for x in tools.definitions("read_only") if x["function"]["name"] == "mark_none")
    assert d["function"]["parameters"]["properties"]["question"]["enum"] == list(questions.QUESTIONS)


ROUTE = node("api:route:GET /items", "entry_point", "backend_route", "GET /items", service="api")


async def test_stage_is_sent_back_until_the_questions_are_answered(staged):
    m = staged(StageModel({
        "discovery": [[API], "found api"],
        "api": [[ROUTE], summary("api"), "api mapped",              # tries to finish with only an entry point
                answered("api"), "now everything is answered"],
        "wrapup": [summary("system"), "done"],
    }))
    run = await _wait((await runner_mod.Runner().start("initial"))["id"])
    assert run["status"] == "done", run
    msgs = [x[3] or "" for x in m.seen if x[0] == "api"]
    nudge = next(t for t in msgs if "these questions have no answer" in t)
    assert "[stores] What does it store" in nudge and "[starts]" not in nudge and "mark_none" in nudge
    assert not store.service_node("api")["incomplete"]
    assert not any("open questions" in i for i in _infos(run["id"]))


async def test_stage_that_ignores_the_check_ends_incomplete_and_says_why(staged):
    m = staged(StageModel({
        "discovery": [[API], "found api"],
        "api": [[ROUTE], summary("api"), "api mapped", "still mapped", "really done"],   # ignores both nudges
        "wrapup": [summary("system"), "done"],
    }))
    run = await _wait((await runner_mod.Runner().start("initial"))["id"])
    assert run["status"] == "done", run
    assert sum("these questions have no answer" in (x[3] or "") for x in m.seen if x[0] == "api") == 2
    assert store.service_node("api")["incomplete"]                  # despite its summary
    assert any("stage ended with open questions for api" in i for i in _infos(run["id"]))
    wrap_task = next(x[2] for x in m.seen if x[0] == "wrapup")
    assert "[vpsmon] Open questions for api" in wrap_task           # passed on to the wrap-up


async def test_third_party_stage_is_not_checked(staged):
    m = staged(StageModel({
        "discovery": [[DB], "found db"],
        "db": [summary("db"), "db mapped"],
        "wrapup": [summary("system"), "done"],
    }))
    run = await _wait((await runner_mod.Runner().start("initial"))["id"])
    assert run["status"] == "done"
    assert not any("these questions have no answer" in (x[3] or "") for x in m.seen)
    assert not store.service_node("db")["incomplete"]


def test_service_page_shows_questions_for_own_services_only(cfg):
    from fastapi.testclient import TestClient
    from vpsmon import auth
    from vpsmon.main import app
    auth.create_user("admin", "correct-horse-1")
    (cfg_code := __import__("pathlib").Path(cfg.codebase_path) / "api").mkdir()
    _svc()
    store.upsert_node(id="svc:pg", type="service", kind="database", name="pg", details={"code_folder": "none"})
    _l2("api:route:x", "entry_point", "backend_route")
    db.execute("INSERT INTO service_answers(service, question, checked, run_id, updated_at) VALUES(?,?,?,?,?)",
               ("api", "calls", "grepped api/ for HTTP clients", 1, db.now()))
    with TestClient(app) as c:
        assert c.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-1"}).status_code == 200
        qs = {q["id"]: q for q in c.get("/api/graph/services/api").json()["questions"]}
        assert qs["starts"]["state"] == "nodes" and qs["calls"]["state"] == "none" and qs["stores"]["state"] == "open"
        assert c.get("/api/graph/services/pg").json()["questions"] is None


def test_table_needs_the_functions_that_use_it(cfg):
    _code(cfg, "api/users.py", "src/services/orders.py")
    _svc()
    _l2("api:table:orders", "resource", "table")                                      # just a name
    _l2("api:table:users", "resource", "table", written_by=["signup in api/users.py:12"])
    row = next(r for r in questions.status("api") if r["id"] == "stores")
    assert row["state"] == "open" and "1 table node(s) do not say which functions" in row["why"]
    assert "api:table:orders" in row["why"] and "users" not in row["why"].split(":", 1)[1]
    assert "details.functions" in row["why"]
    _l2("api:table:orders", "resource", "table", functions=["create_order (services/orders.py)"])
    assert _state()["stores"] == "nodes"


def test_outside_api_needs_where_it_calls(cfg):
    _svc()
    _l2("api:api:stripe", "resource", "external_api", note="payments")
    row = next(r for r in questions.status("api") if r["id"] == "calls")
    assert row["state"] == "open" and "do not say where they call: api:api:stripe" in row["why"]
    for d in ({"host": "api.stripe.com"}, {"note": "POSTs to https://api.stripe.com"}, {"env_var": "STRIPE_URL"}):
        _l2("api:api:stripe", "resource", "external_api", **d)
        assert _state()["calls"] == "nodes", d


def test_mark_none_does_not_hide_thin_nodes(cfg):
    _svc()
    _l2("api:api:x", "resource", "external_api")
    ctx = tools.RunContext(1, None)
    assert questions.mark_none(ctx, "api", "calls", "ran a grep for HTTP clients over the code").startswith("saved")
    assert _state()["calls"] == "open"            # the node exists; it needs its host, not a none-found answer


def test_prompt_names_the_required_details():
    text = prompts.STAGE_OWN_SERVICE.format(service="api")
    assert "details.functions" in text and "details.host" in text


def test_table_details_must_name_files_that_exist(cfg):
    _code(cfg, "src/app/services/orders.py")
    _svc()
    _l2("api:table:orders", "resource", "table", functions=["create_order in services/payments.py"])
    row = next(r for r in questions.status("api") if r["id"] == "stores")
    assert row["state"] == "open" and "name files that are not in the repository" in row["why"]
    for ref in ("create_order in services/orders.py:12", "orders.py", "src/app/services/orders.py:40"):
        _l2("api:table:orders", "resource", "table", functions=[ref])     # full path, or the end of one
        assert _state()["stores"] == "nodes", ref
