"""Mock services for an end-to-end run without real keys:
- a scripted OpenAI-compatible LLM (use model 'openai/mock' with base_url http://127.0.0.1:9101/v1)
- a fake OpenJev helper on :9102 (POST /v1/systemone)
- a fake Prometheus on :9103

Run: python tests/e2e/mocks.py
"""
from __future__ import annotations

import json
import threading
import time

import uvicorn
from fastapi import FastAPI, Request

CONF = "/etc/fakesvc/app.conf"
PATCH = """diff --git a/api/main.py b/api/main.py
--- a/api/main.py
+++ b/api/main.py
@@ -1,5 +1,9 @@
+import logging
+log = logging.getLogger("api")
+
 def get_orders(user_id):
     rows = db.query("SELECT * FROM orders WHERE user_id = %s", user_id)
+    log.info("orders fetched", extra={"user_id": user_id, "count": len(rows)})
     return rows


"""


def call(_tool, **args):
    return {"name": _tool, "args": args}


SCRIPT = [
    [call("update_plan", items=[{"step": "discover", "status": "in_progress"}, {"step": "graph", "status": "pending"},
                                {"step": "logs", "status": "pending"}, {"step": "summaries", "status": "pending"}])],
    [call("list_dir", path=".", depth=2), call("ssh_read", vps="vps-1", command="cat /etc/os-release"),
     call("ssh_read", vps="vps-1", command=f"cat {CONF}"), call("prometheus_query", kind="targets"),
     call("ssh_read", vps="vps-1", command="cat /var/log/syslog"), call("grep", pattern="def ", glob="*.py")],
    [call("graph_upsert_node", id="host:vps-1", type="host", kind="vps", name="vps-1", summary="Test server",
          details={"os": "Debian", "runs_apps_with": "plain"}),
     call("graph_upsert_node", id="svc:api", type="service", kind="backend", name="api", summary="Orders API",
          details={"code_folder": "api/", "language": "python", "logs": ["app log: /var/log/fakesvc/app.log"]}),
     call("graph_upsert_node", id="proc:api", type="process", kind="linux_process", name="api", details={"ports": [8000]})],
    [call("graph_upsert_edge", src="proc:api", dst="host:vps-1", type="runs_on"),
     call("graph_upsert_edge", src="proc:api", dst="svc:api", type="part_of"),
     call("graph_upsert_node", id="api:route:GET /orders", type="entry_point", kind="backend_route", name="GET /orders",
          service="api", summary="List a user's orders", source_file="api/main.py", source_line=1,
          details={"method": "GET", "path": "/orders", "handler": "get_orders"}),
     call("graph_upsert_node", id="api:table:orders", type="resource", kind="table", name="orders", service="api"),
     call("graph_upsert_node", id="api:log:app", type="resource", kind="log_source", name="app log", service="api",
          details={"path": "/var/log/fakesvc/app.log", "default": True})],
    [call("graph_upsert_edge", src="svc:api", dst="api:route:GET /orders", type="exposes"),
     call("graph_upsert_edge", src="api:route:GET /orders", dst="api:table:orders", type="uses", details={"action": "read"}),
     call("graph_upsert_edge", src="svc:api", dst="api:log:app", type="writes_to")],
    [call("suggest_config_log", vps="vps-1", service="api", title="Log request duration",
          reason="Slow-request investigations need per-request time.",
          commands=[f"echo 'log_request_time = on' | sudo tee -a {CONF}"],
          explanation=f"Appends the line 'log_request_time = on' to {CONF}. Nothing else.",
          test_command=f"grep -q log_request_time {CONF}", health_check_command=f"test -f {CONF}"),
     call("suggest_code_log", service="api", title="Log order fetches", reason="Shows slow or empty order queries.",
          patch=PATCH)],
    [call("write_summary", scope="api", content="Orders API. GET /orders reads the orders table."),
     call("write_summary", scope="system", content="One server (vps-1) runs the api service.")],
    [call("update_plan", items=[{"step": s, "status": "done"} for s in ("discover", "graph", "logs", "summaries")])],
    None,  # final message
]

llm = FastAPI()


@llm.post("/v1/chat/completions")
async def chat(req: Request):
    body = await req.json()
    msgs = body["messages"]
    if msgs and "Write a compact summary" in str(msgs[-1].get("content")):
        return _resp({"role": "assistant", "content": "summary of progress"}, body)
    step = sum(1 for m in msgs if m["role"] == "assistant")
    if step >= len(SCRIPT) or SCRIPT[step] is None:
        return _resp({"role": "assistant", "content": "Done: built the graph, 2 summaries, 2 log suggestions."}, body)
    calls = [{"id": f"call_{step}_{i}", "type": "function",
              "function": {"name": c["name"], "arguments": json.dumps(c["args"])}} for i, c in enumerate(SCRIPT[step])]
    return _resp({"role": "assistant", "content": f"step {step}", "tool_calls": calls}, body)


def _resp(message, body):
    prompt = len(json.dumps(body["messages"])) // 4
    return {"id": "x", "object": "chat.completion", "created": int(time.time()), "model": body.get("model", "mock"),
            "choices": [{"index": 0, "message": message,
                         "finish_reason": "tool_calls" if message.get("tool_calls") else "stop"}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": 50, "total_tokens": prompt + 50}}


jev = FastAPI()


@jev.get("/v1/version")
def jev_version():
    return {"model": "mock-jev"}


@jev.post("/v1/systemone")
async def systemone(req: Request):
    body = await req.json()
    answers = {}
    for k, q in body["questions"].items():
        if q["type"] == "noul":
            good = k in ("matches", "only_logging")
            answers[k] = {"type": "noul", "noul": 0.97 if good else 0.02}
        else:
            answers[k] = {"type": "choice", "choice": "safe_config_change",
                          "probabilities": {"read_only": 0.03, "safe_config_change": 0.95, "risky": 0.015, "destructive": 0.005}}
    return {"id": "mock", "model": "mock", "answers": answers}


prom = FastAPI()


@prom.get("/api/v1/targets")
def targets():
    return {"status": "success", "data": {"activeTargets": [
        {"labels": {"job": "api", "instance": "127.0.0.1:8000"}, "health": "up"}]}}


@prom.get("/api/v1/label/__name__/values")
def names():
    return {"status": "success", "data": ["http_requests_total", "up"]}


@prom.get("/api/v1/query")
def query():
    return {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": {"instance": "127.0.0.1:8000", "job": "api"}, "value": [0, "1"]}]}}


def serve(app, port):
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    for a, p in ((llm, 9101), (jev, 9102), (prom, 9103)):
        threading.Thread(target=serve, args=(a, p), daemon=True).start()
    while True:
        time.sleep(3600)
