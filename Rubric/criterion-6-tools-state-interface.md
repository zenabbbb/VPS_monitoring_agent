**Runs used as references**

| Run | What it is | Where the data is | Used in |
|---|---|---|---|
| Live dashboard, 2026-12-04 | Screenshots taken from the running system | `docs/screenshots/` | §1 (screenshots) |
| B2 | Main run, 2026-12-03: 6 bugs already in the code before the memory build, 11 investigations | `benchmark/results/B2/` | §1 (the tool-call table: investigation 3) |
| Round C | 11 new bugs, each deployed as a new release, 2026-12-02/03: 11 investigations + 11 memory updates | branch `hotel-test-roundd-c`, `testing/hotel-round-c/results/vpsmon/` | §3.1 (C11, broken report) |

---

### What the user sees

vpsmon has a web dashboard. Screenshots from the live test system (2026-12-04), in `docs/screenshots/`:

| Screenshot | What the user sees |
|---|---|
| `2-investigations-list.jpg` | Every investigation: status (running, done, stopped), verdict, confidence, who started it (a person or Alertmanager), title, services. |
| `3-report-bug-B.jpg` | One report: verdict "Root cause found", confidence 93%, the question, run time (1 min 22 s), tokens used against the budget, the summary, and a Retry button. |
| `4-report-evidence.jpg` | The evidence list: each item has its source (code, log), a "checked" tag and the ref of the tool result it comes from (E20, E21, E29). |
| `5-memory-used-and-tool-calls.jpg` | What the agent used from memory, with a box to tick what is wrong, and the live event list with each tool call (here `submit_report`). |
| `1-graph.jpg` | The system map the memory agent built (hosts, processes, services, jobs). |
| `6-stopped-investigation.jpg` | An investigation that ended without a report: "Nothing here yet", the tokens it used, and Retry. |

The same reports are also available to the developer's own coding agent through vpsmon's MCP server
(`list_reports`, `get_report`, `give_feedback`).

### A tool call

Bug B in B2, investigation 3 (`benchmark/results/B2/invs/inv-3.json`). The customer question "Customers say the
'cheapest hotels' recommendation shows expensive hotels" came in at 12:54:39; the agent made 28 tool calls in
2 minutes. The first ones:

| Time (UTC) | Tool | Arguments | What it returned |
|---|---|---|---|
| 12:54:48 | `playbook` | `app-process` | the steps for an app that misbehaves |
| 12:54:48 | `graph_query` | `service_map`, `hotel recommendation` | the service's Level 2 map from memory, ref E17 |
| 12:54:48 | `graph_query` | `service_map`, `hotel frontend` | the frontend's map, ref E18 |
| 12:54:51 | `read_file` | `services/recommendation/server.go` | the code with line numbers, ref E20 |
| 12:54:51 | `read_file` | `cmd/recommendation/db.go` | the seed data, ref E19 |
| 12:54:59 | `read_file` | `services/frontend/server.go`, lines 290–369 | the frontend handler, ref E21 |

Its last call (12:56:38) was `submit_report` with the verdict, the evidence refs and the fix. The dashboard shows every one of
these calls, with its arguments and result, under "Events".

The full trace of every call is saved in `benchmark/results/<run>/invs/inv-N.json`.

---


### 2.1 Contracts: how the parts talk

Each tool the agent can use has a fixed input and output, written as a JSON schema in `vpsmon/monitor/tools.py` and
described in `DESIGN.md` §6b.

- **Example tool, `read_log`.** Input: server, log source (file, journal or container), time window
  (`since`/`until` or `around`), pattern, level, `last`, mode (lines, count, patterns, size). Output: the log's
  size, last write and time range first, then the matching lines, then a ref (`[ref E29]`).
- **Every reading tool** ends its result with a ref (`E1`, `E2`, ...). The report can only cite these refs.
- **The report (`submit_report`).** Required: `verdict` (root_cause, likely_cause, insufficient_evidence or
  infrastructure), `confidence`, `title`, `summary`, `evidence`, `recommendation`, `services`. Each evidence item
  needs a `ref` and a `detail`, and may add a short `quote` copied from that result.
- **The dashboard and MCP** read the same investigation object (`docs/API.md`, "Investigation object"): status
  (queued, running, done, failed, stopped), verdict, confidence, summary, evidence, recommendation, tokens, error,
  memory used.

### 2.2 Validation: what gets checked

- **Tool input.** Unknown tool → "ERROR: unknown tool". Broken JSON → "ERROR: bad JSON arguments" with the
  position. Wrong arguments → "ERROR: wrong arguments". The error goes back to the agent, which can try again
  (`vpsmon/monitor/tools.py`, `call()`).
