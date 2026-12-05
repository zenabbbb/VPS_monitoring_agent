## 4. Baseline and test design

**Current practice.** When an alert fires or a customer complains, an on-call engineer reads the alert, then the logs,
the metrics and the latest code change by hand. More and more teams now paste the alert into a general AI coding
agent and give it SSH. A rules-only runbook is the other option (criterion 3 explains why it can't cover these bugs).

**Baseline we ran.** The coding-agent route: Qwen Code 0.29.3 with **the same model** (Qwen3.8 27B), a copy of the
code repo and read-only SSH. This is the simple tool a team would try first. We did not run a human baseline.

A second baseline checks our own design: vpsmon **with no memory**, run next to vpsmon with memory on the same live
system at the same moment (SBS run, [benchmark README](https://github.com/zenabbbb/VPS_monitoring_agent/blob/benchmark-results/benchmark/README.md)).

**Same tasks, inputs and metrics:**

| | vpsmon | Qwen Code |
|---|---|---|
| Bugs | the same deployed branch, from the same clean snapshot | same |
| Start | the alert text or the customer question, word for word | same, at the same minute after the deploy |
| Server access | read-only `monitor` login | same login |
| Code | its own recorded copy, commit messages are only timestamps | an exact copy of that repo ([`qrepo.py`](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-c/testkit/qrepo.py)) |
| Grading | answer key: Detect, Locate, Explain, Fix | same key, same grader |
| Metrics | solved, minutes, tokens (raw and counted) | same |

Round D goes further: both ran **at the same time on the same deploy**. Qwen's runner waits for vpsmon's start file
and starts with the same text ([round D README](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-d/README.md)).

**Where the data comes from:**

- **System:** DeathStarBench `hotelReservation` at commit `6ecb097`, plus our setup patches (`patches/change-*`), on 4
  VMs with a traffic generator ([REPLICATE.md](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-c/REPLICATE.md)).
- **Noise:** the same planted noise for both sides: a failing backup timer, a dead proxy route, a CPU spike every 20
  min, apt updates and bots.
- **Bugs:** we wrote each one as a normal-looking commit. The message says what changed, never the bug. Neither agent
  saw the real messages (`patches/` stay off the VMs).
- **Signal check:** each bug was calibrated with no agent running (alerts silenced, no model calls) so it shows a
  signal, but not too loud. Example: the C9 limit at 20 req/s gave no errors, so it was set to 15 req/s. The first
  C7 gave zero errors and was replaced before any graded run. We tuned the bug's signal, never against an agent's
  answer.
- **Trigger:** set before each run (alert or question, and when): 8 alerts, 7 customer questions across rounds C and D.

**Which bugs were picked:**

| Set | Written | Run on vpsmon | Run on Qwen | Not run, and why |
|---|---|---|---|---|
| Round C | 17 | 11 | 8 | C12, C14: dropped on 2026-12-03, "too weak" ([`run-c.ps1`](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-d/testkit/incidents/run-c.ps1)). C3, C6, C13, C15: named in the run scripts, but skipped for lack of time. C1, C2, C4 on Qwen: Qwen did not get the same alerts as vpsmon, which made its task harder. Not counted, to keep the comparison fair |
| Round D | 4 | 4 | 4 | none |

**Protecting the final cases from tuning:**

- **Answer keys came first for round C.** The round C keys were written before the runs
  ([answer-key-c](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-c/answer-keys/answer-key-c.md)).
  The round D bugs were designed before the runs, but the key was written after
  ([answer-key-d](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-d/answer-keys/answer-key-d.md),
  first line).
- **The tested version was fixed before the tests.** We tuned the prompt and playbooks on rounds A and "realistic"
  (14 incidents). vpsmon's code for rounds C and D is 3d969b3 (Dec 1). All round C runs were Dec 2–3 and round D was
  Dec 5, so no result from these rounds changed the version tested.
- **The benchmark is a separate ablation.** B1/B2/SBS ran a copy of vpsmon with the git tools removed, to test
  what the memory part adds on its own. That copy was never used in rounds C and D, which ran the full version with
  git tools (commit 39cb0d1).
- **Round D is the held-out set.** 4 new bugs, written after round C. Same vpsmon version as round C (3d969b3; the
  local commit b7ea1f2 has the same `vpsmon/` code). All 4 bugs ran and none was dropped.
- **Held-out result.** Round D was a tie: both solved 3 of 4 and both missed D3. Round C's gap (7 vs 5) came from two
  partial answers, C7 and C9, and did not repeat. Over all 12 bugs: vpsmon 10 ✓ 2 ✗, Qwen 8 ✓ 2 ◐ 2 ✗.

**Checks for unequal access, tools and budget:**

| Check | What we found | Effect |
|---|---|---|
| Token budget | vpsmon stops at 2M counted tokens. Qwen had no cap, and its biggest run (C11) used 1.89M counted | the cap never stopped either side |
| Time limit | Qwen had 60 min; its longest run took 29 min | never reached |
| Tools | Qwen used git in all 12 runs and queried Prometheus with `curl` in 4. vpsmon has web search (3 calls); Qwen has `web_fetch` but no search | close. The gap is only web search |
| Information | only vpsmon had its memory graph, system map, playbooks and Alertmanager wiring. Qwen's prompt held only the 4 host addresses | **on purpose**: this is what we test. The SBS run removes the memory alone |
| Leaks | Qwen never read the answer keys or vpsmon's reports. In D1 and in some round C runs, it listed vpsmon's folder on mon, which held nothing about the bugs | none found |
| Leaks that helped Qwen | 3 Qwen runs were thrown out: its prompt named what ran on each server, it read notes from its own earlier run, or its repo had our real commit messages | removed. All 3 favoured Qwen |
| Unfair starts | on C1, C2 and C4, Qwen did not get the same alerts as vpsmon, which made its task harder | not counted; those 3 bugs are vpsmon only. Counting them would have favoured vpsmon |
| Start | round C ran each side on its own replay of the same deploy | round D fixes this: same live run |
| Memory between runs | Qwen's auto-memory off and wiped before each bug; vpsmon stopped during Qwen's round C runs | no carry-over |

**What is still unequal:**

- **Grading:** one grader, not blind. Round C keys were written before the runs; round D bugs were designed before,
  but the key was written after.
- **Who wrote the bugs:** our side wrote them, with an AI assistant working inside the vpsmon project, not an
  outside party. Giving the same bugs to Qwen limits this, but doesn't remove it.
- **Runs:** the reported results are one run per bug per side. 9 round C bugs and D2 were run a second time; those
  runs are not in the repo.
