**Runs used as references**

| Run | What it is | Where the data is | Used in |
|---|---|---|---|
| B1 | First run, 2026-12-03: memory build and 1 alert investigation | `benchmark/results/B1/` | §1.1 (memory build) |
| B2 | Main run, 2026-12-03: 6 bugs already in the code before the memory build, 11 investigations | `benchmark/results/B2/` | §1–§3 |
| SBS, with memory | Same 6 bugs, 2026-12-03/04: 5 investigations | `benchmark/results/SBS/mem/` | §1–§3 |
| Round C | 11 new bugs, each deployed as a new release, 2026-12-02/03: 11 investigations + 11 memory updates | branch `hotel-test-roundd-c`, `testing/hotel-round-c/results/vpsmon/` | §1–§3 |
| Round C, Qwen Code | Baseline: Qwen Code 0.29.3, same model, 8 of the round C bugs | branch `hotel-test-roundd-c`, `testing/hotel-round-c/results/qwen/` | §3.2, §3.4, §3.5 |

---

## 1. Level 1: the constraint

Every step of an investigation is a call to a paid language model, so **tokens are money and time**.

| Constraint | Value | Where it is set |
|---|---|---|
| Model | Qwen3.8 27B (`qwen/qwen3.8-27b`) through OpenRouter, paid per token (but if   Qwen was hosted locally this shouldn't be an issue) | vpsmon settings |
| Token budget per investigation | 2,000,000 (default, the user can change it) | `investigation_max_tokens` in `vpsmon/config.py`, shown on every report |
| Token budget per memory run | 3,000,000 by default; we raised it to 4,500,000 for the first build | `memory_max_tokens` in `vpsmon/config.py`, `build-run.json` |
| What happens at the limit | the last call may only submit the report; if it does not, vpsmon saves one itself with verdict "not enough evidence" | `test_budget_forces_report_then_auto_report` |

**Why the budget exists:** it protects the user's bill. A confused agent cannot loop and spend money forever.

**The model can also run locally.** vpsmon talks to the model through LiteLLM, so any OpenAI-compatible server
works (set `base_url`), including Ollama or vLLM on the user's own machine (`DESIGN.md`). Qwen3.8 27B has open
weights. Run locally, there is no bill per token; the limit becomes the hardware: a GPU that can hold a 27B model,
and slower answers. The token budget still matters then, because tokens are time. We tested only the paid,
hosted setup.

Cached input tokens count at 10% toward the budget (`CACHED_WEIGHT = 0.1` in `vpsmon/agent/runner.py`), because
providers charge much less for them.

### 1.1 How much of the budget was used

Most investigations used only a small part of the 2M budget. Across B2 (11), SBS (5) and round C (11),
**none of the 27 reached it.**

| Budget used | B2 + SBS | Round C | **All (of 27)** |
|---|---|---|---|
| under 250k (an eighth of the budget) | 7 | 6 | **13** |
| 250k to 500k | 5 | 4 | **9** |
| 500k to 1M | 3 | 1 (C11, 622k) | **4** |
| over 1M | 1: C11 in B2 (1.02M) | 0 | **1** |
| **reached 2M** | 0 | 0 | **0** |

The middle investigation used about **305k tokens, 15% of the budget**. For investigations the budget is a safety
limit, not something the agent normally hits.

**Memory runs** have their own budget, counted the same way:

| Memory run | Budget | Used | Share | Time | Cost |
|---|---|---|---|---|---|
| First build, round C | 4M | 3.25M | 81% | 58 min | $0.29–1.84 (estimated, see below) |
| First build, B1 | 4.5M | 4.05M | 90% | 73 min | $0.36–2.32 |
| First build, B2 | 4.5M | 4.14M | 92% | 101 min | $0.36–2.34 |
| Update after a code release (round C, 11 runs) | 3M | 43k–325k | 1–11% | 1–11 min | $0.007–0.21 each, $0.03–0.11 on average |

The first build is the one place where the budget is tight: it used 81–92% of its budget, and the default of 3M
would not have been enough for any of the three. Updates after a release are small.

For the round C build only the counted total was saved (round C `REPLICATE.md`, §5.8), so its cost assumes the
same cache share as the B1 and B2 builds.

### 1.2 The memory build: pay once, use many times

The knowledge graph is paid for once per system, then every investigation uses it without paying for it again.

| Memory cost | Tokens (counted the budget's way) | Cost |
|---|---|---|
| First build, once per system | about 4.1M | $0.36–2.34, about the same as the whole B2 run (11 investigations, $0.30–1.82) |
| Update after each code release | about 0.19M on average (round C, 11 releases) | $0.03–0.11 |

The more investigations use the graph, the smaller the build's share of each one.

---

## 2. Level 3: measured under stated conditions

### 2.1 Conditions

| Condition | Value |
|---|---|
| Test system | hotel booking app (DeathStarBench hotelReservation) on 4 VMs |
| Model | Qwen3.8 27B through OpenRouter, pinned to the providers **Modal and River**, fallbacks off |
| Runs | B2 (11 investigations), SBS with memory (5), round C (11): **27 investigations, all counted, failed ones included** |
| Data | `inv-N.json` and `investigation.json`: `tokens_raw`, `tokens_cached`, `started_at`, `ended_at`; `build-run.json` and `update-run.json` for memory |

### 2.2 How we turned tokens into dollars

vpsmon's model setting allowed only two providers, Modal and River (saved in the memory export,
`benchmark/results/B2/memory/MEMORY.md`). Their prices on `https://openrouter.ai/qwen/qwen3.8-27b`, read on
2026-12-04, per million tokens:

| Provider | Input | Output |
|---|---|---|
| Modal | $0.04 | $2.30 |
| River | $0.10 | $2.00 |

**Most tokens are cached.** Each model call sends the whole conversation again. The provider has already seen
most of it and serves it from its cache. In our runs **86–90% of all tokens sent were cached**. So we count tokens
the way vpsmon's budget does: new tokens in full, cached tokens at 10%. We call this **counted tokens**. For
example, the first memory build sent 21.8M tokens in total, but 19.6M of them were cached: **4.1M counted**.

**Cost range.** We do not know which of the two providers served each call, or how much each charges for cached
tokens (not listed). So every cost is a range:
- **Low:** all Modal, cached tokens at 10% of the input price.
- **High:** all River, cached tokens at the full input price.

**Output tokens.** The traces store input and output together. We estimated output from the text and tool
arguments the agent wrote (characters ÷ 4): **0.3–0.9%** of all tokens.

### 2.3 Usage, time and cost

| What | Count | Counted tokens | Time | Cost | **Per investigation (average)** |
|---|---|---|---|---|---|
| Easy bug: B, "cheapest hotels" question (B2 inv 3) | 1 investigation, 1 bug | 0.12M | 2 min | $0.01–0.07 | — |
| Hard question: C11, "full hotels" (B2 inv 6) | 1 investigation, 1 bug | 1.02M | 63 min | $0.07–0.45 | — |
| B2 run | 11 investigations (9 done, 1 failed, 1 stopped), 6 bugs | 3.7M | 214 min (157 for the 9 done) | $0.30–1.82 | 0.34M, 19 min, $0.03–0.17 |
| SBS with memory | 5 investigations (5 done), 6 bugs | 2.0M | 86 min | $0.17–0.99 | 0.41M, 17 min, $0.03–0.20 |
| Round C | 11 investigations (10 done, 1 failed) + 11 memory updates, 11 bugs | 2.95M + 2.13M | 105 + 59 min | $0.58–2.67 | 0.46M, 15 min, $0.05–0.24 (update included) |
| **All runs** | **27 investigations + 11 updates** | **10.8M** | **464 min** | **$1.05–5.48** | **0.40M, 17 min, $0.04–0.20** |
| First memory build, round C | 1 build | 3.25M | 58 min | $0.29–1.84 | — |
| First memory build, B2 (also used by SBS) | 1 build | 4.1M | 101 min | $0.36–2.34 | — |

The B2 time includes the failed investigation (55 min, the laptop froze). Raw totals (cached included) are about
5x larger: 49.7M for all runs, 21.8M for the build.

### 2.4 Time by kind of task

| Kind of task | Examples | Time |
|---|---|---|
| A clear question about one feature | B, C9 | **2–19 min** |
| A general health review | C5 | 7–12 min |
| An alert bundle (several alerts at once) | C8 + A | **18–24 min** |
| A misleading question (another bug hides it) | C11 | 38–63 min |
| Round C, one bug each | 11 bugs | 3–29 min, 9.5 min on average |

### 2.5 Cost per successful task

A success = a bug found with its root cause, as graded in criterion 5. **Failed and stopped runs are included in
the cost.** Round C includes the memory update after each release.

| Run | Investigations | Bugs found | Total cost | **Cost per bug found** |
|---|---|---|---|---|
| B2 | 11 (1 failed, 1 stopped) | 4 of 6 | $0.30–1.82 | **$0.07–0.46** |
| SBS with memory | 5 | 5 of 6 | $0.17–0.99 | **$0.03–0.20** |
| Round C | 11 (1 failed) | 10 of 11 | $0.58–2.67 | **$0.06–0.27** |
| **All three** | **27** | **19** | **$1.05–5.48** | **$0.06–0.29** |

The first memory build is paid once and shared by every investigation after it. With the build added:
- B2 and SBS (one shared build, $0.36–2.34): **$0.09–0.57 per bug found**.
- Round C (its own build, $0.29–1.84): **$0.09–0.45 per bug found**.

**Answer: between 6 and 29 cents and 2 to 63 minutes per bug found.** Time is the real limit, not money.

---

## 3. Level 5: varying the limiting condition

All costs use the range from §2.2: **low** (Modal, cache discount) – **high** (River, no cache discount).

The real limit is **time** (§2.5), with money second. Below we vary what changes them: the trigger and the state of
the system change the time (8 vs 12 min, 29 vs 63 min), and the design and the provider change the money.

### 3.1 Failed attempts are counted

Every failed or stopped investigation is inside the totals and the cost per bug in §2.5.

| Investigation | What happened | Counted tokens | Cost |
|---|---|---|---|
| B2 inv 8 | failed: the laptop restarted mid-call | 49k | $0.003–0.015 |
| B2 inv 9 | stopped by us: chasing noise after the restart | 66k | $0.004–0.03 |
| Round C, C11 | failed: broken report, then a provider error (criterion 6) | 622k | $0.05–0.32 |
| **Total** | **3 of 27 investigations** | **737k, 7% of all** | **$0.06–0.36, 5–7% of the cost** |

An early failure costs almost nothing. A late one costs more: C11 failed after doing most of its work, so it is
the most expensive failure. Retry repeats that cost.

### 3.2 Condition 1: what starts the investigation (round C)

The same 11 bugs, the same model. 7 bugs started from an alert sent by Alertmanager, 4 from a customer question
typed in the dashboard (`trigger` in each `investigation.json`; grades from `testing/hotel-round-c/README.md`).

| Trigger | vpsmon solved | vpsmon average time | vpsmon average counted tokens | Qwen Code solved (bugs it ran) |
|---|---|---|---|---|
| **Alert** (C2, C4, C5, C8, C9, C10, C16) | **7 of 7** | 8 min | 0.24M | 4 of 5 (C9 partial) |
| **Customer question** (C1, C7, C11, C17) | 3 of 4 (C11 missed: report lost) | 12 min | 0.32M | 1 of 3 (C7 partial, C11 missed) |

Alerts give the agent exact names, times and numbers; a question in a customer's words gives it less to start from,
so it is slower, costs more and is less reliable. With 4 questions this is a hint, not a proven gap.

### 3.3 Condition 2: the state of the system (the same bug, C11)

C11 ("show all hotels" when the availability check fails) was investigated three times, with the same question.

| C11 when... | Run | Result | Time | Counted tokens |
|---|---|---|---|---|
| another bug (C8) is live at the same time | B2 inv 6 | missed: blamed C8 | 63 min | 1.02M |
| another bug (C8) is live at the same time | SBS inv 3 | missed: blamed C8 | 38 min | 0.79M |
| it is the only bug | round C | **found the cause** (then the report broke, criterion 6) | 29 min | 0.62M |

With C8 live, bookings fail before C11 can show, so C8 is a full answer to the complaint. Alone, C11 was found
faster and cheaper. The state of the system changed the result more than any setting did.

### 3.4 Condition 3: a simpler design on the same model (round C)

vpsmon against Qwen Code 0.29.3 (a general coding agent), same model, the 8 bugs both ran
(`testing/hotel-round-c/README.md`, branch `hotel-test-roundd-c`). Qwen Code saves input, cached and output tokens
apart (`results/qwen/<bug>/summary.txt`), so its cost needs no output estimate.

| | vpsmon | Qwen Code |
|---|---|---|
| Bugs solved | **7 of 8** | 5 of 8 |
| Time (investigations) | 82 min, plus 43 min of memory updates | **70 min** |
| Counted tokens | 2.09M investigations + 1.41M updates + 3.25M first build | 4.39M |
| Output tokens (the expensive kind) | about 0.12M | 0.44M |
| Total cost | $0.40–1.77, or $0.69–3.61 with the whole first build | $1.18–3.70 |
| **Cost per bug solved** | **$0.06–0.25**, or **$0.10–0.52** with the whole first build | **$0.24–0.74** |

**vpsmon costs 3 to 4 times less per solved bug**, or 1.4 to 2.4 times less if the whole first build is charged to
these 8 bugs (it also served the other 3). Both use the same model, so vpsmon stays cheaper at both price ends.
**Qwen Code was faster:** 70 vs 82 minutes, and it has no memory update to wait for.

### 3.5 Condition 4: the provider and the cache price

The same 27 investigations and 11 updates cost **$1.05** at the low end and **$5.48** at the high end. The biggest
part of that 5x gap is the cache price, because 86–90% of tokens are cached. The ranking does not change: vpsmon
stays cheaper than Qwen Code at both ends.

---

## 4. When cost, time or reliability changes the recommendation

| # | Finding | What we recommend |
|---|---|---|
| 1 | Started from an alert, vpsmon solved 7 of 7 in 8 min on average; from a customer question, 3 of 4 in 12 min (§3.2) | **Connect Alertmanager**: that is where vpsmon is most reliable. Check reports that start from a vague question more carefully. |
| 2 | Bundles of many alerts take 18–24 min, misleading questions up to 63 min, clear questions 2–19 min (§2.4) | vpsmon is for **finding the root cause**, not for first response. If you already know the symptom, ask a direct question: it is faster. |
| 3 | The first memory build costs about the same as one full test run, then every investigation uses it (§1.2) | Build memory once for a system you will watch for a long time. Updates after each release are cheap ($0.003–0.20). |
| 4 | Failures cost 5–7% of all spending; a late failure like C11 is the expensive kind (§3.1) | Press **Retry** after a failure. Making the report harder to break (criterion 6) would save the most. |
| 5 | 86–90% of tokens are cached, so the cache price drives the bill (§3.5) | Choose a provider that discounts cached tokens. It changes the bill, not the result. |
| 6 | vpsmon is 1.4–4x cheaper per solved bug than a general coding agent on the same model, and solved 7 of 8 vs 5 of 8; the coding agent was faster (§3.4) | For this job, use vpsmon rather than a general coding agent: cheaper and more accurate on subtle bugs. To make it faster too, investigate before the memory update runs. |
| 7 | C11 was missed twice while C8 was live, and found when it was alone (§3.3) | When two bugs overlap, the loud one hides the quiet one. **After fixing a bug, ask the question again.** |
