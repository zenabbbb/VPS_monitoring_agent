# VPS Monitor HTTP API (used by the dashboard)

All routes are under `/api`. JSON in and out. Auth is a session cookie (`vpsmon_session`, HttpOnly) set by `/api/auth/login`.
Any route other than `/api/setup/*` and `/api/auth/login` returns `401 {"detail": "..."}` when not logged in.
Before setup is done, every route except `/api/setup/*` returns `409 {"detail": "setup_required"}`.
Errors: `{"detail": "<message>"}` with a 4xx/5xx status.
Times are ISO 8601 UTC strings.

## Setup (first run)

`GET /api/setup/status` → `{"needs_setup": true}`

`POST /api/setup/test-ssh`
```json
{"ip": "1.2.3.4", "port": 22, "user": "monitor", "private_key": "-----BEGIN OPENSSH PRIVATE KEY-----..."}
```
→ `{"ok": true, "output": "Linux vps-1 6.1.0 ... x86_64", "docker_access": true}` or `{"ok": false, "error": "..."}`

`POST /api/setup/test-prometheus` `{"url": "http://10.0.0.5:9090"}` → `{"ok": true, "targets": 12}` or `{"ok": false, "error": "..."}`

`POST /api/setup/test-jev` `{"url": "http://gpu:3000", "token": "..."}` → `{"ok": true, "version": "..."}` or `{"ok": false, "error": "..."}`

`POST /api/setup/test-llm` `{"model": "anthropic/claude-opus-5-5", "api_key": "...", "base_url": null}` → `{"ok": true}` or `{"ok": false, "error": "..."}`

`POST /api/setup` (only works while needs_setup is true)
```json
{
  "admin": {"username": "alice", "password": "at least 10 chars"},
  "config": {
    "codebase_path": "/srv/app",
    "access_mode": "read_only",
    "vps": [{"name": "vps-1", "ip": "1.2.3.4", "port": 22, "user": "monitor", "notes": "db server"}],
    "llm": {"model": "anthropic/claude-opus-5-5", "base_url": null, "context_window": null},
    "limits": {"investigation_max_tokens": 2000000, "memory_max_tokens": 3000000},
    "prometheus_url": "http://10.0.0.5:9090",
    "jev": {"url": "http://gpu:3000"},
    "repo": {"extra_excludes": ["data/"]},
    "ssh": {"extra_read_commands": []}
  },
  "secrets": {
    "llm_api_key": "...",
    "brave_api_key": "...",
    "jev_token": "...",
    "ssh_keys": {"vps-1": "-----BEGIN OPENSSH PRIVATE KEY-----..."}
  }
}
```
→ `{"ok": true}` and logs the admin in (sets cookie). `access_mode` is `"read_only"` or `"read_write"`.
The wizard must explain the two modes:
- read_only: the agent only looks. Log suggestions are shown, never applied.
- read_write: the agent may apply config log changes on servers by itself, with no human approval, if our command check and Jev both pass. The SSH user then needs sudo. Every change is logged and can be undone.

## Auth and users (all users have equal rights)

- `POST /api/auth/login` `{"username","password"}` → `{"username": "alice"}`
- `POST /api/auth/logout` → `{"ok": true}`
- `GET /api/auth/me` → `{"username": "alice"}`
- `GET /api/users` → `[{"id": 1, "username": "alice", "created_at": "..."}]`
- `POST /api/users` `{"username","password"}` → user
- `DELETE /api/users/{id}` → `{"ok": true}` (cannot delete yourself)
- `POST /api/users/{id}/password` `{"password"}` → `{"ok": true}`

## Settings

`GET /api/settings` → the full config (same shape as setup `config`, plus all defaults filled in) plus `"secrets_set"`:
```json
{
  "config": {
    "codebase_path": "/srv/app",
    "access_mode": "read_only",
    "vps": [...],
    "llm": {"model": "...", "base_url": null, "context_window": null},
    "limits": {"investigation_max_tokens": 2000000, "memory_max_tokens": 3000000},
    "prometheus_url": "...",
    "jev": {"url": "...", "thresholds": {"matches_explanation_min": 0.9, "risky_max": 0.1, "outside_scope_max": 0.1,
             "code_only_logging_min": 0.9, "code_changes_behavior_max": 0.1, "code_logs_sensitive_max": 0.1}, "max_attempts": 3},
    "repo": {"quiet_minutes": 5, "extra_excludes": [], "max_file_size_kb": 2048},
    "ssh": {"extra_read_commands": [], "command_timeout_s": 30},
    "agent": {"compaction_threshold": 0.75, "system_md_max_chars": 6000, "script_timeout_s": 60}
  },
  "secrets_set": {"llm_api_key": true, "brave_api_key": true, "jev_token": false, "ssh_keys": {"vps-1": true}}
}
```
`PUT /api/settings` body `{"config": {...full config...}}` → same as GET. Validation errors → 422.
`PUT /api/settings/secrets` body: any subset of `{"llm_api_key","brave_api_key","jev_token","ssh_keys": {"vps-1": "..."}}`. Empty string deletes. → `{"secrets_set": {...}}`

`extra_read_commands` are regexes matched against a whole simple command (e.g. `^redis-cli INFO$`).

## Servers (VPS)

