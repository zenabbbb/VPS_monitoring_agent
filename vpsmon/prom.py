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


def _parse_time(t: str | None, default: float) -> float:
    """Accepts unix seconds, RFC3339, 'now', or relative like '-30m', '-2h', '-1d'."""
    import re
    import time
    from datetime import datetime
    if not t or t == "now":
        return default
    m = re.fullmatch(r"-(\d+)([smhd])", t.strip())
    if m:
        return time.time() - int(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
    try:
        return float(t)
    except ValueError:
        return datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp()


async def query(expr: str, start: str | None = None, end: str | None = None, step: str | None = None,
                max_series: int = 20, max_points: int = 40) -> str:
    """Run PromQL. With start: a range query (values over time, thinned to max_points per series); without: instant."""
    import time
    from datetime import datetime, timezone
    now = time.time()
    fmt = lambda ts: datetime.fromtimestamp(float(ts), timezone.utc).strftime("%H:%M:%S")

    def num(v):
        try:
            return f"{float(v):.4g}"
        except (TypeError, ValueError):
            return v
    if start:
        s, e = _parse_time(start, now - 3600), _parse_time(end, now)
        st = step or f"{max(15, int((e - s) / max_points))}s"
        d = await _get("/api/v1/query_range", {"query": expr, "start": s, "end": e, "step": st})
    else:
        d = await _get("/api/v1/query", {"query": expr})
    res = d.get("result", [])
    if d.get("resultType") == "scalar" or d.get("resultType") == "string":
        return f"{d.get('resultType')}: {res}"
    lines = [f"{len(res)} series{' (showing ' + str(max_series) + ')' if len(res) > max_series else ''}"]
    for r in res[:max_series]:
        labels = ",".join(f"{k}={v}" for k, v in r.get("metric", {}).items())
        if "values" in r:
            vals = r["values"]
            if len(vals) > max_points:
                k = len(vals) / max_points
                vals = [vals[int(i * k)] for i in range(max_points)] + [vals[-1]]
            lines.append(f"{{{labels}}}: " + " ".join(f"{fmt(t)}={num(v)}" for t, v in vals))
        else:
            t, v = r.get("value", [now, "?"])
            lines.append(f"{{{labels}}} = {num(v)} (at {fmt(t)})")
    return "\n".join(lines)
