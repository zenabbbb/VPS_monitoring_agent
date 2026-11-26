"""Read-only Prometheus HTTP API: which targets and metrics exist (for the graph), and 'up' per server."""
from __future__ import annotations

import httpx

from . import config


async def _get(path: str, params: dict | list | None = None, url: str | None = None) -> dict:
    base = (url or config.load().prometheus_url).rstrip("/")
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(base + path, params=params)
        r.raise_for_status()
        data = r.json()
    if data.get("status") != "success":
        raise RuntimeError(f"Prometheus error: {data.get('error')}")
    return data["data"]


async def targets(url: str | None = None) -> list[dict]:
    d = await _get("/api/v1/targets", {"state": "active"}, url)
    return d.get("activeTargets", [])


async def describe(kind: str, match: str | None = None) -> str:
    if kind == "targets":
        ts = await targets()
        lines = [f"- job={t['labels'].get('job')} instance={t['labels'].get('instance')} health={t.get('health')} "
                 f"labels={ {k: v for k, v in t['labels'].items() if k not in ('job', 'instance')} }" for t in ts]
        return f"{len(ts)} active targets\n" + "\n".join(lines[:300])
    if kind == "metric_names":
        names = await _get("/api/v1/label/__name__/values")
        if match:
            names = [n for n in names if match.lower() in n.lower()]
        more = f"\n[... {len(names) - 500} more; pass match to filter]" if len(names) > 500 else ""
        return f"{len(names)} metric names\n" + "\n".join(names[:500]) + more
    if kind == "series":
        if not match:
            return "ERROR: series needs match, e.g. {job=\"api\"} or http_requests_total"
        s = await _get("/api/v1/series", [("match[]", match), ("limit", "200")])
        return f"{len(s)} series (max 200 shown)\n" + "\n".join(str(x) for x in s[:200])
    return "ERROR: kind must be targets, metric_names or series"


async def up_by_host() -> dict[str, dict]:
    """{host or ip: {"up": n, "down": m}} from the 'up' metric."""
    d = await _get("/api/v1/query", {"query": "up"})
    out: dict[str, dict] = {}
    for r in d.get("result", []):
        inst = r["metric"].get("instance", "")
        host = inst.rsplit(":", 1)[0].strip("[]")
        e = out.setdefault(host, {"up": 0, "down": 0})
        e["up" if r["value"][1] == "1" else "down"] += 1
    return out
