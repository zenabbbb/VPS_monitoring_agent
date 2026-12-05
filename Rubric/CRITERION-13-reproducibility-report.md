**Runs used as references**

| Run | What it is | Where the data is | Used in |
|---|---|---|---|
| Round C | 8 hidden bugs, each deployed from a clean snapshot, 2026-12-03/04: vpsmon and Qwen Code (same LLM) | branch `hotel-test-roundd-c`, `testing/hotel-round-c/` | 13.2, 13.3 (rerun 1) |
| Round C, bug C11 | The run where the report was lost (broken JSON, then a provider error) | `testing/hotel-round-c/results/vpsmon/C11/investigation.json` | 13.3 (rerun 2) |
| B2, SBS | Same 6 bugs run several times by the same agent | `benchmark/results/B2/`, `benchmark/results/SBS/mem/` | 13.3 (tolerance for a full rerun) |

Branch links: `main` = https://github.com/zenabbbb/VPS_monitoring_agent/tree/main ·
`hotel-test-roundd-c` = https://github.com/zenabbbb/VPS_monitoring_agent/tree/hotel-test-roundd-c

---

# Criterion 13: Reproducibility and report

## 13.1 Repository, setup and report

| What | Where |
|---|---|
| Repository | `main` |
| Setup | README on `main`: "Install", "Preparing each VPS", "Using it" |
| Test setup, step by step | `testing/hotel-round-c/REPLICATE.md` on `hotel-test-roundd-c` |

## 13.2 The main claim and everything it links to

**Main claim:** with the same LLM, vpsmon fully solved **7 of 8** hidden bugs; a plain coding agent (Qwen Code)
fully solved **5 of 8** (2 partial). vpsmon was never worse on any bug and better on 2 (C9, C7).

All paths are on branch `hotel-test-roundd-c`, under `testing/hotel-round-c/`.

| Link | What | Where |
|---|---|---|
| **Version** | vpsmon as installed on the monitoring server by the setup script; Qwen Code 0.29.3; LLM `qwen/qwen3.8-27b` (OpenRouter); hotel app = DeathStarBench `hotelReservation` at commit `6ecb097` | `infra/mon-setup.sh`, `REPLICATE.md` §5.6; `README.md` "Layout" |
| **Inputs** | The bugs, one patch each | `patches/*.patch` |
| | What each bug is and how it is graded, written before the runs | `answer-keys/answer-key-c.md`, `answer-keys/answer-key-c-extra.md` |
| | The exact alert or question each agent got, and the live signals at that time | `results/vpsmon/<bug>/alerts.txt`, `signals.txt`; `results/qwen/<bug>/prompt.txt` |
| **Configuration** | LLM and providers, hosts, read-only `monitor` login, code copy, budgets | `REPLICATE.md` §5.7 |
| | VMs, Prometheus, alert rules, traffic generator | `infra/` (`cloud-init/`, `prometheus.yml`, `alerts.yml`, `traffic/hotel-traffic.py`) |
| | How the comparison was kept fair (same snapshot, same text at the same minute, Qwen memory wiped) | `README.md` "How the comparison was kept fair" |
| **Test commands** | Build the VMs | `python testkit\vm.py build`, then `REPLICATE.md` §5 |
| | Run one bug, vpsmon / Qwen | `testkit\incidents\run-c.ps1` / `run-q.ps1` |
| | Run all bugs | `testkit\incidents\run-all-c.ps1` / `run-all-q.ps1` |
| **Traces** | Every LLM call and tool call of vpsmon, plus its memory update run | `results/vpsmon/<bug>/investigation.json`, `update-run.json` |
| | Qwen Code's full log and final answer | `results/qwen/<bug>/qwen.jsonl`, `summary.txt` |
| **Results** | Table per bug: grade, minutes, tokens | `README.md` "Results" |
| | Grading notes | `results/vpsmon/grading-notes.txt` |
| | Full write-ups | `reports/round-c.html`, `reports/vpsmon-vs-qwen.html` |

**Grading rules:** `REPLICATE.md` §8. Per bug: Detect / Locate / Explain / Fix, plus every invented claim.

## 13.3 What an independent reviewer reruns

