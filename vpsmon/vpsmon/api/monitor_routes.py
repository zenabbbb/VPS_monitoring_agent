"""Investigations, cheatsheet and Alertmanager routes. Contract: docs/API.md, 'Monitoring agent'."""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from .. import db
from ..monitor import intake
from ..monitor import runner as inv
from ..monitor.tools import _note_row
from ..secretfilter import mask
from .routes import setup_done, user

router = APIRouter(prefix="/api")


def _inv(iid: int) -> dict:
    r = inv.get(iid)
    if r is None:
        raise HTTPException(404, "no such investigation")
    return r


@router.get("/investigations")
def inv_list(status: Optional[str] = None, trigger: Optional[str] = None, u: dict = Depends(user)) -> list:
    return inv.list_(status or None, trigger or None)


@router.get("/investigations/{iid}")
def inv_get(iid: int, u: dict = Depends(user)) -> dict:
    return _inv(iid)


@router.get("/investigations/{iid}/events")
def inv_events(iid: int, after: int = 0, u: dict = Depends(user)) -> list:
    _inv(iid)
    return inv.events(iid, after)


class InvStart(BaseModel):
    question: str
    max_tokens: Optional[int] = None


@router.post("/investigations")
async def inv_start(b: InvStart, u: dict = Depends(user)) -> dict:
    q = b.question.strip()
    if not q:
        raise HTTPException(422, "write what to investigate")
    if b.max_tokens is not None and b.max_tokens <= 0:
        raise HTTPException(422, "max_tokens must be positive")
    r = inv.manager.create(trigger="manual", question=q[:4000], max_tokens=b.max_tokens)
    return inv.get(r["id"], full=False)  # type: ignore[return-value]


@router.post("/investigations/{iid}/stop")
async def inv_stop(iid: int, u: dict = Depends(user)) -> dict:
    _inv(iid)
    return await inv.manager.stop(iid)


@router.post("/investigations/{iid}/retry")
async def inv_retry(iid: int, u: dict = Depends(user)) -> dict:
    r = _inv(iid)
    if r["status"] in ("queued", "running"):
        raise HTTPException(409, "it is still running")
    return inv.manager.retry(iid)


class Feedback(BaseModel):
    wrong: bool = True
    comment: str = ""
    wrong_entries: list[str] = []


@router.post("/investigations/{iid}/feedback")
def inv_feedback(iid: int, b: Feedback, u: dict = Depends(user)) -> dict:
    _inv(iid)
    return intake.feedback(iid, b.wrong, b.comment, b.wrong_entries)


# ---------- cheatsheet ----------

@router.get("/cheatsheet")
def cheats(u: dict = Depends(user)) -> list:
    return [_note_row(r) for r in db.query("SELECT * FROM cheatsheet ORDER BY updated_at DESC")]


class Note(BaseModel):
    title: str
    body: str
    services: list[str] = []


@router.put("/cheatsheet/{nid}")
def cheat_put(nid: int, b: Note, u: dict = Depends(user)) -> dict:
    if not db.one("SELECT id FROM cheatsheet WHERE id=?", (nid,)):
        raise HTTPException(404, "no such note")
    if not b.title.strip():
        raise HTTPException(422, "title is empty")
    db.execute("UPDATE cheatsheet SET title=?, body=?, services=?, flagged=0, flag_note=NULL, updated_at=? WHERE id=?",
               (mask(b.title.strip())[:200], mask(b.body)[:10000], json.dumps(b.services[:20]), db.now(), nid))
    return _note_row(db.one("SELECT * FROM cheatsheet WHERE id=?", (nid,)))  # type: ignore[arg-type]


@router.delete("/cheatsheet/{nid}")
def cheat_del(nid: int, u: dict = Depends(user)) -> dict:
    if not db.one("SELECT id FROM cheatsheet WHERE id=?", (nid,)):
        raise HTTPException(404, "no such note")
    db.execute("DELETE FROM cheatsheet WHERE id=?", (nid,))
    return {"ok": True}


# ---------- Alertmanager ----------

MAX_BODY = 2_000_000


@router.post("/alertmanager")
async def alertmanager(request: Request) -> dict:
    setup_done()
    if not intake.token_ok(request.headers.get("authorization")):
        raise HTTPException(401, "bad or missing alert token")
    body = await request.body()
    if len(body) > MAX_BODY:
        raise HTTPException(413, "payload too large")
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "body must be the Alertmanager webhook JSON")
    return intake.receive(payload)


@router.get("/alertmanager/info")
def am_info(u: dict = Depends(user)) -> dict:
    return {"url": "/api/alertmanager", "token_set": intake.token_set()}


@router.post("/alertmanager/token")
def am_token(u: dict = Depends(user)) -> dict:
    return {"token": intake.new_token()}
