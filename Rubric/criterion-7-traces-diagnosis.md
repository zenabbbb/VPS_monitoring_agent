**Runs used as references**

| Run | What it is | Where the data is | Used in |
|---|---|---|---|
| B2 | Main run, 2026-12-03: 6 bugs already in the code before the memory build, 11 investigations | `benchmark/results/B2/` | §1 (inv 3), §2.1 (inv 3), §2.2 (inv 6), §3.1, §3.2 |
| Round C | 11 new bugs, each deployed as a new release, 2026-12-02/03: 11 investigations + 11 memory updates | branch `hotel-test-roundd-c`, `testing/hotel-round-c/results/vpsmon/` | §2.3 (C11), §3.1, §3.2 (before the fix) |
| SBS, with memory | Same 6 bugs, 2026-12-03/04: 5 investigations | `benchmark/results/SBS/mem/` | §3.1, §3.2 |
| SBS, without memory | Same alerts and questions at the same moment, no memory (an ablation): 6 investigations | `benchmark/results/SBS/nomem/` | §3.1 (C11) |
| B1 | First run, 2026-12-03: memory build and 1 alert investigation | `benchmark/results/B1/` | §3.2 (graph use after the fix) |

---

vpsmon saves every investigation as a trace: the request, every message of the agent, every tool call with its
arguments, every result with its ref, and the final report, each with a timestamp. The dashboard shows the same
trace live under "Events" (criterion 6, screenshot 5). Each one is exported as JSON.

**Example:** `benchmark/results/B2/invs/inv-3.json` (branch `benchmark-results`), bug B, 74 events. The start:

```
12:54:39  info         queued
12:54:48  agent        "I'll investigate why the 'cheapest hotels' recommendation returns expensive hotels.
                        Starting with the fitting playbook and the service maps."
12:54:48  tool_call    playbook     {"name": "app-process"}
12:54:48  tool_call    graph_query  {"action": "service_map", "service": "hotel recommendation"}
12:54:48  tool_call    graph_query  {"action": "service_map", "service": "hotel frontend"}
12:54:48  tool_result  playbook     "# Playbook: app-process ..."
12:54:48  tool_result  graph_query  "# Service hotel recommendation (Level 2) ..."
12:54:51  agent        "The map points directly at GetRecommendations (services/recommendation/server.go:91)
                        with an in-memory snapshot. Let me read the code."
12:54:51  tool_call    read_file    {"path": "services/recommendation/server.go"}
```

The end:

```
12:56:38  tool_call    submit_report  {"verdict": "root_cause", "confidence": 0.93, "title": "\"Cheapest hotels\"
                                       returns the most expensive: price scoring not inverted ..."}
12:56:38  tool_result  submit_report  "report saved; the investigation is finished."
12:56:38  info         report submitted: root_cause
```

Every trace of every run is in the same format: `benchmark/results/{B1,B2,SBS/mem,SBS/nomem}/invs/inv-N.json` and
`testing/hotel-round-c/results/vpsmon/<bug>/investigation.json`.

---

## 2. Level 3: request → decisions → tool calls → final state

Three traces, each followed from the request to the final state:

| | 2.1 Success: bug B | 2.2 Failure, wrong answer: C11 | 2.3 Failure, run failed: C11 (round C) |
|---|---|---|---|
| **Request** | customer question: "cheapest" shows expensive | customer question: can't book, "already full" | similar question: search shows hotels, booking says "Already reserved" |
| **Model decisions** | memory → read the code → bug visible → confirm live → rule out errors and the next service | data problem? → finds the fallback → finds a second bug → "no hotel is ever full" → drops the fallback → follows the failing bookings to C8 | finds the fallback from the code change and a live log → writes the report |
| **Tool calls** | 28: playbook, graph_query, read_file, ssh_read (curl), promql, submit_report | 171: playbook, grep, read_file, web_search, metrics, logs, ss, submit_report | 123: ssh_read, read_file, read_log, promql, grep, last one a `submit_report` with broken JSON |
| **Final state** | report saved, `root_cause` 0.93, **correct** | report saved, `root_cause` 0.85, **wrong bug** (C8) | status `failed`, no report, Retry offered |

### 2.1 Success trace: bug B (B2, investigation 3)

