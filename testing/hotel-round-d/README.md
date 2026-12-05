# Hotel round D: vpsmon vs plain Qwen Code, 4 new bugs

Same setup as [round C](../hotel-round-c/README.md): the DeathStarBench `hotelReservation` app on 4 Multipass VMs.
Each bug is hidden in a normal-looking code change. vpsmon ran on version b7ea1f2. The baseline is the same model
(`qwen/qwen3.8-27b`) in Qwen Code with read-only SSH.

New in round D: both sides ran **at the same time on the same deploy** (`run-pair.ps1 -Follow`). vpsmon's runner
writes `<bug>-start.txt` when its investigation starts (the alert names, or "question"). Qwen's runner waits for that
file and starts at the same moment, with the same alert text or the same question.

## Results

| Bug | Started by | vpsmon | Qwen | vpsmon min | Qwen min | vpsmon tokens (inv + update) | Qwen tokens |
|---|---|---|---|---|---|---|---|
| D1 profile cache key prefix | question | ✓ | ✓ | 4.8 | 2.5 | 0.63 + 1.01M | 0.96M |
| D2 slow-log map without a lock | ServiceRestarting alert | ✓ | ✓ | 2.3 | 2.4 | 0.26 + 0.75M | 0.43M |
| D3 last night not checked | question | ✗ | ✗ | 18.5 | 19 | 2.35 + 0.54M | 5.55M |
| D4 8 ms rate budget | question (no alert) | ✓ | ✓ | 6.4 | 2.1 | 0.98 + 0.55M | 0.57M |
| **Total** | | **3 ✓ 1 ✗** | **3 ✓ 1 ✗** | **32** | **26** | **4.2 + 2.85M** | **7.5M** |

✓ solved · ✗ missed. Minutes are investigation time. Tokens are raw totals, cached included.

- **D3:** both blamed the non-atomic capacity check (a real weakness, but not this bug) and missed the off-by-one in
  `stayNights`. Qwen called the change "behaviour-identical". vpsmon read the diff but blamed concurrency.
- **D4:** both found the 8 ms budget. vpsmon also blamed part of the errors on the deploy window (confidence 0.78).
  Qwen's answer was cleaner.
- **D1:** Qwen once listed `/opt/vpsmon` on mon, vpsmon's install folder, which is off limits to it. The listing was
  empty and didn't affect the answer.
- Investigation tokens: vpsmon used 4.2M against Qwen's 7.5M (44% fewer). Counting vpsmon's update runs too, it is
  7.05M against 7.5M.

## Layout

- `patches/`: the 4 bug commits (`git format-patch`, one per branch, applied on hotel `main` 053e04a).
- `answer-keys/answer-key-d.md`: what each bug is and how it was graded.
- `testkit/incidents/`: `run-round-d.ps1` runs D4, D1, D3, D2 through `run-pair.ps1` (restore `clean-d`, deploy,
  then `run-c.ps1` for vpsmon and `run-q.ps1 -FollowFile` for Qwen). `snap-d.ps1` saved the `clean-d` snapshot.
  `common.ps1` reads passwords from `secrets.env`, which is not included. The infra and helper scripts are the same
  as in round C.
- `results/vpsmon/<bug>/`: graded investigation, update run, alerts, signals, and how it started (`start.txt`).
- `results/qwen/<bug>/`: prompt, full Qwen Code log (`qwen.jsonl`), summary, alerts, and signals.

Do not copy `answer-keys/` or `patches/` onto the test VMs: the agents under test must not be able to read them.
