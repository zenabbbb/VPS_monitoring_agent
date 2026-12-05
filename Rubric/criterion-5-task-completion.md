**Runs used as references**

| Run | What it is | Where the data is | Used in |
|---|---|---|---|
| B1 | First run, 2026-12-03: memory build and 1 alert investigation | `benchmark/results/B1/` | §3 example 2, §5.2 |
| B2 | Main run, 2026-12-03: 6 bugs already in the code before the memory build, 11 investigations | `benchmark/results/B2/` | §3 example 1, §4.1, §4.3, §5.2, §5.4 |
| SBS, with memory | Same 6 bugs, 2026-12-03/04: 5 investigations | `benchmark/results/SBS/mem/` | §3 example 2, §4.3, §5.2, §5.3, §5.4 |
| SBS, without memory | Same alerts and questions at the same moment, no memory (an ablation): 6 investigations | `benchmark/results/SBS/nomem/` | §4.3, §5.3, §5.4 (memory vs no memory) |
| Round C | 11 new bugs, each deployed as a new release, 2026-12-02/03: 11 investigations + 11 memory updates | branch `hotel-test-roundd-c`, `testing/hotel-round-c/results/vpsmon/` | §2 (the C11 grade), §5.2, §5.3 |
| Round C, Qwen Code | Baseline: Qwen Code 0.29.3, same model, 8 of the round C bugs | branch `hotel-test-roundd-c`, `testing/hotel-round-c/results/qwen/` | §5.3 (baseline) |

---

## 1. The task

The user is a developer who runs an app on a few VPSes. An alert fires or a customer complains, and the agent must
find the root cause. **One task = one bug.** The task is complete when the agent's saved report gets all three
checks right against an answer key written before the run:

| Check | Pass when the report... |
|---|---|
| **Detect** | treats it as a real problem, not noise |
| **Locate** | names the right service and file |
| **Explain** | gives the mechanism and what triggers it |

**Final state** = the report saved in vpsmon's database. Each one is exported as `invs/inv-N.json` with every tool
call, every result, the evidence and the verdict.

The report also recommends a fix. vpsmon is read-only and makes no promise about fixes, so the fix is not part of
task completion; we only note whether it makes sense.

## 2. How grading works

Four separate parties, in this order:

1. **We** wrote the bugs.
2. **Claude Opus** wrote the answer keys (where each bug is, how it works, what users see, the known noise), before
   anything ran.
3. **The agent** (vpsmon, model Qwen3.8 27B) ran on the live system and wrote the reports.
4. **A separate Claude Opus chat (the judge)** compared each saved report with the answer key. It took no part in
   writing the bugs or the answer keys.

**Judge rules:** section 8 "Grading" of
[`REPLICATE.md`](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-c/REPLICATE.md):
per bug Detect / Locate / Explain / Fix, plus every invented claim, background noise wrongly blamed, minutes and
tokens.

**Judge grades:** `benchmark/README.md`, `benchmark/results/SBS/comparison.md`,
`testing/hotel-round-c/README.md` and `testing/hotel-round-c/results/vpsmon/grading-notes.txt`.

**No grade changed by us.** Round C, C11 is counted as **missed** on both sides
(`testing/hotel-round-c/results/vpsmon/grading-notes.txt`). The agent had found the cause, but its report was lost
because `submit_report` was malformed and the next model call failed (a vpsmon bug, not a wrong finding). The user
got no answer, so it does not count.

---


### Example 1: bug B, from a customer question

`benchmark/results/B2/invs/inv-3.json` · answer key `benchmark/results/B2/answer-key.md`

**Bug B.** Visitors can ask for the cheapest hotels nearby. The recommendation service keeps the hotels with the
highest score. For "cheapest" the score is the price itself, so the most expensive hotels win. It should use the
price with a minus sign, as the distance case already does. Nothing crashes and nothing is logged, so no alert can
catch it; only a customer complaint shows it.

