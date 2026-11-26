"""Dashboard HTTP API. Contract: docs/API.md."""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ValidationError

from .. import auth, config, db, llm, prom, repocopy, secrets_store, ssh, status, suggestions
from ..agent.runner import events, get_run, list_runs, runner
from ..graph import render, store
from ..writeflow import apply as applymod
from ..writeflow import jev

router = APIRouter(prefix="/api")


# ---------- guards ----------

def needs_setup() -> bool:
    return not config.exists() or db.one("SELECT id FROM users LIMIT 1") is None


def setup_done() -> None:
    if needs_setup():
        raise HTTPException(409, "setup_required")


def user(request: Request) -> dict:
    setup_done()
    u = auth.session_user(request.cookies.get(auth.COOKIE))
    if u is None:
        raise HTTPException(401, "not logged in")
    return u


def setup_or_user(request: Request) -> None:
    """Test routes: open during setup, logged-in users afterwards."""
    if not needs_setup():
        user(request)


def _set_cookie(resp: Response, token: str, request: Request) -> None:
    resp.set_cookie(auth.COOKIE, token, httponly=True, samesite="strict", max_age=auth.SESSION_DAYS * 86400,
                    secure=request.url.scheme == "https")


# ---------- setup ----------

class SshTest(BaseModel):
    ip: str
    port: int = 22
    user: str
    private_key: str


class UrlTest(BaseModel):
    url: str
    token: Optional[str] = None


class LlmTest(BaseModel):
    model: str
    api_key: Optional[str] = None
    base_url: Optional[str] = None


class SetupBody(BaseModel):
    admin: dict
    config: dict
    secrets: dict = {}


@router.get("/setup/status")
def setup_status() -> dict:
    return {"needs_setup": needs_setup()}


@router.post("/setup/test-ssh", dependencies=[Depends(setup_or_user)])
async def test_ssh(b: SshTest) -> dict:
    try:
        conn = await ssh.connect_raw(b.ip, b.port, b.user, b.private_key)
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:500]}
    try:
        r = await conn.run("uname -a", check=False, timeout=15)
        d = await conn.run("sudo -n docker ps -q >/dev/null 2>&1 || docker ps -q >/dev/null 2>&1", check=False, timeout=15)
        return {"ok": r.exit_status == 0, "output": str(r.stdout).strip(), "docker_access": d.exit_status == 0}
    finally:
        conn.close()


@router.post("/setup/test-prometheus", dependencies=[Depends(setup_or_user)])
async def test_prometheus(b: UrlTest) -> dict:
    try:
        return {"ok": True, "targets": len(await prom.targets(b.url))}
    except Exception as e:
        return {"ok": False, "error": str(e)[:500]}


@router.post("/setup/test-jev", dependencies=[Depends(setup_or_user)])
async def test_jev(b: UrlTest) -> dict:
    token = b.token if b.token else (secrets_store.get("jev_token") if not needs_setup() else None)
    try:
        return {"ok": True, "version": await jev.version(b.url, token)}
    except Exception as e:
        return {"ok": False, "error": str(e)[:500]}


@router.post("/setup/test-llm", dependencies=[Depends(setup_or_user)])
async def test_llm(b: LlmTest) -> dict:
    key = b.api_key if b.api_key else (secrets_store.get("llm_api_key") if not needs_setup() else None)
    try:
        if needs_setup():
            # config may not exist yet; llm.complete reads config only for defaults we override here
            import litellm
            kw: dict[str, Any] = {"model": b.model, "messages": [{"role": "user", "content": "Reply with ok."}], "max_tokens": 5}
            if key:
                kw["api_key"] = key
            if b.base_url:
                kw["api_base"] = b.base_url
            await litellm.acompletion(**kw)
        else:
            await llm.ping(b.model, key, b.base_url)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:500]}


def _save_secrets(s: dict) -> None:
    values: dict[str, Optional[str]] = {}
    for k in ("llm_api_key", "brave_api_key", "jev_token"):
        if k in s:
            values[k] = s[k]
    for name, key in (s.get("ssh_keys") or {}).items():
        values[secrets_store.ssh_key_name(name)] = (key.strip() + "\n") if key else ""
    if values:
        secrets_store.set_many(values)


@router.post("/setup")
async def do_setup(b: SetupBody, request: Request, response: Response) -> dict:
    if not needs_setup():
        raise HTTPException(409, "setup is already done")
    try:
        cfg = config.Config.model_validate(b.config)
    except ValidationError as e:
        raise HTTPException(422, str(e))
    try:
        auth.check_password_rules(b.admin.get("password", ""))
    except ValueError as e:
        raise HTTPException(422, str(e))
    config.save(cfg)
    _save_secrets(b.secrets)
    if not db.one("SELECT id FROM users WHERE username=?", (b.admin.get("username", ""),)):
        try:
            auth.create_user(b.admin.get("username", ""), b.admin.get("password", ""))
        except ValueError as e:
            raise HTTPException(422, str(e))
    token = auth.login(b.admin["username"], b.admin["password"])
    _set_cookie(response, token, request)  # type: ignore[arg-type]
    request.app.state.start_background()
    return {"ok": True}