| Time (UTC) | Decision (the agent's own words, shortened) | Tool calls | What it learned |
|---|---|---|---|
| 12:54:39 | **Request:** "Customers say the 'cheapest hotels' recommendation shows expensive hotels." | | |
| 12:54:48 | "Starting with the fitting playbook and the service maps." | `playbook app-process`, `graph_query` x2 | memory points to `GetRecommendations`, `server.go:91` |
| 12:54:51 | "The map points directly at GetRecommendations. Let me read the code." | `read_file` server.go, db.go | the code and the seed data |
| 12:55:02 | "The core bug is already visible: best() picks the highest score, and for require=price the score is h.HPrice. Let me confirm the customers actually use require=price." | `grep`, `read_file` frontend | the frontend passes `require=price` through |
| 12:55:18 | "I have strong code evidence. Let me confirm the live data." | `ssh_read` curl `require=price` and `require=rate` | live answers match the code |
| 12:56:06 | "API is healthy (5 req/s, 200s, 0 errors): the problem is semantic, not a failure." | `promql` | rules out a crash or error |
| 12:56:08 | "Confirm GetProfiles doesn't re-sort the hotels." | `read_file` profile | rules out the next service |
| 12:56:21 | Plan: scope done (E21), H1 missing negation **confirmed** (E20), H2 seed prices spread (E19), H3 failure or recent change **ruled out** (E34), profile re-sort ruled out (E37) | `update_plan` | every step has a ref |
| 12:56:38 | **Final state:** report saved, `root_cause`, 0.93 | `submit_report` | matches the answer key |

The chain is short because memory took it to the right function in the first step, and every later call either
confirmed the cause or ruled out another one.

### 2.2 Failure trace: bug C11 (B2, investigation 6)

`benchmark/results/B2/invs/inv-6.json` · 171 tool calls, 1.02M tokens, 13:25-14:41 UTC.

**Bug C11.** When availability finds no free hotel, the search shows all nearby hotels anyway, so customers pick a
full hotel and booking fails. **But** bug C8 is live too, and it makes every booking hang at the user check before
"full" can ever happen.

| Time (UTC) | Decision (the agent's own words, shortened) | Tool calls | What it learned |
|---|---|---|---|
| 13:25 (started 13:38) | **Request:** "Some customers say they pick a hotel from the search results and then can't book it because it's already full." | | |
| 13:38 | "This smells like a data-consistency problem between search and reservation." | `playbook`, `grep` frontend | the search and booking code paths |
| 13:38:53 | "Let me read the frontend filter logic precisely." | `read_file frontend/server.go` lines 228-317 | **this range contains the C11 fallback** |
| 13:41:43 | "The seed gives all hotels 200+ rooms, and no_rooms events in the past 24 hours = 0." | metrics and logs | no booking was ever refused for "no rooms" |
| 13:42:26 | **"The frontend's 'show all when availability list is empty' behavior (server.go:294) plus a bug I see in CheckAvailability is the likely culprit."** | | **it found C11 here** |
| 13:49:55 | "Key finding: there's a capacity-key mismatch in CheckAvailability. Let me gather the ground-truth numbers: is any hotel genuinely saturated?" | `read_file` reservation, `web_search` gomemcache, occupancy data | a second, real bug (not in our list); capacities 200-300, at most ~5 rooms booked per hotel-night (E62) |
| 14:13-14:39 | turns to why bookings fail | `read_file frontend` 155-200 (`userCli`), `ss` on vps1 | ~400 growing connections from vps1 to the user service: C8 |
| 14:41:11 | Plan: H1 "hotels genuinely full" **ruled out** (E62); H2 "bookings failing by timeout from the userCli() leak" **confirmed** (E126) | `update_plan` | |
| 14:41:29 | **Final state:** report saved, `root_cause` 0.85, title "Bookings fail with timeout (perceived as 'hotel full'): frontend userCli() leaks a gRPC connection" | `submit_report` | graded **missed** for C11 |

**Where it went wrong.** The agent saw the C11 fallback at 13:42 and called it the likely culprit. It then dropped
it because the live data said no hotel was ever full (H1 ruled out, E62). That data was correct: C8 stops every
booking before the capacity check, so the fallback never fires. The final report explains the complaint with C8,
which fits all the live evidence, and mentions the capacity-key bug, but not the fallback.

**What the trace shows:** this was not a reading or search failure. The agent had the right code in front of it;
it chose live evidence over a code path that the live system could not reach. The cause of the miss is the test
setup (one bug masking another), not a missing tool. This is why C11 cannot be tested fairly while C8 is live
(criterion 5).

### 2.3 Failure trace, run failed: C11 (round C)

`testing/hotel-round-c/results/vpsmon/C11/investigation.json` (branch `hotel-test-roundd-c`).

| Time (UTC) | Decision / event | Tool calls | Result |
|---|---|---|---|
| 2026-12-03 15:26 | **Request:** "Customers say search shows hotels, but when they try to book them they get 'Already reserved'. Why?" C11 deployed alone (no C8). | | |
| 15:52:58 | Plan step done: "commit 8d1770f changed searchHandler to show ALL nearby hotels when availability check fails" (E78) | `update_plan` | **the right cause** |
| 15:54:56 | Submits the report | `submit_report` with broken JSON (missing comma at char 3148) | vpsmon: `ERROR: bad JSON arguments` |
| 15:55:00 | Next model call fails at the provider, 3 retries | | `BadRequestError` |
| **Final state** | status `failed`, error text saved, 622k tokens used | | no report; the user sees the error and Retry |

Here the reasoning was right and the run failed at the last step. The trace separates the two: the finding is in
the plan (E78), the failure is a malformed tool call followed by a provider error. With C8 absent, the agent found
C11; compare 2.2, where C8 was live and it did not.

---
### 3.1 C11: located from the trace, replayed, and compared

**Located.** The B2 trace (2.2) shows exactly where the C11 answer was lost: at 13:42:26 the agent named the
fallback (`server.go:294`) as the likely culprit, and at 14:41 it ruled out "hotels genuinely full" (E62) because no
booking had ever been refused for lack of rooms. That evidence was true: C8 makes every booking hang at the user
check, so the "full" case never happens and the fallback never shows. **The fault: C8 masks C11.**

**Replayed.** The same question was asked again in the side-by-side run (SBS), to both copies:

| Run | C8 live? | Result for C11 | Answer given |
|---|---|---|---|
| B2, investigation 6 | yes | missed | C8 (`userCli()` leak) |
| SBS, with memory, investigation 3 | yes | missed | C8 |
| SBS, no memory, investigation 3 | yes | missed | C8 |
| Round C, C11 | **no** (C11 deployed on its own) | **found** the fallback (E78), report then lost to a broken JSON call (2.3) | - |

**What it shows.** With C8 live, the miss repeats in every run, with and without memory, and always the same way:
C8 is given as the answer. In the run where C11 was deployed on its own, the agent found the fallback. The miss
comes from one bug hiding another, not from the agent failing to read the code.

### 3.2 The agent ignored its memory graph: located from traces, fixed, retested

**Located.** Counting `graph_query` calls in the traces showed the agent hardly used its memory. Earlier rounds:
2 of 18 investigations read the graph (`testing/hotel-round-c/REPLICATE.md`, line 216: "It barely queries the
memory graph (2 of 18 runs)"). Round C: **0 of 11** investigations made a single `graph_query` call
(`testing/hotel-round-c/results/vpsmon/<bug>/investigation.json`). The maps hold each service's parts and their
code locations (file:line), so skipping them meant searching the code blind.

**Fixed.** We changed the monitoring agent's instructions (commit `874299b`, "monitoring agent: read the Level 2
service maps before opening code", `vpsmon/monitor/prompts.py`):

```diff
-  Action: run graph_query action=service_map for each service involved, and cheatsheet_search for the symptom.
+  Action: before writing hypotheses, read the Level 2 service map (graph_query action=service_map) of every service
+  in the trigger and of the services it calls. Each map lists the service's parts with their host, port, settings,
+  what they do, and their place in the code (file:line). Use it to pick where to look and go straight to those
+  lines. Then cheatsheet_search for the symptom.
```

**Retested on the same bugs.** Six bugs ran both before the change (round C) and after it (B2 and SBS; memory
copies). Service maps read per investigation:

| Bug | Before: round C | After: B2 | After: SBS |
|---|---|---|---|
| B | 0 | 2 | 2 |
| C9 | 0 | 1 | 1 |
| C11 | 0 | 1 | 2 |
| C8 (alerts) | 0 | 2 and 0 | 0 |
| A (alerts on their own) | 0 | 0 and 1 | - |
| C5 (general health review) | 0 | 0 | 0 |
| **Investigations that read a map** | **0 of 6** | **5 of 8** | **3 of 5** |

Over every finished investigation after the change (B1, B2 and SBS memory copies): **8 of 15** read at least one
service map, against 0 of 11 before.

**Caveat:** before and after differ in more than this prompt line. The round C version still had git tools
(removed in `01f949a`), and in round C each bug came as a fresh deploy with a diff to read. So the rise in map reads
is clear, but part of it may come from losing git, not only from the new instruction.

**What changed.** On questions that name a symptom (B, C9, C11) the agent now reads the maps first in every run, and
the map takes it straight to the code: in the bug B success trace (2.1) the first map read pointed at
`GetRecommendations` (`server.go:91`) and the report followed 2 minutes later.


