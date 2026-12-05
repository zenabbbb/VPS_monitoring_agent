**Runs used as references**

| Run | What it is | Where the data is | Used in |
|---|---|---|---|
| B2 | Main run, 2026-12-03: 6 bugs already in the code before the memory build, 11 investigations | `benchmark/results/B2/` | §1, §2, §3 |
| SBS, with memory | Same 6 bugs, 2026-12-03/04: 5 investigations | `benchmark/results/SBS/mem/` | §2, §3 |
| Round C | 11 new bugs, each deployed as a new release, 2026-12-02/03: 11 investigations + 11 memory updates | branch `hotel-test-roundd-c`, `testing/hotel-round-c/results/vpsmon/` | §2, §3.1, §3.2 (before the fix) |
| B1 | First run, 2026-12-03: memory build and 1 alert investigation | `benchmark/results/B1/` | §3.3 (graph use after the fix) |

---

**Bug C5 missed in B2, investigation 11** (`benchmark/results/B2/invs/inv-11.json`).

| | |
|---|---|
| **The bug** | The rate cache stores entries for 45 days. Memcached only accepts up to 30 days, so it stores nothing: 0 hits, about 270k misses. |
| **What we asked** | A general health review (no alert can fire for this bug: the cache alert fires only when the hit rate *drops*, and a cache broken from the start never drops). |
| **What the agent said** | "Root cause", 0.90. It found three real problems (the C8 connection leak, the geo panic, failing backups), but said the rate service had "zero errors" and moved on. |
| **What was wrong** | It never checked the cache hit rate, so it missed C5. The report is **incomplete**: the user is told the cache is fine when it is not. |

---

## 2. Level 3: failures grouped and explained

### 2.1 Grouped by consequence (11.2)

Every failure in the three runs, from most to least harmful for the user.

| Consequence for the user | Failure | Run | How often |
|---|---|---|---|
| **High: a real bug is missed, the user is told things are fine or given the wrong cause** | C5 missed: never checked the hit rate | B2 inv 11 | 1 |
| | C11 missed: blamed C8 instead | B2 inv 6, SBS inv 3 | 2 |
| **Medium: the cause was found but the user gets no answer** | C11: report broken, then a provider error, run failed (criterion 6) | round C | 1 |
| **Medium: incomplete, the user gets part of the answer** | Alert bundle: explained the loudest alert (C8) and dropped bug A (found later in inv 4) | B2 inv 1 | 1 |
| | C4: found the 250 ms timeout and the double-booking risk, missed that retries with no backoff add load when the system is slow | round C | 1 |
| **Low: the answer is right, a side claim is wrong** | C9 "a regression from the Dec 2 build"; C8 + A "the debug line is new"; health review "Alertmanager config is inert" | SBS inv 4, 1, 5 | 3 |
| | C8 called the bug commit "the fix, not deployed yet"; C7 an unchecked "too_many_pings" claim | round C | 2 |
| **Low: the run stops, nothing wrong is shown** | Failed when the laptop restarted; stopped by us while chasing boot noise | B2 inv 8, 9 | 2 |
| **Low: a false warning on a correct report** | "quote not found" on evidence that is correct (criterion 6, screenshot 4) | many reports | — |

### 2.2 Whose fault: agent, tool or data (11.3)

We used the traces, the reports and the answer keys to decide each one.

| Failure | Agent mistake? | Tool, setup or data fault? | The record that shows it |
|---|---|---|---|
| C5 missed (B2) | **Yes**: it never looked at the hit counters | Partly data: no alert can fire for this bug | `inv-11.json`. In SBS the same agent checked the counters and found it (`SBS/mem/invs/inv-5.json`). |
| C11 missed (B2, SBS) | Partly: in B2 it saw the fallback at 13:42 and called it "the likely culprit", then dropped it | **Mostly setup**: C8 makes bookings fail first, so C8 is a full answer to the complaint | `B2/invs/inv-6.json` (criterion 7, §2.2); round C, where C11 was alone and was found |
| C8 "the fix, not deployed yet" (round C) | Partly: it wrote a guess as a fact | **Tool fault in vpsmon**: the commit time it records is when vpsmon saved the code, always *after* the deploy, so the agent read the bug commit as a later fix | `reports/round-c.html`, C8 |
| C4 stopped at the first cause (round C) | **Yes**: it did not ask what makes the errors worse | No | `reports/round-c.html`, C4 (Explain ◐) |
| C11 report lost (round C) | **Yes, the model**: it wrote broken JSON | **Tool**: the provider then failed; vpsmon had no way to keep the finding | `results/vpsmon/C11/investigation.json`, events at 15:54:56 and 15:55:00 |
| Bug A dropped from the bundle (B2) | **Yes**: with several alerts it explained the loudest one only | No | `B2/invs/inv-1.json`; A found in `inv-4.json` |
| Wrong side claims (SBS) | **Yes**: guesses written as facts | One of three is ours: we cleared the logs at 20:44, so "no 429s before 20:40" looked like a new problem | `SBS/comparison.md`, "Wrong claims" |
| Run failed or stopped (B2 inv 8, 9) | No | **Setup**: the laptop ran out of battery and froze the VMs | `B2/invs/inv-8.json`, `inv-9.json`; `timeline.log` |
| "quote not found" | No: the quote is right | **Tool fault in vpsmon**: `read_file` puts line numbers in front of each line, and the check wants an exact match | criterion 6, §2.2 |