`GET /api/vps` →
```json
[{"name": "vps-1", "ip": "1.2.3.4", "notes": "...", "ssh_ok": true, "ssh_error": null, "checked_at": "...",
  "prometheus_up": {"up": 3, "down": 0}, "os": "Debian 12", "last_discovery": "..."}]
```
`POST /api/vps/{name}/check` → one item of the list above (runs the check now).

## Graph

Node: `{"id": "svc:api", "level": 1, "service": "api" | null, "type": "service", "kind": "backend", "name": "api",
"summary": "...", "details": {...any JSON...}, "source_file": "api/main.py" | null, "source_line": 12 | null,
"flagged": false, "incomplete": false, "updated_at": "..."}`

Edge: `{"id": 4, "src": "proc:api-1", "dst": "host:vps-2", "type": "runs_on", "details": {...}}`

- `GET /api/graph/system` → `{"markdown": "...", "nodes": [...L1 nodes], "edges": [...L1 edges]}`
- `GET /api/graph/services` → `[{"name": "api", "summary": "...", "node_count": 42, "incomplete": false}]`
- `GET /api/graph/services/{name}` → `{"markdown": "...", "nodes": [...], "edges": [...]}` (Level 2 of that service)
- `GET /api/graph/nodes/{id}` (id is URL-encoded) → `{"node": {...}, "edges_out": [...], "edges_in": [...]}`
- `GET /api/graph/search?q=orders` → `[node, ...]` (max 50)

## Summaries

- `GET /api/summaries` → `[{"scope": "system" | "<service name>", "content": "markdown", "updated_at": "..."}]`

## Log suggestions

Item:
```json
{"id": 7, "kind": "config" | "code", "status": "proposed" | "blocked" | "applied" | "failed" | "undone",
 "title": "Log request time in nginx", "vps": "vps-1" | null, "service": "web", "reason": "why this log helps",
 "created_at": "...", "updated_at": "..."}
```
- `GET /api/log-suggestions?status=&kind=` → `[item, ...]` (no heavy fields)
- `GET /api/log-suggestions/{id}` → item plus:
  `"commands": ["..."] | null, "explanation": "...", "effects": {...parsed effects...} | null, "diff": "unified diff" | null,
   "patch": "git patch text" | null, "jev": {"scores": {...}, "passed": true, "reasons": ["..."]} | null,
   "block_reason": "..." | null, "change_ids": [3]`
- `GET /api/log-suggestions/export.md` → markdown file download
- `GET /api/log-suggestions/{id}/patch` → `.patch` file download (code kind only)

## Changes (activity log of writes on servers)

Item: `{"id": 3, "suggestion_id": 7, "vps": "vps-1", "service": "web", "status": "applied" | "failed" | "restored" | "undone",
"created_at": "...", "undone_at": null, "summary": "Edit /etc/nginx/nginx.conf, reload nginx"}`
- `GET /api/changes` → `[item]`
- `GET /api/changes/{id}` → item plus `"commands": [...], "effects": {...}, "diff": "...", "jev": {...}, "output": "...", "backups": {"/etc/nginx/nginx.conf": "/etc/nginx/nginx.conf.bak-20261126T140000"}, "undo_output": null`
- `POST /api/changes/{id}/undo` → the updated item (status `undone`)

## Agent runs

Run: `{"id": 5, "kind": "initial" | "update" | "manual", "status": "running" | "paused" | "done" | "failed" | "stopped",
"tokens_used": 120000, "token_budget": 3000000, "started_at": "...", "ended_at": null, "from_commit": "abc" | null,
"to_commit": "def" | null, "error": null, "pause_reason": null | "token_limit"}`

- `GET /api/runs` → `[run]` (newest first)
- `GET /api/runs/{id}` → run
- `GET /api/runs/{id}/events?after=<event id>` → `[{"id": 10, "ts": "...", "type": "assistant" | "tool_call" | "tool_result" | "info" | "error" | "compaction", "content": {...}}]`
  - assistant: `{"text": "..."}`; tool_call: `{"name": "grep", "args": {...}}`; tool_result: `{"name": "grep", "result": "text (may be long, truncate in UI)", "is_error": false}`; info/error: `{"message": "..."}`; compaction: `{"summary": "..."}`
- `POST /api/runs` `{"kind": "initial" | "update"}` → run (409 if one is running)
- `POST /api/runs/{id}/continue` `{"extra_tokens": 1000000}` → run (only when paused)
- `POST /api/runs/{id}/stop` → run
- `GET /api/banner` → `{"paused_runs": [run, ...]}` — the dashboard shows a banner on every page when this is non-empty:
  "Graph build paused at X of Y tokens. Continue with N more tokens?" with an input (default = memory_max_tokens) and a Continue button.

## Code copy

- `GET /api/repo/status` → `{"last_commit": {"sha": "...", "message": "2026-11-26 14:00", "time": "..."} | null, "last_sync": "...", "pending_since": "..." | null, "watching": true}`
- `POST /api/repo/sync` → same (copy + commit now)

## MCP tokens

- `GET /api/mcp-tokens` → `[{"id": 1, "name": "alice laptop", "can_approve_continue": false, "created_at": "...", "last_used_at": null}]`
- `POST /api/mcp-tokens` `{"name", "can_approve_continue": false}` → `{"id": 1, "token": "vpsm_...(shown once)", ...}`
- `DELETE /api/mcp-tokens/{id}` → `{"ok": true}`
- MCP endpoint for agents: `https://<host>/mcp`, header `Authorization: Bearer <token>`.
