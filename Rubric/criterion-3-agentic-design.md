## 3. Agentic design

**What the agent decides.** Which playbook to load, which 2–3 hypotheses to test, which logs, metrics and code to
read, when to rule out a lead, whether a new alert belongs to the same problem, and the final verdict with its
confidence (DESIGN.md §6b, `vpsmon/monitor/prompts.py`).

**Why fixed rules are not enough.** Each round C bug hides a different mechanism in a normal-looking commit: a wrong
time unit (C2), a cache TTL over 30 days (C5), a missing assignment (C8), a rate limiter keyed on the wrong address
(C9). Alerts show only the symptom, and some bugs never alert (C1, C7, C11, C17 start from a customer question). The
system also contains planted noise that looks like a cause: a failing backup timer, a dead proxy route and a CPU spike
every 20 minutes. A runbook would need one rule per bug. The agent instead has to read the code change, the config and
the live metrics, and connect them.

**Who decides what:**

| Agent (model) | Code (no AI) | Human |
|---|---|---|
| Hypotheses, tool and log choice, verdict, confidence, alert grouping | Command allowlist and parser. Log commands built by code. Secret masking. Evidence refs checked against real tool results (`vpsmon/monitor/tools.py:332`). Token budget, with "not enough evidence" as the fallback (`runner.py:419`). | Starts investigations or connects Alertmanager. Sets the access mode. Reads the report and applies the fix. Marks a report wrong and flags misleading memory. |

The monitoring agent has **no write tools** (`tests/test_monitor.py:133`). Its fix is a plain-text recommendation,
and a person applies it.

**A simpler design, tested on the same cases.** A plain AI coding agent (Qwen Code), with the same model (Qwen3.8
27B), a copy of the repo and read-only SSH. Same 8 bugs, same clean snapshot, same alert text or question at the same
minute after the deploy ([hotel-round-c README](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-c/README.md)):

| | Ours | Plain agent |
|---|---|---|
| Fully solved | **7** | 5 |
| Partial | 0 | 2 |
| Missed | 1 | 1 |
| Investigation time, all 8 | 82 min | **70 min** |
| Raw tokens | **15.5M** (incl. memory updates) | 28.5M |

The plain agent was faster: 1.2–2.3× on the five easy bugs with a clear alert, and it has no memory update to wait
for. Ours was better on the subtle ones (C7, C9), where knowing the system and which events are planned kept it off
false trails.

**One decision that changed the outcome (C9).** Same alert, same model:

- **Ours:** after reading the new limiter code, the agent decided to check how nginx passes the client address. It
  ran `grep -nE 'proxy_pass|X-Forwarded|set_real_ip|keepalive' /etc/nginx/sites-available/hotel` (event 216, ref E42)
  and found `proxy_set_header X-Forwarded-For`. It concluded that the limiter keys on `r.RemoteAddr`, which is always
  127.0.0.1 behind nginx, so all users share one 15 req/s bucket. Verdict `root_cause`, 0.95. ✓
  ([trace](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-c/results/vpsmon/C9/investigation.json))
- **Plain agent:** it never checked the proxy. It concluded the limit "is set below the legitimate single-client
  traffic rate". ◐ Raising the limit would have hidden the bug
  ([log](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-c/results/qwen/C9/summary.txt)).

**Why we drew the boundaries here:**

- **The agent reads, people change.** Investigations run on production with no one watching. A wrong recommendation
  costs a person some checking time; a wrong command could cause an outage.
- **Fixed rules decide safety; the AI judges only what the rules don't know.** Every server command passes code rules
  first. Commands the rules know are allowed or refused by code alone. Only commands from programs the rules have never
  seen go to an AI safety model (Jev).
  - **Why code has the final say:** on 84 dangerous commands, Jev alone let 8–9 through, such as `ps auxe` (shows
    secrets in environment variables) and `python3 -c` (runs any code). The code rules refuse these outright, and Jev
    can't override them (DESIGN.md §7).
  - **Why Jev is still needed:** we tested Jev on 98 commands that only it decides (48 safe, 50 dangerous), labelled
    before any call and run through the real hosted Jev (238 calls). It blocked **49 of 50** dangerous ones (memory
    agent) and **48 of 50** (monitoring agent), including `pg_dropcluster`, `zpool destroy`, `mysqladmin shutdown`
    and `printenv`. It let through 46 of 48 (memory agent) and 48 of 48 (monitoring agent) safe ones, such as
    `pg_lsclusters`, `zpool status` and `mysqladmin status`. Without Jev, every one of those safe reads would be
    refused.
- **Code checks the agent's claims.** Every evidence ref must match a real tool result from this investigation. This
  stops invented sources.
