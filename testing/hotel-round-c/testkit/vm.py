"""Tiny vpsmon API client for the test (logs in as 'tester' through the SSH tunnel).

  python vm.py runs                      list memory-agent runs
  python vm.py run <id>                  one run
  python vm.py build                     start a full memory build
  python vm.py invs                      list investigations
  python vm.py inv <id>                  one investigation (detail, JSON)
  python vm.py ask "<question>"          start an investigation from a question
  python vm.py stop-inv <id>             stop an investigation
  python vm.py save-inv <id> <file>      save detail + events as JSON
  python vm.py save-run <id> <file>      save run + events as JSON
  python vm.py get <path>                raw GET
"""
import http.cookiejar
import json
import os
import sys
import urllib.request

BASE = os.environ.get("VPSMON_URL", "http://localhost:18080")
HERE = os.path.dirname(os.path.abspath(__file__))

jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with opener.open(req, timeout=60) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def login():
    pw = open(os.path.join(HERE, ".tester-pass")).read().strip()
    call("POST", "/api/auth/login", {"username": "tester", "password": pw})


def events(kind, i):
    out, after = [], 0
    while True:
        page = call("GET", f"/api/{kind}/{i}/events?after={after}")
        if not page:
            return out
        out += page
        after = page[-1]["id"]


def main(a):
    login()
    cmd = a[0]
    if cmd == "runs":
        for r in call("GET", "/api/runs"):
            print(r["id"], r["kind"], r["status"], r["tokens_used"], "/", r["token_budget"], r["started_at"], r["ended_at"], r.get("pause_reason") or "", r.get("error") or "")
    elif cmd == "run":
        print(json.dumps(call("GET", f"/api/runs/{a[1]}"), indent=1))
    elif cmd == "build":
        print(json.dumps(call("POST", "/api/runs", {"kind": "initial"}), indent=1))
    elif cmd == "invs":
        for x in call("GET", "/api/investigations"):
            print(x["id"], x["trigger"], x["status"], x["verdict"], x["tokens_used"], x["created_at"], (x["title"] or "")[:70])
    elif cmd == "inv":
        print(json.dumps(call("GET", f"/api/investigations/{a[1]}"), indent=1))
    elif cmd == "ask":
        print(json.dumps(call("POST", "/api/investigations", {"question": a[1], "max_tokens": None}), indent=1))
    elif cmd == "stop-inv":
        print(json.dumps(call("POST", f"/api/investigations/{a[1]}/stop"), indent=1))
    elif cmd == "stop-run":
        print(json.dumps(call("POST", f"/api/runs/{a[1]}/stop"), indent=1))
    elif cmd == "save-inv":
        d = call("GET", f"/api/investigations/{a[1]}")
        d["events"] = events("investigations", a[1])
        json.dump(d, open(a[2], "w", encoding="utf-8"), indent=1)
        print("saved", a[2], len(d["events"]), "events")
    elif cmd == "save-run":
        d = call("GET", f"/api/runs/{a[1]}")
        d["events"] = events("runs", a[1])
        json.dump(d, open(a[2], "w", encoding="utf-8"), indent=1)
        print("saved", a[2], len(d["events"]), "events")
    elif cmd == "progress":
        ev = events("runs", a[1])
        calls = [e for e in ev if e["type"] == "tool_call"]
        names = {}
        for e in calls:
            names[e["content"]["name"]] = names.get(e["content"]["name"], 0) + 1
        print(len(ev), "events;", len(calls), "tool calls:", dict(sorted(names.items(), key=lambda x: -x[1])))
        for e in ev:
            c = e["content"]
            if e["type"] in ("info", "error", "compaction"):
                print(e["ts"][11:19], e["type"], (c.get("message") or c.get("summary") or "")[:150].replace("\n", " "))
            elif e["type"] == "tool_call" and c["name"] in ("write_summary", "mark_none"):
                print(e["ts"][11:19], c["name"], json.dumps(c["args"])[:120])
            elif e["type"] == "tool_result" and c.get("is_error"):
                print(e["ts"][11:19], "TOOL ERROR", c["name"], str(c.get("result"))[:150].replace("\n", " "))
    elif cmd == "watch-inv":
        d = call("GET", f"/api/investigations/{a[1]}")
        print(d["status"], d["verdict"], d["tokens_used"], "alerts:", [x["name"] for x in d.get("alerts", [])])
        for e in events("investigations", a[1]):
            c = e["content"]
            if e["type"] == "tool_call":
                arg = c["args"].get("command") or c["args"].get("query") or c["args"].get("name") or c["args"].get("source") or json.dumps(c["args"])
                print(e["ts"][11:19], "CALL", c["name"], str(arg)[:150].replace("\n", " "))
            elif e["type"] == "assistant" and c.get("text"):
                print(e["ts"][11:19], "SAYS", c["text"][:300].replace("\n", " "))
            elif e["type"] in ("info", "error"):
                print(e["ts"][11:19], e["type"].upper(), (c.get("message") or "")[:200])
    elif cmd == "get":
        print(json.dumps(call("GET", a[1]), indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
