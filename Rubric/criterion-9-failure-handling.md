## 9. Failure handling

**The failure: the agent's final report is broken and the model provider then refuses the run (C11, round C).** This
is a real failure from a graded run, not a staged one.

**Failure Matrix:**

| Failure | Where seen | Expected | Actual | Retry or fallback | What the user sees |
|---|---|---|---|---|---|
| Report with a wrong field | C8, round C (event at 09:13:59) | vpsmon sends the error back, the agent fixes it | same: the agent removed a stray `kind` field and resubmitted 12 s later | the error goes back to the agent (`tools.py:458`) | a normal report, `root_cause` 0.90 |
| Report with broken JSON, then a provider error | **C11, round C** | same as C8 | the error went back, but the next model call failed with `BadRequestError ... LiteLLM Retried: 3 times` | 3 automatic retries by LiteLLM, then the run is marked failed (`runner.py:312`) | status **failed**, the error text, and a **Retry** button. No report |
| vpsmon dies mid-investigation | **B2 inv 8** (the laptop restarted) | the run is not left "running" forever | at the next start, it was marked failed: "vpsmon restarted during the investigation; retry it" (`runner.py:200`) | queued investigations start again; running ones need Retry | status **failed** with that message |
| Agent stops without a report, or the budget runs out | tests only: `test_budget_forces_report_then_auto_report`, `test_nudges_then_auto_report` | no silent loss | vpsmon saves "not enough evidence" with the agent's last message | the last call may only submit the report | a report with verdict `insufficient_evidence` |

**C11 end to end**
([trace](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-c/results/vpsmon/C11/investigation.json),
events 563–574):

1. After 26 minutes, the agent had found the cause: the new "show all nearby hotels" fallback in
   `frontend/server.go`. It checked one last log line (ref E117) and saved its plan with refs.
2. 15:54:56: it called `submit_report`. The JSON was cut at character 3148. vpsmon answered
   `ERROR: bad JSON arguments`.
3. 15:55:00: the next model call failed with a 400 error. LiteLLM retried 3 times and got the same error each time.
4. vpsmon marked the investigation **failed**, kept the error, and saved no report.

**Cost:** 29 minutes and 622k counted tokens lost ($0.05–0.32, criterion 8). The user got nothing to read except the
event log. We didn't press Retry in round C, so C11 is graded a miss.

**Harder variation: vpsmon itself dies mid-investigation (B2 inv 8).** This is worse than a failed model call,
because nothing is left running to write the error
([inv-8](https://github.com/zenabbbb/VPS_monitoring_agent/blob/benchmark-results/benchmark/results/B2/invs/inv-8.json)):

- **Final state:** at the next start, `recover()` marked it `failed` with "vpsmon restarted during the
  investigation; retry it". No half-written report and no run stuck as "running".
- **No side effects:** the monitoring agent has no write tools (`test_tools_are_read_only`), so a crash can't leave a
  server half-changed. Neither C11 nor inv 8 wrote to the cheatsheet or graph before failing, so nothing from a
  failed run stays in memory. In read-write mode, only the memory agent writes (config log changes), and it tests
  each change before applying it: a dry run on copies of the files, then Jev, then a test command and a health check
  after applying. If any step fails, everything is restored (DESIGN.md §8).
- **Recovery:** Retry starts a new investigation with the same question, alerts and budget
  (`test_model_error_fails_then_retry`). After the restart, new alerts from the boot started inv 9, which we stopped
  because it was chasing restart noise.
