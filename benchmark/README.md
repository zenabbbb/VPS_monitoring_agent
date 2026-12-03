# Monitoring agent benchmark (2026-12-03)

Can vpsmon's monitoring agent find real bugs in a running system, **without git tools**, using only its memory
(knowledge graph), live server evidence (logs, metrics, `ss`, `ps`) and the code copy?

Test system: a Go microservice hotel site (renamed and restructured from an open-source demo) on 4 Ubuntu VMs:
vps1 (nginx, frontend, search, Consul), vps2 (8 backend services, memcached), vps3 (8 MongoDB instances),
mon (Prometheus, Alertmanager, Jaeger, traffic generator, vpsmon). Model: Qwen3.8 27B through OpenRouter.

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

## Files

- `results/B1`, `results/B2`: answer keys, memory build runs (`build-run.json`: every tool call and result),
  every investigation (`invs/inv-N.json`: every tool call, result, message and the final report), memory exports
  (`memory/MEMORY.md`), and the scripts' own logs.
- `results/timeline.log`: the whole day, timestamped.
- `scripts/`: the harness (`build2.sh` is the B2 run). Secret values in the data were replaced with `[REDACTED]`.
