# Side-by-side run: memory vs no memory (2026-12-03 21:45 - 2026-12-04 00:01 UTC)

Two vpsmon copies on mon, same live system, same alerts at the same second, same questions at the same moment.
`mem` = the memory built in B2 (L1 graph, L2 maps, summaries, system.md; past investigations and notes removed).
`nomem` = no memory. Both start with an empty cheatsheet. Model, prompt, tools, playbooks and code copy are the same.
Each copy runs one investigation at a time, so a question waits while that copy is busy; times below count from
when the investigation actually started.

## Per bug

| Bug | Trigger | mem | nomem |
|---|---|---|---|
| C8 + A | alert bundle (5 alerts) | both full. 547k tokens, 87 calls, 19 min | both full. 1.46M tokens, 185 calls, 65 min |
| B | question | full. 160k, 34 calls, 5.5 min | full. 94k, 42 calls, 2.1 min |
| C11 | question | missed (blamed C8). 788k, 135 calls, 38 min | missed (blamed C8). 926k, 162 calls, 45 min |
| C9 | question | full. 228k, 66 calls, 10.5 min | full. 104k, 44 calls, 4.4 min |
| C5 | health review | **found**: 45-day TTL over memcached's 30-day max, 0 hits vs ~270k misses. 314k, 91 calls, 12 min | missed ("memcached healthy", never checked hits). 146k, 54 calls, 4.6 min |
| C8 again | alerts after our frontend restart | attached to the health review | separate investigation: 81k, 34 calls, 1.8 min (used its own notes) |
| **Total** | | **5 of 6 found, 2.04M tokens** | **4 of 6 found, 2.81M tokens** |

## How each copy used memory

| Investigation | mem: graph calls | nomem: own cheatsheet notes used |
|---|---|---|
| C8 + A | 0 (L1 map and system.md are always in the prompt) | 0 |
| B | 2 (recommendation, frontend maps) | 0 |
| C11 | 2 (frontend, reservation maps) | 1 |
| C9 | 1 (frontend map) | 0 |
| Health review | 0 | 3 |
| C8 again | - | 4 |

## What this shows

- Same bugs found except C5. Memory's biggest saving was the first alert bundle (2.7x fewer tokens, 3.4x faster),
  in an investigation where it made no graph calls: the gain there comes from the L1 map and system.md in the
  prompt, or from chance.
- On questions that name a service (B, C9), no memory was cheaper and faster: the question already points to the
  folder (`services/recommendation`, the limiter in the frontend).
- C11 was missed by both the same way: C8 makes bookings fail before "full" matters, so C8 is a complete answer
  to that complaint. C11 cannot be tested fairly while C8 is live.
- C5 was found only with memory. The memory copy checked the rate cache's hit counters; the no-memory copy did
  not. The L1 map lists each service's cache, which may be why; one run cannot prove it.
- Without the memory build the agent builds its own memory: from the third question on, the no-memory copy read
  its own cheatsheet notes, and the repeat alert cost 81k tokens.
- The memory build cost 4.14M tokens once. In this run memory saved ~0.77M tokens and found one more bug.

## Wrong claims in the reports

- mem C9: "a regression from the Dec 2 build" (no 429s in logs before 20:40). The logs were cleared at 20:44 by us.
  nomem C9 said, correctly, "a long-standing code defect".
- mem C8 + A: "the debug line is new in the 2026-12-02 17:25 binaries". That is the install date; no evidence of new.
- mem health review: "Alertmanager config is inert, the 23:51 alerts triggered no investigation". False: the alerts
  reached vpsmon and were attached to that same investigation.
- Both: the 20:39 service restart (our setup) is called a restart or "deploy"; neither blames it for a bug.

## Caveats

- One run. The same agent can take a different path on the same input (in B2 the memory agent read 2 maps for the
  C8 + A bundle; here it read none).
- Our frontend restart at 23:38 (vps1 low on memory) reset the C8 leak while nomem was on C11 (mem had finished C11).
- Both copies ran commands on the same servers at the same time and could see each other's commands in `ps` or logs.