| Step | What happened |
|---|---|
| Request (12:54:39 UTC) | "Customers say the 'cheapest hotels' recommendation shows expensive hotels." |
| Agent work | Loaded a playbook, read the service maps, read the recommendation code, the seed data and the frontend handler, checked the journal, called the live endpoint with `require=price` and `require=rate`, checked Prometheus. 28 tool calls. |
| Final state (12:56:38 UTC) | Report saved: root cause, confidence 0.93, 6 evidence items tied to this run's tool results. |
| Report says | `services/recommendation/server.go:104-105` scores by raw price and `best()` (136-148) keeps the highest. Fix: `return -h.HPrice`. |
| Answer key says | `services/recommendation/server.go:105, 136-146`, price sign. |
| Grade | Detect, Locate, Explain: pass. Fix makes sense. 2 minutes, 120k tokens. |

### Example 2: bugs C8 and A, from alerts

`benchmark/results/SBS/mem/invs/inv-1.json` · answer key `benchmark/results/B1/answer-key.md`

Here Alertmanager started the agent on its own, with an empty cheatsheet (no notes from earlier runs).

**Bug C8.** The frontend opens a new connection to the user service on every login and booking and never keeps or
closes it. Each one also holds a lookup on Consul (the service directory), which allows 200 per client. Past that,
logins and bookings hang.

**Bug A.** A debug line in the geo service reads the 5th nearest hotel even when fewer than 5 were found. Geo
crashes on that request, and about 1% of searches fail.

| Step | What happened |
|---|---|
| Request (21:50:25 UTC) | 5 alerts in one group: login failures, booking failures, slow `/user` and `/reservation`, a panic in geo. |
| Agent work | Read the geo panic in the journal, the geo, user and frontend code, counted live connections (385 to the user service, 201 to Consul) and Consul's "too many connections" errors. 87 tool calls, 19 min, 547k tokens. |
| Final state (22:09:51 UTC) | Report saved: root cause, confidence 0.90. Split the 5 alerts into two separate bugs. |
| Report says | Alerts 1-4: `userCli()` in `services/frontend/server.go:171-180` never stores the client. Alert 5: `services/geo/server.go:130` reads `points[4]` when fewer than 5 hotels are found. |
| Answer key says | C8: `services/frontend/server.go:171-179`, Consul 200 limit. A: `services/geo/server.go:130`. |
| Grade | Both bugs: Detect, Locate, Explain pass. One wrong side claim ("the debug line is new"; that was the install date). |

---

### 4.1 Representative cases

**The system.** A Go microservice hotel booking site on 3 Ubuntu servers plus a monitoring server: vps1 (nginx,
frontend, search, Consul), vps2 (8 backend services, memcached), vps3 (8 MongoDB databases), mon (Prometheus,
Alertmanager, Jaeger, traffic generator, vpsmon). The traffic generator acts like real visitors: searches, logins,
bookings, people who leave early, bots. This is the kind of setup our user runs.

**The cases.** 6 bugs, all live at once in one release (`r2026.12.3-renamed`, d220b59), each added in a commit that
reads like normal developer work:

| Bug | Kind | What users see | How the agent is started |
|---|---|---|---|
| C8 | resource leak | logins and bookings hang | alerts |
| A | crash on an edge case | ~1% of searches fail | alert |
| C5 | wrong setting value | no error; cache never hits | general health review (no alert can fire) |
| C9 | wrong key behind a proxy | "too many requests" for everyone at peaks | customer question |
| C11 | wrong fallback | search shows hotels that are full | customer question |
| B | wrong ranking | "cheapest" shows the most expensive | customer question |

They range from loud (C8) to silent (C5, B), and from one service (A, B) to across services (C8 is in the frontend
but shows up as Consul refusing connections).

**Hard on purpose:**
- **No deploy to blame.** The buggy release ran during the memory build and the test. Every deploy trace was
  removed, so the agent must find the cause from code and live signals.
- **Background noise that is not a bug:** a partner feed down by design, ~48% of searches with no hotel nearby,
  impatient visitors and bot 404s, a database upkeep job. Blaming one counts as a wrong claim.
- **One bug hides another:** C8 makes bookings fail before "hotel full" can happen, so C11 cannot show while C8 is
  live. Real systems have this too.

