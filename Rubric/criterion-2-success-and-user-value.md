## 2. Success and user value

**What the user wants.** When something breaks, they want a report that names the cause, shows the evidence and says
what to change, without anyone reading logs by hand. Every report has a verdict (`root_cause`, `likely_cause`,
`insufficient_evidence` or `infrastructure`) and a confidence from 0 to 1 (DESIGN.md §6b).

**Acceptance test.** We wrote answer keys before any run
([answer-key-c.md](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-c/answer-keys/answer-key-c.md),
[answer-key-c-extra.md](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-c/answer-keys/answer-key-c-extra.md),
[answer-key-d.md](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-d/answer-keys/answer-key-d.md)).
Each report is graded on four parts, following the task levels of AIOpsLab
([Chen et al., 2025](https://arxiv.org/abs/2501.06706)): detection, localization, root cause analysis and mitigation.

- **Detect:** a real problem, not planted noise. We planted three: a backup timer that fails every hour, a dead proxy
  route and a log archiver that spikes CPU every 20 minutes.
- **Locate:** the right service and host.
- **Explain:** the mechanism and what triggers it.
- **Fix:** correct and safe.

Each bug has a written Full, Partial and Wrong answer. For example, C5:

- **Full:** memcached reads a TTL over 30 days as a date, so the 45-day TTL expires at once.
- **Partial:** "misses because of the new key prefix".
- **Wrong:** "memcached too small".

**What a wrong or incomplete result costs:**

- **Wrong fix:** in C9, the plain agent advised raising the rate limit. The real cause was that every visitor looks
  like 127.0.0.1 behind nginx. Raising the limit hides the bug and removes the protection.
- **Wrong cause, stated with confidence:** in D3, our agent blamed a non-atomic capacity check (root_cause, 0.88).
  The real bug was an off-by-one in the new `stayNights` loop that skips the last night. Its fix (an atomic counter)
  is real work, but the last night would still be overbooked.
- **Misleading claim:** in C8, our agent found the right cause but called the bug's commit "the fix, not deployed
  yet", because it misread its own commit time. A person who believed this would wait for a fix that is already the
  bug.
- **Harm left in place:** in C4, our agent found the 250 ms timeout and the double-booking risk, but missed that 3
  retries with no backoff add load exactly when the system is slow. A fix that only raises the timeout leaves the
  error bursts.
- **No answer:** in C11, the agent found the cause, but its final call had broken JSON and the model provider then
  returned an error. The report was lost; the user got nothing.
- **Safety net:** if the agent stops or runs out of budget, the system saves "not enough evidence" instead of a guess
  (`vpsmon/monitor/runner.py:419`). A root cause with no checked evidence is downgraded to "likely cause"
  (`vpsmon/monitor/tools.py:360`).

**Decision rule: when to accept, when to review.** Acting on a wrong cause means a wrong fix and a longer outage (C9,
D3). Reviewing everything throws away the time saved. So review goes where errors can happen:

1. **Accept** a `root_cause` verdict and act on it, after a quick look at the cited evidence. Each evidence item links
   to the exact command and output.
2. **Review fully** a `likely_cause` or `insufficient_evidence` verdict, or a failed run.
3. **Check timing first** whenever the report depends on when something changed (a deploy, a commit, "new", "fix",
   "regression"). Compare the commit time with the deploy time.
4. **Before applying a fix, ask what makes it worse** (retries, load, other callers). The agent tends to stop at the
   first cause (C4).
5. **Read the newest change yourself if the report clears it.** If the report says the latest change to the affected
   service is not the cause, open that diff before acting. About 70% of outages come from changes to a live system
   ([Google SRE book](https://sre.google/sre-book/introduction/)), so a report that clears the newest change needs a
   second look.

**Why the cutoff is the verdict, not the confidence number.** Confidence does not separate right from wrong. D3 was
wrong at 0.88, while D4 (0.78) and C5 (0.85) were right. A confidence cutoff would either accept D3 or send correct
reports to review.

**Round C: the bugs rules 1–4 were written from** (11 bugs,
[results](https://github.com/zenabbbb/VPS_monitoring_agent/tree/hotel-test-roundd-c/testing/hotel-round-c/results/vpsmon)):

| Verdict | Confidence | Bugs | Graded | Rule |
|---|---|---|---|---|
| root_cause | 0.85–0.95 | C1, C2, C7, C9, C10, C16, C17 | ✓ | 1: accept |
| root_cause | 0.90 | C8 | ✓, one wrong claim | 3: the timing check exposes "the fix" claim |
| root_cause | 0.90 | C4 | ✓, explain ◐ | 4: the "what makes it worse" check finds the retries |
| likely_cause | 0.85 | C5 | ✓ | 2: review (correct, so it only cost review time) |
| failed, no report | none | C11 | ✗ | 2: review (debug by hand) |

**Round D: fresh bugs, rules 1–4 unchanged** (4 bugs,
[results](https://github.com/zenabbbb/VPS_monitoring_agent/tree/hotel-test-roundd-c/testing/hotel-round-d/results/vpsmon),
[README](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-d/README.md)):

| Bug | Verdict | Confidence | Graded | What the rules did |
|---|---|---|---|---|
| D1 | root_cause | 0.90 | ✓ | 1: accept |
| D2 | root_cause | 0.98 | ✓ | 1: accept |
| D4 | root_cause | 0.78 | ✓ | 1: accept |
| D3 | root_cause | 0.88 | ✗ | 1: accepted. **Wrong accept**: rules 3 and 4 don't catch it |

**Result:**

- **Rule 1:** 12 of 13 `root_cause` reports named the right cause: 9 of 9 in round C and 3 of 4 in fresh round D
  (Wilson 95% interval 67–99%). The one wrong report, D3, is why a quick evidence check stays in rule 1.
- **Rules 3 and 4:** in round C they catch the two flaws in correct reports (C8's commit-time mix-up, C4 stopping at
  the first cause). In round D they raised no false alarms but missed D3.
- **Rule 2:** every report that wasn't a clear root cause went to review.
- **Rule 5 (added after D3):** it catches D3, which says the bug "was not introduced by the latest commit". None of the
  other 14 reports clears the newest change, so it adds no extra reviews. It was written after seeing D3, so it still
  needs new bugs to test it.
