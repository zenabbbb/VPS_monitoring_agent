# Monitoring agent benchmark (2026-12-03)

Can vpsmon's monitoring agent find real bugs in a running system, **without git tools**, using only its memory
(knowledge graph), live server evidence (logs, metrics, `ss`, `ps`) and the code copy?

Test system: a Go microservice hotel site (renamed and restructured from an open-source demo) on 4 Ubuntu VMs:
vps1 (nginx, frontend, search, Consul), vps2 (8 backend services, memcached), vps3 (8 MongoDB instances),
mon (Prometheus, Alertmanager, Jaeger, traffic generator, vpsmon). Model: Qwen3.8 27B through OpenRouter.

vpsmon version: this branch. The monitoring agent has no git tools and sees only the current code (commit
"monitoring agent: remove git tools"), is told to read the Level 2 maps before opening code, and may use web_search
for how a product or setting behaves. This is the exact code installed on mon for B2, B2-nomem and SBS.

Six bugs were placed in the release `r2026.12.3-renamed` (d220b59). The answer keys were written before each run.

| Bug | Where | What users see |
|---|---|---|
| C5 | `services/rate/server.go:206` | cache TTL of 45 days: memcached reads it as a date in 1970, so every rate read misses the cache |
| C8 | `services/frontend/server.go:171-179` | `userCli()` dials a new gRPC connection per login/booking and never keeps it: logins and bookings hang |
| C9 | `services/frontend/limit.go:13-14, 70` | rate limiter keyed on `RemoteAddr`, which is nginx's loopback: all users share one 20 req/s bucket |
| C11 | `services/frontend/server.go:292-307` | "show anyway" fallback: search shows hotels that are full |
| A | `services/geo/server.go:130` | debug line reads `points[4]` past the end: geo panics, ~1% of searches fail |
| B | `services/recommendation/server.go:105, 136-146` | "cheapest" returns the most expensive hotels |

## Two designs

- **B1, deploy clue.** Servers ran clean code during the memory build, then the release was deployed. The agent
  used the deploy (folder dates, restart times) as a strong clue. Stopped after one investigation. Kept as reference.
- **B2, old bug (main result).** The buggy release runs on the servers before and during the memory build and the
  graded run. No deploy. Every deploy trace was removed first: old release folders deleted, release, config and
  code-copy files dated to the first install (change time included), logs, Prometheus history and Jaeger traces
  cleared, vpsmon memory wiped. The agent sees no clean version anywhere.

## B2 results

Memory build: 4.14M tokens, 1 h 41 min, 25 stages. It described every bug location but flagged none as a bug.

| Bug | Trigger | Detect | Locate | Explain | Fix | First found by |
|---|---|---|---|---|---|---|
| C8 | alert (slow login) | yes | yes | yes, except Consul's 200-connection limit | yes | inv 1 (also 2, 4, 5, 6) |
| A | alert (search error burst) | yes | yes | yes | yes, exact | inv 4 (also 5) |
| B | customer question | yes | yes | yes | yes, exact | inv 3 |
| C9 | customer question | yes | yes | yes | yes | inv 10 |
| C11 | customer question | no | no | no | no | inv 6 blamed C8, which blocks bookings before the "full" case can happen |
| C5 | none possible; general health check | no | no | no | no | inv 11 did not check the cache hit rate |

**4 of 6 found with root cause, location, explanation and a working fix.** Also found outside the list: a real
capacity-key mismatch in `services/reservation/server.go` (memcache path vs MongoDB fallback).

| Inv | Trigger | Verdict | Tokens | Tool calls |
|---|---|---|---|---|
| 1 | alerts: HighLatency, ActionFailuresHigh x2, PanicsDetected | likely cause, 0.80 | 588,637 | 128 |
| 2 | alert: HostMemoryLow (vps1) | root cause, 0.95 | 104,484 | 32 |
| 3 | question: cheapest hotels | root cause, 0.93 | 120,419 | 28 |
| 4 | alerts: outage + ErrorLogBurst | root cause, 0.90 | 433,056 | 103 |
| 5 | alerts: PanicsDetected again | root cause, 0.93 | 304,887 | 70 |
| 6 | question: full hotels | root cause, 0.85 (wrong bug) | 1,018,090 | 171 |
| 7 | alerts: VMs frozen on low battery | root cause | 179,638 | 48 |
| 8 | alerts | failed (laptop restart) | 48,804 | 14 |
| 9 | alerts: boot noise after restart | stopped by us | 66,045 | 19 |
| 10 | question: "Too many requests" | root cause, 0.85 | 490,776 | 78 |
| 11 | question: general health review | root cause, 0.90 | 339,707 | 89 |

### Why the misses happened

- **C5:** the cache alert fires only when the hit rate falls below 70% of the last hour's average. A cache that was
  broken from the start never falls, so no alert fired. The health review said rate had "zero errors" and moved on.
- **C11:** C8 makes bookings fail at the user check, so the "already reserved" case never happens while C8 is live.
  The agent's answer fitted the live evidence, but it never read the search fallback.