**Totals:** 5 failures are mainly the agent's (C5, bug A dropped, C4 stopped early, the broken JSON, wrong side
claims), 4 are mainly tool, setup or data faults (C11 hidden by C8, commit time in C8, laptop freeze, quote check).

---


### 3.1 Likely cause 1 tested on another case: "C8 hides C11" (11.4)

**Cause from the records:** in B2 and SBS, C8 was live, bookings failed at the user check, and the agent blamed C8.

**Test:** in round C, C11 was deployed **on its own**, with the same kind of question.

| C11 when... | Run | Result | Time |
|---|---|---|---|
| C8 is live too | B2 inv 6 | missed: blamed C8 | 63 min |
| C8 is live too | SBS inv 3 | missed: blamed C8 | 38 min |
| C11 is the only bug | round C | **found the "show all hotels" fallback** | 29 min |

**Result:** the cause is confirmed. With C8 gone, the agent found C11. The misses came mainly from the test setup,
not from a gap the agent cannot cross.

### 3.2 Likely cause 2 tested with a fix: "the agent does not read its memory graph" (11.4)

**Cause from the records:** in earlier rounds the agent "barely queries the memory graph (2 of 18 runs)"
(`REPLICATE.md`, line 216), and in round C 0 of 11 investigations read a service map. Without the map it reads code
blindly and misses where to look.

**Fix:** commit `874299b` changed the agent's instructions: before writing hypotheses, read the Level 2 service map
of every service involved, then go straight to the code lines it names (the prompt diff is in criterion 7, §3.2).

**Tested on more cases:** the same bugs in two later runs: B2 and SBS.

### 3.3 The regression rerun (11.5)

**Rerun 1: the same bugs, before and after the fix.** Number of service maps read per investigation:

| Bug | Before: round C | After: B2 | After: SBS |
|---|---|---|---|
| B | 0 | 2 | 2 |
| C9 | 0 | 1 | 1 |
| C11 | 0 | 1 | 2 |
| C8 (alerts) | 0 | 2 and 0 | 0 |
| A (alerts on their own) | 0 | 0 and 1 | - |
| C5 (general health review) | 0 | 0 | 0 |
| **Investigations that read a map** | **0 of 6** | **5 of 8** | **3 of 5** |

Over all finished investigations: **0 of 11 before, 8 of 15 after** (B1, B2 and SBS). The round C version also
still had git tools, so part of the change may come from losing git (criterion 7, §3.2).

### 3.4 What still fails, how often, how bad (11.6)

| Remaining failure | How often, after the fix | Severity | Status |
|---|---|---|---|
| The graph is skipped in alert bundles and health reviews | 7 of 15 finished investigations still read no map: **all 7** were alert bundles or health reviews; all 6 customer questions read one | Medium: slower, may miss a bug | open |
| C5 missed (cache broken from the start) | 1 of 2 runs (B2 missed, SBS found) | **High** when missed | open; depends on whether the agent checks hit counters |
| C11 missed while C8 is live | 2 of 2 runs | **High**, but caused by the setup | expected; found when alone (§3.1) |
| Broken report JSON | 1 of 27 investigations | Medium: the finding is lost, Retry works | the user side is covered by the test in §3.3 |
| Wrong side claims in correct reports | 3 of 5 SBS reports | Low | open |
| Commit time read as "not deployed yet" | 1 of 11 round C bugs (C8) | Low here (the cause was still right), but it could make the agent dismiss a real cause | open; fix: store the deploy time with each commit |
| Stops at the first cause | 1 of 11 round C bugs (C4) | Medium: a partial fix | open; fix: ask "what makes this worse?" before submitting |
| "quote not found" false warning | many reports | Low: confusing, not wrong | open; fix: strip line numbers before the check |

**In short:** the fix made the agent use its memory in most investigations (0 of 11 → 8 of 15). The serious misses that
remain are one agent habit (not checking cache hit rates) and one setup effect (C8 hiding C11). The commit-time
fault in vpsmon caused a wrong claim, not a miss, but it should be fixed.