Two reruns. Neither needs the VMs or any LLM credit. Together they take about 30 minutes.

### Rerun 1: the main test (re-grade the comparison from the saved files)

1. Check out `hotel-test-roundd-c`. Open `testing/hotel-round-c/`.
2. For each of the 8 bugs (C5, C7, C8, C9, C10, C11, C16, C17):
   - read the answer key entry (`answer-keys/`);
   - read vpsmon's report: `verdict`, `summary`, `evidence`, `recommendation` in `results/vpsmon/<bug>/investigation.json`;
   - read Qwen's final answer: `results/qwen/<bug>/summary.txt`;
   - grade each one as full ✓, partial ◐ or missed ✗ with the rules in `REPLICATE.md` §8.
3. Compare with the table in `README.md`.

**Expected:**

| | Full ✓ | Partial ◐ | Missed ✗ |
|---|---|---|---|
| vpsmon | 7 | 0 | 1 (C11) |
| Qwen Code | 5 | 2 (C9, C7) | 1 (C11) |

**Tolerance:** on each side, at most **1 bug** may move by one step (full ↔ partial, or partial ↔ missed).

**Why this tolerance:** the line between "full" and "partial" is a judgement call. Qwen's C9 and C7 answers found
part of the cause but not all of it, and a second reader could grade one of them either way. A bigger change
would mean the rules in §8 were not clear enough to give the same grade twice. The claim **holds** inside the
tolerance: vpsmon stays at least as good as Qwen on every bug.

### Rerun 2: a failure case (bug C11, the lost report)

**What happened (from the trace):** in `results/vpsmon/C11/investigation.json`, the agent found the cause, but its
`submit_report` call had broken JSON (`bad JSON arguments: Expecting ',' delimiter ... (char 3148)`), and the next
LLM call failed at the provider (`BadRequestError`). End state: `status: failed`, with that error, and a Retry button.

**Part A, check the trace:** open the file and find the two errors above and the `failed` status.
Expected: all three are there. Tolerance: **exact**.

**Part B, rerun the same failure in code** (Linux or WSL; vpsmon does not run on Windows), on `main`:

```bash
uv venv && . .venv/bin/activate && uv pip install -e '.[dev]'
pytest -q tests/test_malformed_report.py tests/test_monitor.py::test_model_error_fails_then_retry tests/test_monitor.py::test_stop_and_recover
```

These tests replay the C11 case with a fake LLM: a broken report, then a provider error → `failed`, and Retry
works; a broken report, then a good one → the report is saved.

Expected: **4 passed**. Tolerance: **exact**. The tests use a fake LLM, so the result does not change from run to run.

### Optional: a full rerun on fresh VMs

Follow `REPLICATE.md` §5–7, then `run-all-c.ps1` and `run-all-q.ps1`. This takes several hours and some LLM credit.

**Tolerance:** the LLM does not give the same answer twice, so the counts can move. Our own repeat runs show by how
much (`benchmark/results/B2/`, `SBS/mem/`): the same agent ran on the same bugs at least twice, and the bugs it solved
cleanly (C8, A, B, C9) were found **every time**. Only the hard cases changed (C5: found 1 of 2 times). So we expect
the clear wins to repeat and allow **±1 bug** on each side, the same as in Rerun 1.

## 13.4 Results of the reruns

**Our own check before handing over (2026-12-05, `main` at `b177c01`, not independent):**

| Rerun | Result | Within tolerance? |
|---|---|---|
| Rerun 2, part B | 4 passed | yes |
| All monitoring tests (`test_monitor.py`, `test_monitor_logs.py`, `test_malformed_report.py`) | 41 of 42 passed; the one failure is the known search-limit test (criterion 12, 12.6) | yes, as expected |

**Independent reviewer:**

| | |
|---|---|
| Reviewer | |
| Date | |
| Commit used | |
| Rerun 1: vpsmon full / partial / missed | |
| Rerun 1: Qwen full / partial / missed | |
| Rerun 1: bugs graded differently from `README.md` | |
| Rerun 2, part A (trace) | |
| Rerun 2, part B (tests) | |
| Within tolerance? | |