# ---------- auth / users ----------

class Login(BaseModel):
    username: str
    password: str


@router.post("/auth/login")
def login(b: Login, request: Request, response: Response) -> dict:
    setup_done()
    token = auth.login(b.username, b.password)
    if not token:
        raise HTTPException(401, "wrong username or password")
    _set_cookie(response, token, request)
    return {"username": b.username}


@router.post("/auth/logout")
def logout(request: Request, response: Response) -> dict:
    auth.logout(request.cookies.get(auth.COOKIE))
    response.delete_cookie(auth.COOKIE)
    return {"ok": True}


@router.get("/auth/me")
def me(u: dict = Depends(user)) -> dict:
    return {"username": u["username"]}


@router.get("/users")
def users(u: dict = Depends(user)) -> list:
    return db.query("SELECT id, username, created_at FROM users ORDER BY id")


@router.post("/users")
def add_user(b: Login, u: dict = Depends(user)) -> dict:
    try:
        return auth.create_user(b.username, b.password)
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.delete("/users/{uid}")
def del_user(uid: int, u: dict = Depends(user)) -> dict:
    if uid == u["id"]:
        raise HTTPException(400, "you cannot delete yourself")
    db.execute("DELETE FROM users WHERE id=?", (uid,))
    return {"ok": True}


class Pw(BaseModel):
    password: str


@router.post("/users/{uid}/password")
def set_pw(uid: int, b: Pw, u: dict = Depends(user)) -> dict:
    try:
        auth.check_password_rules(b.password)
    except ValueError as e:
        raise HTTPException(422, str(e))
    db.execute("UPDATE users SET password_hash=? WHERE id=?", (auth.hash_password(b.password), uid))
    db.execute("DELETE FROM sessions WHERE user_id=? AND user_id<>?", (uid, u["id"]))
    return {"ok": True}


# ---------- settings ----------

def _secrets_set() -> dict:
    names = secrets_store.names()
    return {"llm_api_key": "llm_api_key" in names, "brave_api_key": "brave_api_key" in names,
            "jev_token": "jev_token" in names,
            "ssh_keys": {v.name: secrets_store.ssh_key_name(v.name) in names for v in config.load().vps}}


@router.get("/settings")
def get_settings(u: dict = Depends(user)) -> dict:
    return {"config": config.load().model_dump(mode="json"), "secrets_set": _secrets_set()}


class SettingsBody(BaseModel):
    config: dict


@router.put("/settings")
async def put_settings(b: SettingsBody, u: dict = Depends(user)) -> dict:
    try:
        cfg = config.Config.model_validate(b.config)
    except ValidationError as e:
        raise HTTPException(422, str(e))
    config.save(cfg)
    await ssh.close_all()  # server addresses or users may have changed
    return {"config": cfg.model_dump(mode="json"), "secrets_set": _secrets_set()}


@router.put("/settings/secrets")
async def put_secrets(b: dict, u: dict = Depends(user)) -> dict:
    _save_secrets(b)
    await ssh.close_all()
    return {"secrets_set": _secrets_set()}


# ---------- servers ----------

@router.get("/vps")
def vps_list(u: dict = Depends(user)) -> list:
    return [status.row(v.name) for v in config.load().vps]


@router.post("/vps/{name}/check")
async def vps_check(name: str, u: dict = Depends(user)) -> dict:
    try:
        return await status.check(name)
    except KeyError:
        raise HTTPException(404, "unknown server")


# ---------- graph ----------

@router.get("/graph/system")
def graph_system(u: dict = Depends(user)) -> dict:
    ns, es = store.level1()
    return {"markdown": render.system_markdown(), "nodes": ns, "edges": es}


@router.get("/graph/services")
def graph_services(u: dict = Depends(user)) -> list:
    return store.services()


@router.get("/graph/services/{name}")
def graph_service(name: str, u: dict = Depends(user)) -> dict:
    if store.service_node(name) is None:
        raise HTTPException(404, "no such service")
    ns, es = store.level2(name)
    return {"markdown": render.service_markdown(name), "nodes": ns, "edges": es}


@router.get("/graph/nodes/{node_id:path}")
def graph_node(node_id: str, u: dict = Depends(user)) -> dict:
    n = store.get_node(node_id)
    if n is None:
        raise HTTPException(404, "no such node")
    out, inn = store.edges_of(node_id)
    return {"node": n, "edges_out": out, "edges_in": inn}


@router.get("/graph/search")
def graph_search(q: str, u: dict = Depends(user)) -> list:
    return store.search(q)


# ---------- summaries ----------

@router.get("/summaries")
def summaries_(u: dict = Depends(user)) -> list:
    return db.query("SELECT scope, content, updated_at FROM summaries ORDER BY scope<>'system', scope")


# ---------- log suggestions ----------

@router.get("/log-suggestions")
def sugg_list(status: Optional[str] = None, kind: Optional[str] = None, u: dict = Depends(user)) -> list:
    return suggestions.list_(status, kind)