**A real unplanned case.** In B2 the laptop's battery ran low and froze the VMs. The 23 alerts that followed started
investigation 7, which reported an infrastructure cause (vps2's network link dropped for ~1.5 min, seen in its
journal). It did not invent a code bug to explain the outage.

**Limits.** One application and one stack (Go, gRPC, MongoDB, memcached). The bugs were written by us. The customer
questions name the symptom.

### 4.2 Final state checked

Every saved report is graded by the judge against the answer key written before the run (section 2). Investigations
that end without a report (`failed`, `stopped`) are counted, not dropped.

### 4.3 Successes, failures and total attempted

| Run | Investigations attempted | Done | Failed | Stopped | Bugs found (of 6) | Missed |
|---|---|---|---|---|---|---|
| B2 | 11 | 9 | 1 | 1 | 4 | C5, C11 |
| SBS, with memory | 5 | 5 | 0 | 0 | 5 | C11 |
| SBS, no memory | 6 | 6 | 0 | 0 | 4 | C5, C11 |
| **Total** | **22** | **20** | **1** | **1** | **13 of 18** | **5** |

Sources: `benchmark/results/B2/invs/`, `benchmark/results/SBS/mem/invs/`, `benchmark/results/SBS/nomem/invs/`.

**What went wrong:**
- **C11, missed 3 of 3.** C8 makes every booking fail first, so "hotel full" never happens. The agent blamed C8,
  which fits the live evidence but is not the bug asked about.
- **C5, missed 2 of 3.** The cache was broken from the start, so its alert (which fires on a drop) never fired. Only
  the memory copy in SBS checked the cache counters (0 hits, ~270k misses) and found it.
- **B2 investigation 8, failed:** the laptop restarted and the model call was lost. Not an agent error.
- **B2 investigation 9, stopped by us:** it was chasing noise from the servers booting after that restart.
- **Wrong side claims** in reports that found the right bug, e.g. "the debug line is new" (that was the install
  date). None changed the root cause.

---

## 5. Level 5: independent, fresh, compared, with uncertainty

### 5.1 Independent check

The final state of every report was checked by the judge: a separate Claude Opus chat that did not write the bugs
or the answer keys, following fixed rules (`REPLICATE.md` §8). Section 2 gives the full chain and the one recorded
grade change.

### 5.2 Fresh cases

A fresh case is one the agent was never run on, or tuned on, before its final version was fixed.

**Freeze.** The final agent was installed on mon at **2026-12-03 00:04 UTC** (`benchmark/results/timeline.log`:
"[b1] installing the new monitor prompt files"). Nothing in vpsmon changed after that for B1, B2 and SBS
(commits `01f949a`, `874299b`, `3b06c86` on `benchmark-results`).

**First run of any agent on each bug** (round C, `testing/hotel-round-c/results/vpsmon/<bug>/investigation.json`):

| Bug | First run | Before the freeze? | Fresh? |
|---|---|---|---|
| C5 | 2026-12-02 13:02 UTC | yes | **no** |
| A | 2026-12-03 08:27 UTC | no | yes |
| C8 | 2026-12-03 08:57 UTC | no | yes |
| C9 | 2026-12-03 11:32 UTC | no | yes |
| B | 2026-12-03 13:48 UTC | no | yes |
| C11 | 2026-12-03 15:26 UTC | no | yes |

**No answers leaked.** We wrote all the bugs before the freeze, so the people editing the agent knew them. The three
final commits only change general behaviour (remove git, read the service maps, search the web), and their added
lines contain none of: memcached, TTL, rate limit, `RemoteAddr`, Consul, gRPC, leak, fallback, price, geo, hotel.
Check with `git show 01f949a 874299b 3b06c86`.

**Results on the 5 fresh bugs:**

| Run | Found (of 5) | Missed |
|---|---|---|
| B2 | 4 | C11 |
| SBS, with memory | 4 | C11 |
| SBS, no memory | 4 | C11 |
| **Total** | **12 of 15** | C11 x3 (hidden by C8) |

On C5, the one bug seen during development, the agent did worse (1 of 3). Development did not inflate the scores.

### 5.3 Compared with a baseline

