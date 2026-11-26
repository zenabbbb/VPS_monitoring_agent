"""Drive a running vpsmon (with tests/e2e/mocks.py) through setup, a full build, undo and MCP.

Usage: python tests/e2e/drive.py <ssh private key file> <codebase path>
"""
from __future__ import annotations

import json
import sys
import time

import httpx

BASE = "http://127.0.0.1:8080"


def main() -> None:
    key = open(sys.argv[1]).read()
    code = sys.argv[2]
    c = httpx.Client(base_url=BASE, timeout=120)
    assert c.get("/api/setup/status").json()["needs_setup"]
    assert c.get("/api/vps").status_code == 409

    print("test-ssh:", c.post("/api/setup/test-ssh", json={"ip": "127.0.0.1", "port": 2222, "user": "monitor", "private_key": key}).json())
    print("test-prom:", c.post("/api/setup/test-prometheus", json={"url": "http://127.0.0.1:9103"}).json())
    print("test-jev:", c.post("/api/setup/test-jev", json={"url": "http://127.0.0.1:9102"}).json())
    print("test-llm:", c.post("/api/setup/test-llm", json={"model": "openai/mock", "api_key": "x", "base_url": "http://127.0.0.1:9101/v1"}).json())

    r = c.post("/api/setup", json={
        "admin": {"username": "admin", "password": "correct-horse-1"},
        "config": {"codebase_path": code, "access_mode": "read_write",
                   "vps": [{"name": "vps-1", "ip": "127.0.0.1", "port": 2222, "user": "monitor", "notes": "test box"}],
                   "llm": {"model": "openai/mock", "base_url": "http://127.0.0.1:9101/v1", "context_window": 200000},
                   "prometheus_url": "http://127.0.0.1:9103", "jev": {"url": "http://127.0.0.1:9102"}},
        "secrets": {"llm_api_key": "x", "ssh_keys": {"vps-1": key}}})
    print("setup:", r.status_code, r.text[:200])
    assert r.status_code == 200
    assert c.get("/api/auth/me").json()["username"] == "admin"

    time.sleep(2)
    print("repo:", c.get("/api/repo/status").json())
    run = c.post("/api/runs", json={"kind": "initial"}).json()
    print("run:", run)
    for _ in range(120):
        run = c.get(f"/api/runs/{run['id']}").json()
        if run["status"] != "running":
            break
        time.sleep(1)
    print("run end:", run)
    for e in c.get(f"/api/runs/{run['id']}/events").json():
        txt = json.dumps(e["content"])
        print(f"  [{e['type']}] {txt[:220]}")
    assert run["status"] == "done", run

    print(c.get("/api/graph/system").json()["markdown"])
    print(c.get("/api/graph/services/api").json()["markdown"])
    print("summaries:", [s["scope"] for s in c.get("/api/summaries").json()])
    sugg = c.get("/api/log-suggestions").json()
    print("suggestions:", sugg)
    for s in sugg:
        d = c.get(f"/api/log-suggestions/{s['id']}").json()
        print(f"  #{s['id']} {d['status']} jev={d['jev']} block={d['block_reason']}\n  diff={d['diff']}")
    changes = c.get("/api/changes").json()
    print("changes:", changes)
    applied = [ch for ch in changes if ch["status"] == "applied"]
    assert applied, "expected an applied change"
    undo = c.post(f"/api/changes/{applied[0]['id']}/undo").json()
    print("undo:", undo["status"], undo.get("undo_output", "")[:300])

    tok = c.post("/api/mcp-tokens", json={"name": "test"}).json()["token"]
    m = httpx.Client(base_url=BASE, timeout=30, headers={"Authorization": f"Bearer {tok}",
                                                         "Accept": "application/json, text/event-stream"})
    assert httpx.post(BASE + "/mcp", json={}).status_code == 401
    init = m.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
    print("mcp init:", init.status_code, init.text[:200])
    tools = m.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    print("mcp tools:", [t["name"] for t in tools.json()["result"]["tools"]])
    for name, args in (("get_system_summary", {}), ("list_log_suggestions", {}), ("list_changes", {}),
                       ("approve_continue", {"run_id": 1, "extra_tokens": 10})):
        r = m.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": name, "arguments": args}})
        print(f"mcp {name}:", r.json()["result"]["content"][0]["text"][:300].replace("\n", " | "))
    print("E2E OK")


if __name__ == "__main__":
    main()
