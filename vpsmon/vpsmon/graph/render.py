"""Deterministic graph -> markdown. The LLM reads markdown; the DB stays easy to update."""
from __future__ import annotations

import json
from collections import defaultdict

from . import store

MAX_DETAIL_CHARS = 300


def _details(d: dict) -> str:
    if not d:
        return ""
    parts = []
    for k, v in d.items():
        if v in (None, "", [], {}):
            continue
        s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        parts.append(f"{k}: {s}")
    out = "; ".join(parts)
    return out if len(out) <= MAX_DETAIL_CHARS else out[:MAX_DETAIL_CHARS] + "…"


def _src(n: dict) -> str:
    if not n.get("source_file"):
        return ""
    return f" [{n['source_file']}{':' + str(n['source_line']) if n.get('source_line') else ''}]"


def _flags(n: dict) -> str:
    f = []
    if n.get("flagged"):
        f.append("FLAGGED AS WRONG" + (f": {n.get('flag_note')}" if n.get("flag_note") else ""))
    if n.get("incomplete"):
        f.append("INCOMPLETE")
    return f" **[{', '.join(f)}]**" if f else ""


def _edge_label(e: dict) -> str:
    d = _details(e["details"])
    return f" ({d})" if d else ""


def system_markdown() -> str:
    ns, es = store.level1()
    by_id = {n["id"]: n for n in ns}
    by_type = defaultdict(list)
    for n in ns:
        by_type[n["type"]].append(n)
    out_edges = defaultdict(list)
    in_edges = defaultdict(list)
    for e in es:
        out_edges[e["src"]].append(e)
        in_edges[e["dst"]].append(e)

    def name(i: str) -> str:
        return by_id[i]["name"] if i in by_id else i

    lines = ["# System map (Level 1)", ""]
    if not ns:
        return "# System map (Level 1)\n\nThe graph is empty. No discovery has run yet.\n"

    lines.append("## Hosts")
    for h in by_type["host"]:
        lines.append(f"### {h['name']} `{h['id']}`{_flags(h)}")
        if h["summary"]:
            lines.append(h["summary"])
        if h["details"]:
            lines.append(f"- {_details(h['details'])}")
        procs = [e["src"] for e in in_edges[h["id"]] if e["type"] == "runs_on" and by_id.get(e["src"], {}).get("type") == "process"]
        jobs = [e["src"] for e in in_edges[h["id"]] if e["type"] == "runs_on" and by_id.get(e["src"], {}).get("type") == "job"]
        for pid in procs:
            p = by_id[pid]
            svc = [name(e["dst"]) for e in out_edges[pid] if e["type"] == "part_of"]
            lines.append(f"- process **{p['name']}** `{pid}` ({p['kind']}){' → part of ' + ', '.join(svc) if svc else ''}"
                         f"{': ' + _details(p['details']) if p['details'] else ''}{_flags(p)}")
        for jid in jobs:
            j = by_id[jid]
            svc = [name(e["dst"]) for e in out_edges[jid] if e["type"] == "part_of"]
            lines.append(f"- job **{j['name']}** `{jid}`{' → part of ' + ', '.join(svc) if svc else ''}"
                         f"{': ' + _details(j['details']) if j['details'] else ''}{_flags(j)}")
        lines.append("")

    lines.append("## Services")
    for s in by_type["service"]:
        lines.append(f"### {s['name']} `{s['id']}` ({s['kind']}){_flags(s)}")
        if s["summary"]:
            lines.append(s["summary"])
        if s["details"]:
            lines.append(f"- {_details(s['details'])}")
        runs = [name(e["src"]) for e in in_edges[s["id"]] if e["type"] == "part_of"]
        if runs:
            lines.append(f"- runs as: {', '.join(runs)}")
        for e in out_edges[s["id"]]:
            if e["type"] == "talks_to":
                lines.append(f"- talks to **{name(e['dst'])}**{_edge_label(e)}")
        for e in in_edges[s["id"]]:
            if e["type"] == "talks_to":
                lines.append(f"- called by **{name(e['src'])}**{_edge_label(e)}")
        lines.append("")

    orphans = [n for n in by_type["process"] + by_type["job"] if not any(e["type"] == "runs_on" for e in out_edges[n["id"]])]
    if orphans:
        lines.append("## Processes and jobs with no known host")
        for n in orphans:
            lines.append(f"- {n['type']} **{n['name']}** `{n['id']}`: {_details(n['details'])}")
        lines.append("")

    svcs = store.services()
    if svcs:
        lines.append("## Level 2 service maps available")
        for s in svcs:
            lines.append(f"- {s['name']}: {s['node_count']} nodes{' (incomplete)' if s['incomplete'] else ''}")
    return "\n".join(lines).rstrip() + "\n"


TYPE_TITLES = [("entry_point", "Entry points"), ("component", "Components"), ("resource", "Resources"),
               ("dependency", "Dependencies")]


def service_markdown(service: str) -> str:
    svc = store.service_node(service)
    if svc is None:
        return f"No service named {service}.\n"
    ns, es = store.level2(service)
    by_id = {n["id"]: n for n in ns}
    by_id[svc["id"]] = svc
    out_edges = defaultdict(list)
    for e in es:
        out_edges[e["src"]].append(e)

    def name(i: str) -> str:
        n = by_id.get(i) or store.get_node(i)
        return n["name"] if n else i

    lines = [f"# Service {service} (Level 2){_flags(svc)}", ""]
    if svc["summary"]:
        lines += [svc["summary"], ""]
    if svc["details"]:
        lines += [f"- {_details(svc['details'])}", ""]
    for t, title in TYPE_TITLES:
        group = [n for n in ns if n["type"] == t]
        if not group:
            continue
        lines.append(f"## {title}")
        by_kind = defaultdict(list)
        for n in group:
            by_kind[n["kind"]].append(n)
        for kind in sorted(by_kind):
            lines.append(f"### {kind}")
            for n in by_kind[kind]:
                head = f"- **{n['name']}** `{n['id']}`{_src(n)}{_flags(n)}"
                if n["summary"]:
                    head += f": {n['summary']}"
                lines.append(head)
                if n["details"]:
                    lines.append(f"  - {_details(n['details'])}")
                rel = defaultdict(list)
                for e in out_edges[n["id"]]:
                    label = name(e["dst"])
                    if e["type"] == "uses" and e["details"].get("action"):
                        label += f" ({e['details']['action']})"
                    rel[e["type"]].append(label)
                for et, targets in rel.items():
                    lines.append(f"  - {et.replace('_', ' ')}: {', '.join(targets)}")
            lines.append("")
    other = [e for e in out_edges[svc["id"]] if e["type"] not in ("exposes", "contains", "holds", "depends_on", "writes_to")]
    if other:
        lines.append("## Other links")
        for e in other:
            lines.append(f"- {e['type']} {name(e['dst'])}{_edge_label(e)}")
    return "\n".join(lines).rstrip() + "\n"


def l2_index() -> str:
    svcs = store.services()
    if not svcs:
        return "No Level 2 maps yet."
    return "\n".join(f"- {s['name']} ({s['kind']}): {s['node_count']} nodes{' (incomplete)' if s['incomplete'] else ''}"
                     for s in svcs)