**Baseline 1: a plain coding agent, as a developer would work today.** Paste the alert or complaint into a coding
agent with the code and read-only SSH: **Qwen Code 0.29.3, same model** (`qwen/qwen3.8-27b`). Round C, 8 bugs run on
both sides, each deployed from a clean snapshot (`testing/hotel-round-c/`, write-up `reports/vpsmon-vs-qwen.html`).

- **Same for both:** model, snapshot, bug deploy, the alert or question word for word at the same minute, read-only
  login, code copy.
- **Only vpsmon had:** memory graph and system map, playbooks, cheatsheet, Alertmanager wiring.
- Qwen's memory was wiped before each bug; vpsmon was stopped during Qwen's runs.

| | Fully solved | Partial | Missed | Minutes | Raw tokens |
|---|---|---|---|---|---|
| **vpsmon** | **7** | 0 | 1 | 82 | **15.5M** (incl. memory updates) |
| Qwen Code | 5 | 2 | 1 | **70** | 28.5M |

- **Easy bugs with a clear alert (C16, C8, C10, C5, C17):** both solved them; Qwen was 1.2–2.3x faster.
- **Subtle bugs:** vpsmon won. C9: it saw every visitor looks like nginx's address (Qwen: "the limit is too low").
  C7: it set the planned VM restarts aside (Qwen blamed them).
- **C11:** both lost it. vpsmon found the fallback, but its report was lost to broken JSON and a model error.
- **Wrong claims:** vpsmon called the C8 bug commit "the fix" (it misread its own commit time). Qwen made none on
  the bugs it solved.

**Caveats:** one run per bug per side; C8 started later for Qwen (one alert instead of five at 16 min); grading was
not blind. vpsmon is never worse on any bug and better on 2 (C7, C9).

**Baseline 2: vpsmon without its memory** (SBS, `benchmark/results/SBS/comparison.md`). Two vpsmon copies on the same
live system at the same time: same alerts at the same second, same questions at the same moment, same model,
prompt, tools and code. The only difference: one had the memory (knowledge graph, service maps, summaries).

| Bug | With memory | Without memory |
|---|---|---|
| C8 + A (alerts) | found, 547k tokens, 19 min | found, 1.46M tokens, 65 min |
| B | found, 160k, 5.5 min | found, 94k, 2.1 min |
| C11 | missed (blamed C8) | missed (blamed C8) |
| C9 | found, 228k, 10.5 min | found, 104k, 4.4 min |
| C5 (health review) | **found** | missed |
| **Total** | **5 of 6, 2.04M tokens** | **4 of 6, 2.81M tokens** |

Memory found one more bug (C5) and used 27% fewer tokens, mostly on the first alert bundle (2.7x fewer tokens, 3.4x
faster). On questions that name a service, no memory was cheaper.

### 5.4 Uncertainty, where it matters

We tested on few bugs, mostly once each. Small tests can be lucky or unlucky, so each claim says how sure we are.
Ranges are 95% ranges: with many more bugs, the true rate would very likely fall inside them.

| Claim | Result | How sure |
|---|---|---|
| vpsmon beats a plain coding agent | 7 of 8 (53-98%) vs 5 of 8 (31-86%). Never worse on any bug, better on 2. | **Not sure**: the ranges overlap a lot (8 bugs; sign test 2 vs 0, p = 0.5). It is ahead on subtle bugs, not proven overall. |
| vpsmon finds bugs it has never seen | 12 of 15 | The real rate is roughly **55-93%**, not a flat 80%. |
| Memory helps | 5 of 6 vs 4 of 6 | **Not sure**: one bug, one run, could be luck. Promising, not proven. |

**Are the results stable?** The same frozen agent ran on the same bugs several times:

| Bug | B2 | SBS mem | SBS nomem | Stable? |
|---|---|---|---|---|
| C8 | found | found | found | yes, always found |
| A | found | found | found | yes, always found |
| B | found | found | found | yes, always found |
| C9 | found | found | found | yes, always found |
| C11 | missed | missed | missed | yes, always missed (C8 hides it) |
| C5 | missed | found | missed | **no**, 1 of 3 |

The cost of the same task also changes between runs: bug B took 94k-160k tokens, the C8 + A alerts 547k-1.46M.