- **Server commands.** Every command passes a code safety check (allowlist, never-allowed list, secret files
  blocked), then Jev. The monitoring agent has no write tools at all.
- **The report.** A ref that is not a result of this investigation, a web result used as evidence, or a root cause
  with no checked evidence sends the report back with what to fix (at most twice). After that it is saved, with
  unchecked items marked "not checked" and a root cause with nothing checked lowered to "likely cause". Plan steps
  marked done need a ref. A report with no playbook needs a reason.
- **What the user sees.** Each evidence item shows its source and a "checked" tag (screenshot 4). The quote check
  also shows "quote not found" when a quote does not match its output exactly. In screenshot 4 this is a false
  alarm: `read_file` puts line numbers in front of each line, and the agent quotes the code without them. We look at
  this fault under criterion 7.

Tests: `test_bad_refs_are_sent_back_twice_then_saved_marked`, `test_root_cause_without_checked_evidence_is_lowered`,
`test_web_results_are_hints_not_evidence`, `test_plan_items_need_refs_and_land_in_the_report`,
`test_no_playbook_sends_the_report_back_once_then_saves`, `test_tools_are_read_only`,
`test_read_log_commands_pass_the_allowlist`, `test_recursive_secret_hunt_refused`.

### 2.3 Error behaviour: what happens when something fails

| What fails | What vpsmon does | What the user sees | Test |
|---|---|---|---|
| The model call fails | investigation ends | status `failed`, the error text, **Retry** (same question, alerts and budget) | `test_model_error_fails_then_retry` |
| vpsmon restarts mid-run | running ones marked failed, queued ones start again | `failed: vpsmon restarted`, Retry | `test_stop_and_recover` |
| The budget runs out | the last call may only submit the report; if none, vpsmon saves one itself | a report with verdict "not enough evidence" and the agent's last message | `test_budget_forces_report_then_auto_report` |
| The agent stops without a report | 2 reminders, then vpsmon saves one itself | a report with verdict "not enough evidence" | `test_nudges_then_auto_report` |
| A person stops it | investigation ends | status `stopped`, tokens used, Retry (screenshot 6) | `test_stop_and_recover` |
| A log is too big or unreadable | refused with the reason, or retried with `sudo -n` | the agent gets the reason and adjusts | `test_size_first_and_big_unfiltered_refused`, `test_permission_denied_retries_with_sudo` |

Nothing is lost silently: every end state is saved and shown.

### 2.4 Memory: what is kept and for how long

| What | Scope | Who writes it | How the agent uses it |
|---|---|---|---|
| Level 1 map and `system.md` | the whole system, shared by all investigations | the memory agent (full build, then an update run after each code change) | always in the prompt at the start |
| Level 2 service maps and summaries | one per service, shared | the memory agent; the monitoring agent can fix graph entries | `graph_query` (screenshot 5: "Service map: hotel-recommendation") |
| Cheatsheet | notes kept between investigations | the monitoring agent; users can read and edit them | `cheatsheet_search` at the start of a new topic |
| Everything else (tool results, plan, refs) | one investigation only | the monitoring agent | gone when the investigation ends; the trace is kept |

The prompt tells the agent to confirm what memory says against the live system before relying on it. The user can
flag wrong memory: the report lists what the agent used from memory, with a box to tick what is wrong (screenshot
5), and the ticked entries are flagged (`test_feedback_flags_memory`). Everything is stored in vpsmon's SQLite
database on the main server.

---


### 3.1 round C, C11

`testing/hotel-round-c/results/vpsmon/C11/investigation.json` (branch `hotel-test-roundd-c`).

| Time (UTC) | What happened |
|---|---|
| 2026-12-03 15:54:56 | After 622k tokens of work the agent found the cause and called `submit_report`. Its JSON was broken: a missing comma at character 3148. |
| 15:54:56 | vpsmon refused it: `ERROR: bad JSON arguments: Expecting ',' delimiter: line 1 column 3149 (char 3148)`. Nothing broken was saved. |
| 15:55:00 | The next model call failed at the provider: `BadRequestError ... LiteLLM Retried: 3 times`. |
| End state | Status `failed`, with that error text. The dashboard shows it with a **Retry** button. |

**What the user saw:** a clear failure with the reason and a way to retry. This is a recoverable error, not a crash
or a hang, and no wrong report was shown. **What was lost:** the agent's finding, which existed only in the broken
report. Because the user got no answer, C11 is graded **missed** (criterion 5). **Fix to make:** when
`submit_report` fails, retry it and keep the draft so the dashboard can show it (`reports/round-c.html`, section 5).