@router.get("/log-suggestions/export.md")
def sugg_export(u: dict = Depends(user)) -> PlainTextResponse:
    return PlainTextResponse(suggestions.export_markdown(), media_type="text/markdown",
                             headers={"Content-Disposition": 'attachment; filename="log-suggestions.md"'})


@router.get("/log-suggestions/{sid}")
def sugg_get(sid: int, u: dict = Depends(user)) -> dict:
    s = suggestions.get(sid)
    if s is None:
        raise HTTPException(404, "no such suggestion")
    s.pop("attempts", None)
    return s


@router.get("/log-suggestions/{sid}/patch")
def sugg_patch(sid: int, u: dict = Depends(user)) -> PlainTextResponse:
    s = suggestions.get(sid)
    if s is None or s["kind"] != "code" or not s["patch"]:
        raise HTTPException(404, "no patch")
    return PlainTextResponse(s["patch"], media_type="text/x-diff",
                             headers={"Content-Disposition": f'attachment; filename="log-suggestion-{sid}.patch"'})


# ---------- changes ----------

def _change(c: dict, full: bool) -> dict:
    out = {k: c[k] for k in ("id", "suggestion_id", "vps", "service", "status", "created_at", "undone_at", "summary")}
    if full:
        info = db.unj(c["backups"]) or {}
        out.update({"commands": db.unj(c["commands"]), "effects": db.unj(c["effects"]), "diff": c["diff"],
                    "jev": db.unj(c["jev"]), "output": c["output"], "backups": info.get("backups", {}),
                    "undo_output": c["undo_output"]})
    return out


@router.get("/changes")
def changes(u: dict = Depends(user)) -> list:
    return [_change(c, False) for c in db.query("SELECT * FROM changes ORDER BY id DESC")]


@router.get("/changes/{cid}")
def change(cid: int, u: dict = Depends(user)) -> dict:
    c = db.one("SELECT * FROM changes WHERE id=?", (cid,))
    if c is None:
        raise HTTPException(404, "no such change")
    return _change(c, True)


@router.post("/changes/{cid}/undo")
async def change_undo(cid: int, u: dict = Depends(user)) -> dict:
    try:
        c = await applymod.undo(cid)
    except KeyError:
        raise HTTPException(404, "no such change")
    except ValueError as e:
        raise HTTPException(409, str(e))
    except RuntimeError as e:
        raise HTTPException(500, str(e))
    return _change(c, True)


# ---------- runs ----------

class RunStart(BaseModel):
    kind: str = "initial"


class Continue(BaseModel):
    extra_tokens: int


@router.get("/runs")
def runs(u: dict = Depends(user)) -> list:
    return list_runs()


@router.get("/runs/{rid}")
def run(rid: int, u: dict = Depends(user)) -> dict:
    r = get_run(rid)
    if r is None:
        raise HTTPException(404, "no such run")
    return r


@router.get("/runs/{rid}/events")
def run_events(rid: int, after: int = 0, u: dict = Depends(user)) -> list:
    return events(rid, after)


@router.post("/runs")
async def run_start(b: RunStart, u: dict = Depends(user)) -> dict:
    if b.kind not in ("initial", "update"):
        raise HTTPException(422, "kind must be initial or update")
    try:
        return await runner.start(b.kind)
    except RuntimeError as e:
        raise HTTPException(409, str(e))


@router.post("/runs/{rid}/continue")
async def run_continue(rid: int, b: Continue, u: dict = Depends(user)) -> dict:
    try:
        return await runner.resume(rid, b.extra_tokens)
    except (RuntimeError, ValueError) as e:
        raise HTTPException(409, str(e))


@router.post("/runs/{rid}/stop")
async def run_stop(rid: int, u: dict = Depends(user)) -> dict:
    try:
        return await runner.stop(rid)
    except KeyError:
        raise HTTPException(404, "no such run")


@router.get("/banner")
def banner(u: dict = Depends(user)) -> dict:
    return {"paused_runs": [get_run(r["id"]) for r in db.query("SELECT id FROM runs WHERE status='paused' ORDER BY id")]}


# ---------- code copy ----------

@router.get("/repo/status")
def repo_status(u: dict = Depends(user)) -> dict:
    return repocopy.status()


@router.post("/repo/sync")
async def repo_sync(u: dict = Depends(user)) -> dict:
    import asyncio
    before = repocopy.head()
    try:
        sha = await asyncio.to_thread(repocopy.sync_now)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    if sha:
        await runner.on_commit(before, sha)
    return repocopy.status()


# ---------- MCP tokens ----------

class TokenBody(BaseModel):
    name: str
    can_approve_continue: bool = False


@router.get("/mcp-tokens")
def mcp_tokens(u: dict = Depends(user)) -> list:
    return auth.list_mcp_tokens()


@router.post("/mcp-tokens")
def mcp_token_new(b: TokenBody, u: dict = Depends(user)) -> dict:
    return auth.create_mcp_token(b.name, b.can_approve_continue)


@router.delete("/mcp-tokens/{tid}")
def mcp_token_del(tid: int, u: dict = Depends(user)) -> dict:
    db.execute("DELETE FROM mcp_tokens WHERE id=?", (tid,))
    return {"ok": True}