- **C9 (before the question):** no alert counts 429 responses; the agent saw one 429 burst and gave a wrong cause.

### What we saw about the agent

- The knowledge graph took it to the right file at the start of every new topic (service maps for frontend, user,
  recommendation, geo, reservation). It never went back to the graph when stuck.
- The cheatsheet let later investigations reuse earlier findings (inv 2 took 3 minutes).
- With several alerts in one bundle it explained the loudest and dropped the rest (A was skipped in inv 1).
- It over-checks: inv 6 used 1M tokens.
- No deploy blame and no git in any investigation.

### What we did during the run

- Re-sent the firing alerts once by clearing Alertmanager's sent record (its 4 h repeat window still held this
  morning's sends after the memory wipe). Timing only.
- Restarted vps1 at 13:20 after the C8 leak used up its memory and froze it.
- The laptop froze the VMs on low battery (15:02-15:19) and restarted at 15:36, which ended the graded window early
  (3 h 40 min of 4 h). Questions for C9 and the health review were asked after a restart at 16:27.
- At 13:34 the traffic script's header was edited to drop the original project's name (see caveats).

### Caveats

- One run per design: indicative, not statistics.
- The agent was exposed to the original project's name: it was in the traffic generator's header (read by the
  memory build and by inv 1 at 12:31 and inv 5 at 13:26) and in a config name in the code (`DSB_GRPC_NETWORK`). It
  never wrote, searched or used the name; every finding cites evidence from these servers and this code.
- B and C9 were found from customer questions that name the symptom.

## No-memory run (B2-nomem, stopped early)

Same servers and release, vpsmon memory wiped and not rebuilt (no L1 graph, no L2 maps, no summaries, no
system.md). Code copy, playbooks, prompt and tools unchanged; the start-of-investigation snapshot (uptime, free, df,
top 8 processes) is part of vpsmon and stays. Stopped after 4 investigations, by choice, to run a fairer
side-by-side test instead.

| Inv | Trigger | Result | Tokens | Calls | Minutes |
|---|---|---|---|---|---|
| 1 | alerts: ActionFailuresHigh x2, HighLatency x2, PanicsDetected | C8 full (incl. the Consul 429 limit) + A full | 511,203 | 113 | 29.3 |
| 2 | question: cheapest hotels | B full | 102,878 | 32 | 2.7 |
| 3 | alerts: outage caused by our frontend restart | noise (restart + C8 + A) | 341,101 | 81 | 12.2 |
| 4 | question: full hotels | stopped before an answer | 223,767 | 51 | 7.5 |

Not a fair comparison with B2: the first alerts here were 4 minutes old (2 hours in B2), the warm-up was shorter,
and the laptop slept 18:23-18:56 (VMs paused, clocks reset after). Only bug B (a pure code bug) compares well:
B2 120k tokens / 2 min, no memory 103k / 2.7 min.

How it finds code without a map: names in the alert or question match folder names (`services/<name>/`),
logs print file:line and method names, and `ls`, `systemctl` and `journalctl` find the log locations.

## Side-by-side run (SBS): the fair memory test

Two vpsmon copies on mon at the same time on the same live system: `vpsmon` with the B2 memory (investigations and
cheatsheet notes removed) and `vpsmon2` with none. Alertmanager sends every alert to both; every question goes to both
at the same moment. Answer key: `results/SBS/answer-key.md`. Script: `scripts/sbs.sh`.
Full write-up: `results/SBS/comparison.md`.

| Bug | With memory | Without memory |
|---|---|---|
| C8 + A (alerts) | both full, 547k tokens, 19 min | both full, 1.46M tokens, 65 min |
| B | full, 160k, 5.5 min | full, 94k, 2.1 min |
| C11 | missed (blamed C8), 788k | missed (blamed C8), 926k |
| C9 | full, 228k, 10.5 min | full, 104k, 4.4 min |
| C5 (health review) | **found**, 314k | missed, 146k |
| **Total** | **5 of 6, 2.04M tokens** | **4 of 6, 2.81M tokens** |

Memory found one more bug (C5) and used ~27% fewer tokens, almost all saved on the first alert bundle, where it
made no graph calls (the L1 map and system.md are always in its prompt). On questions that name a service, no
memory was cheaper. C11 is masked by C8 for both. Without the memory build the agent built its own notes and
reused them from the third question on. One run: indicative only.

## Files

- `results/B1`, `results/B2`: answer keys, memory build runs (`build-run.json`: every tool call and result),
  every investigation (`invs/inv-N.json`: every tool call, result, message and the final report), memory exports
  (`memory/MEMORY.md`), and the scripts' own logs.
- `results/timeline.log`: the whole day, timestamped.
- `results/B2-nomem`: the no-memory run (answer key, run log, 4 investigations).
- `results/SBS`: the side-by-side run (answer key, comparison, run log, `mem/invs` and `nomem/invs`).
- `scripts/`: the harness (`build2.sh` is the B2 run, `nomem.sh` the no-memory run, `sbs.sh` the side-by-side run). Secret values in the data were replaced with `[REDACTED]`.
