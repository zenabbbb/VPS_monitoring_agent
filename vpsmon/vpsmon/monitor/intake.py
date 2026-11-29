"""Alertmanager webhook intake, the alert token, and report feedback."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets

from .. import db, secrets_store
from ..graph import store
from ..secretfilter import mask
from .runner import get, manager

TOKEN_SECRET = "alertmanager_token_hash"


# ---------- token ----------

def new_token() -> str:
    tok = "vpsa_" + secrets.token_urlsafe(32)
    secrets_store.set_many({TOKEN_SECRET: hashlib.sha256(tok.encode()).hexdigest()})
    return tok


def token_set() -> bool:
    return bool(secrets_store.get(TOKEN_SECRET))


def token_ok(auth_header: str | None) -> bool:
    stored = secrets_store.get(TOKEN_SECRET)
    if not stored or not auth_header or not auth_header.startswith("Bearer "):
        return False
    given = hashlib.sha256(auth_header[7:].strip().encode()).hexdigest()
    return hmac.compare_digest(given, stored)


# ---------- intake ----------

def _clean(d: dict | None) -> dict:
    return {str(k)[:100]: mask(str(v))[:2000] for k, v in (d or {}).items()}


def _time(t: str | None) -> str | None:
    return None if not t or t.startswith("0001-") else t


def receive(payload: dict) -> dict:
    """Store the alerts. Same group as an open investigation: they join it. Room for another investigation (settings:
    investigations at the same time): a new one for this group. No room: they wait unassigned; running agents see
    them and may attach them, and leftovers get their own investigation when one ends."""
    group_key = str(payload.get("groupKey") or "")[:500] or None
    new_ids, resolved = [], 0
    for a in payload.get("alerts") or []:
        if not isinstance(a, dict):
            continue
        labels, ann = _clean(a.get("labels")), _clean(a.get("annotations"))
        fp = str(a.get("fingerprint") or hashlib.sha256(json.dumps(labels, sort_keys=True).encode()).hexdigest()[:16])
        status = "resolved" if a.get("status") == "resolved" else "firing"
        starts = _time(a.get("startsAt"))
        old = db.one("SELECT id, status FROM alerts WHERE fingerprint=? AND starts_at IS ?", (fp, starts))
        if old:
            db.execute("UPDATE alerts SET status=?, ends_at=?, annotations=? WHERE id=?",
                       (status, _time(a.get("endsAt")) if status == "resolved" else None, json.dumps(ann), old["id"]))
            resolved += status == "resolved" and old["status"] != "resolved"
            continue
        if status == "resolved":
            continue  # resolved before we ever saw it firing: nothing to look into
        new_ids.append(db.execute(
            "INSERT INTO alerts(fingerprint, group_key, name, labels, annotations, status, starts_at, ends_at, "
            "received_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (fp, group_key, labels.get("alertname", "alert"), json.dumps(labels), json.dumps(ann), status, starts,
             None, db.now())))
    inv_id = None
    if new_ids:
        open_ = db.one("SELECT id FROM investigations WHERE group_key=? AND status IN ('queued','running') "
                       "ORDER BY id DESC", (group_key,)) if group_key else None
        if open_:
            inv_id = open_["id"]
            for aid in new_ids:
                db.execute("UPDATE alerts SET investigation_id=? WHERE id=?", (inv_id, aid))
        elif manager.has_room():
            names = sorted({r["name"] for r in db.query(
                f"SELECT name FROM alerts WHERE id IN ({','.join('?' * len(new_ids))})", new_ids)})
            inv_id = manager.create(trigger="alertmanager", title=", ".join(names)[:120], group_key=group_key,
                                    alert_ids=new_ids)["id"]
    return {"ok": True, "new_alerts": len(new_ids), "resolved": resolved, "investigation_id": inv_id}


# ---------- feedback ----------

def feedback(inv_id: int, wrong: bool, comment: str, wrong_entries: list[str]) -> dict:
    inv = get(inv_id)
    if inv is None:
        raise KeyError("no such investigation")
    note = f"Investigation #{inv_id} was marked wrong" + (f": {comment}" if comment else "")
    used = {f"{m['kind']}:{m['id']}" for m in inv["memory_used"]}
    flagged = []
    for e in wrong_entries:
        key = e if ":" in e and e.split(":", 1)[0] in ("node", "service", "summary", "cheatsheet", "map") else None
        if key is None:  # the API gives bare ids from memory_used: find which kind it is
            key = next((u for u in used if u.split(":", 1)[1] == e), None)
        if key is None or key not in used:
            continue
        kind, id_ = key.split(":", 1)
        if kind in ("node", "service"):
            store.flag([id_], note[:500])
        elif kind == "summary":
            n = store.service_node(id_)
            if n:
                store.flag([n["id"]], (note + " (its summary)")[:500])
        elif kind == "cheatsheet":
            db.execute("UPDATE cheatsheet SET flagged=1, flag_note=? WHERE id=?", (note[:500], int(id_)))
        else:
            continue
        flagged.append(id_)
    fb = {"wrong": bool(wrong), "comment": comment[:4000], "wrong_entries": flagged, "at": db.now()}
    db.execute("UPDATE investigations SET feedback=? WHERE id=?", (json.dumps(fb), inv_id))
    return get(inv_id)  # type: ignore[return-value]
