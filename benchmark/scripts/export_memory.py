"""Save everything vpsmon's memory holds (graphs, summaries, log suggestions, runs, investigations) to a folder.
Usage: python export_memory.py <out_dir>"""
import json
import os
import sys
import urllib.parse

import vm

out = sys.argv[1]
raw = os.path.join(out, "raw")
os.makedirs(raw, exist_ok=True)
vm.login()


def get(path, name):
    x = vm.call("GET", path)
    with open(os.path.join(raw, name + ".json"), "w", encoding="utf-8") as f:
        json.dump(x, f, indent=1, ensure_ascii=False)
    return x


def get_text(path):
    req = vm.urllib.request.Request(vm.BASE + path)
    with vm.opener.open(req, timeout=60) as r:
        return r.read().decode("utf-8")


system = get("/api/graph/system", "graph-system")
services = get("/api/graph/services", "graph-services")
summaries = get("/api/summaries", "summaries")
sugg = get("/api/log-suggestions", "log-suggestions")
runs = get("/api/runs", "runs")
get("/api/repo/status", "repo-status")
invs = vm.call("GET", "/api/investigations")
with open(os.path.join(raw, "investigations.json"), "w", encoding="utf-8") as f:
    json.dump(invs, f, indent=1, ensure_ascii=False)

svc_md = []
for s in services:
    d = get(f"/api/graph/services/{urllib.parse.quote(s['name'], safe='')}", "graph-service-" + s["name"].replace(" ", "_").replace("(", "").replace(")", ""))
    svc_md.append(d.get("markdown") or json.dumps(d, indent=1, ensure_ascii=False))
for r in (runs if isinstance(runs, list) else runs.get("runs", [])):
    get(f"/api/runs/{r['id']}/events", f"run-{r['id']}-events")
for i in (invs if isinstance(invs, list) else invs.get("investigations", [])):
    get(f"/api/investigations/{i['id']}", f"investigation-{i['id']}")

sugg_md = get_text("/api/log-suggestions/export.md")
with open(os.path.join(out, "log-suggestions.md"), "w", encoding="utf-8") as f:
    f.write(sugg_md)

L = ["# vpsmon memory after the first full build\n",
     "Everything the memory agent built, saved before the graph is rebuilt. Raw API answers are in `raw/`.\n",
     "## Runs\n"]
for r in (runs if isinstance(runs, list) else runs.get("runs", [])):
    L.append(f"- run {r.get('id')}: {r.get('kind')} {r.get('status')}, tokens {r.get('tokens_used')} / {r.get('token_budget')}, "
             f"{r.get('started_at')} to {r.get('ended_at')}")
L.append("\n## Summaries\n")
for s in summaries:
    L.append(f"### {s.get('scope')}\n\n{s.get('content', '').strip()}\n")
L.append("\n## Level 1 system map\n\n" + (system.get("markdown") or "").strip() + "\n")
L.append("\n## Level 2 service maps\n")
for m in svc_md:
    L.append(m.strip() + "\n")
L.append("\n## Log suggestions\n\n" + sugg_md.strip() + "\n")
with open(os.path.join(out, "MEMORY.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(L))
print("ok", len(services), "service maps,", len(summaries), "summaries,", len(sugg), "log suggestions")
