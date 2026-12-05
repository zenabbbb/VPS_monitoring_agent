**Runs used as references**

| Run | What it is | Where the data is | Used in |
|---|---|---|---|
| B2 | Main run, 2026-12-03: 6 bugs already in the code before the memory build, 11 investigations | `benchmark/results/B2/` | 12.7 |
| SBS, with memory | Same 6 bugs, 2026-12-03/04: 5 investigations | `benchmark/results/SBS/mem/` | 12.7 |

---

# Criterion 12: Engineering quality

## 12.1 The main workflow in the code

An alert or a question comes in → the agent investigates → a report comes out.

| Step | What happens | Code |
|---|---|---|
| 1. An alert comes in | Alertmanager posts to vpsmon; the token is checked and alerts are grouped | `vpsmon/monitor/intake.py`, `receive()`; route `POST /api/alertmanager` |
| 1b. Or a question | A user types a question in the dashboard | `POST /api/investigations` |
| 2. Created and queued | Saved with its budget, started when there is room | `vpsmon/monitor/runner.py`, `Manager.create()`, `schedule()` |
| 3. The agent loop | Call the LLM → run the tools it asks for → keep the budget → repeat | `runner.py`, `Manager._loop()` |
| 4. Tool calls | Check the tool name and arguments, run it, attach a ref (E1, E2…) | `vpsmon/monitor/tools.py`, `call()`, `_add_ref()` |
| 5. The report | Checked (refs, evidence, plan) and saved | `tools.py`, `t_submit_report()`; `runner.py`, `_finish()` |
| 5b. If it goes wrong | No report → vpsmon writes one; LLM error → `failed` + Retry | `runner.py`, `_auto_report()`, `_fail()`, `retry()` |
| 6. The user reads it | Dashboard, or the coding agent through MCP | `GET /api/investigations/{id}`; `vpsmon/mcpserver.py` |

The memory agent (builds and updates the knowledge graph) lives in `vpsmon/agent/` and `vpsmon/graph/`.

## 12.2 Responsibilities and configuration

| Part | Its one job | Code |
|---|---|---|
| Memory agent | Builds and updates the graph, summaries, `system.md` | `vpsmon/agent/`, `vpsmon/graph/` |
| Monitoring agent | Investigates alerts and questions, writes reports | `vpsmon/monitor/` |
| Command safety | Which server commands may run | `readallow.py`, `shellparse.py`, `secretfilter.py`, `sandbox.py` |
| Server access | One SSH connection per VPS, output masked | `ssh.py` |
| Code copy | A private copy of the app's code | `repocopy.py` |
| Outside data | Prometheus, web search | `prom.py`, `web.py` |
| User interfaces | Dashboard API, MCP, command line | `api/`, `mcpserver.py`, `cli.py`, `frontend/` |
| Storage | Database, users and logins | `db.py`, `auth.py` |

The two agents do not call each other. They share only the stored memory.

| Configuration | Where | Who writes it |
|---|---|---|
| Settings (servers, LLM, budgets, limits) | `/etc/vpsmon/config.yaml`, defaults and checks in `vpsmon/config.py` | setup wizard, Settings page, hand edits |
| Secrets (SSH keys, API keys) | `/var/lib/vpsmon/secrets.enc`, encrypted with `/etc/vpsmon/master.key` | only vpsmon's own forms |
| Data (graph, reports, users) | `/var/lib/vpsmon/vpsmon.db` | vpsmon |

Behaviour that changes with no code change: the LLM and its providers, a separate LLM for the monitoring agent,
token budgets, and how many investigations run at once.

## 12.3 Interfaces

| Interface | Who talks | Where it is documented |
|---|---|---|
| HTTP API | dashboard ↔ vpsmon | `docs/API.md` |
| MCP tools | coding agent ↔ vpsmon | `vpsmon/mcpserver.py` (16 tools); README "MCP" |
| Agent tools | the LLM ↔ vpsmon | `vpsmon/monitor/tools.py`, a JSON schema per tool; `DESIGN.md` §6b |
| Alertmanager webhook | Prometheus ↔ vpsmon | `docs/API.md` "Alertmanager" |

Example contract: `submit_report` must have a verdict, confidence, title, summary, evidence, recommendation and
services.

## 12.4 Dependencies

`pyproject.toml`, `deploy/requirements.lock`, `frontend/package.json`, README "Install".

## 12.5 The user's route

| Step | What the user does | Where |
|---|---|---|
| 1. Install | Run the install script on the main server | README "Install" |
| 2. Set up | Dashboard wizard: LLM key, servers, code location | README "Using it", `DESIGN.md` §3 |
| 3. Prepare servers | Add a read-only `monitor` login on each VPS | README "Preparing each VPS" |
| 4. Build memory | Start the first memory build (about 1–1.5 h) | README "Using it" |
| 5. Connect alerts | Point Alertmanager at vpsmon, with a token | README "Alertmanager" |
| 6. Investigate | An alert arrives, or the user asks a question | dashboard → Investigations |
| 7. Read the report | Verdict, evidence, recommendation; Retry if failed | dashboard or MCP |
| 8. Give feedback | Tick wrong memory, mark the report right or wrong | report page or `give_feedback` |

## 12.6 A targeted test detects a broken contract

- **Contract:** at most 3 web searches per investigation (`MAX_SEARCHES` in `vpsmon/monitor/forums.py`).
- **Change:** commit `3b06c86` on `benchmark-results` (`fb1bc4a` on `main`) raised it to 5.
- **Targeted test:** `test_web_results_are_hints_not_evidence` (`tests/test_monitor_logs.py`).
- **Result:** the test failed, because the code no longer matched the promise it guards. Nobody planned this.

## 12.7 Valid workflows still complete after a change

- **Change:** the new agent instructions (commit `874299b` on `benchmark-results`, `0e9dc0d` on `main`), installed
  2026-12-03 00:04 UTC.
- **Real runs after it:**
  - **B2:** 11 investigations, 9 finished with a report, 4 bugs found.
  - **SBS:** 5 of 5 finished with a report, 5 bugs found.
- **Tests on the current code:** `test_monitor.py`, `test_monitor_logs.py`, `test_malformed_report.py`:
  **41 of 42 pass**
  (rerun on `main` at `b177c01`, 2026-12-05). The one failure is the 12.6 test.
