# Hotel round C: vpsmon test and Qwen baseline

vpsmon was tested on the DeathStarBench `hotelReservation` app running on 4 Multipass VMs (Windows host, Hyper-V).
Each bug is hidden in a normal-looking code change that only misbehaves at runtime. Every run starts from the same
clean snapshot, deploys one bug, and gives the agent an alert or a vague customer question.

The same bugs were then given to a plain coding agent (Qwen Code with the same model, `qwen/qwen3.8-27b`) to see what
vpsmon's extras (memory graph, system map, playbooks, alert wiring) are worth.

## Results

| Bug | vpsmon | Qwen | vpsmon min | Qwen min | vpsmon tokens (inv + update) | Qwen tokens |
|---|---|---|---|---|---|---|
| C16 geo reads 5th hotel | ✓ | ✓ | 3 | 1.4 | 0.38 + 0.95M | 0.83M |
| C8 user client never saved | ✓ | ✓ | 17 | 8.7 | 1.20 + 0.91M | 2.42M |
| C10 Mongo client per login | ✓ | ✓ | 3.5 | 2.9 | 0.45 + 1.70M | 1.62M |
| C9 rate limit behind nginx | ✓ | ◐ | 7.5 | 2.4 | 0.83 + 0.47M | 1.56M |
| C17 "cheapest" not negated | ✓ | ✓ | 3.7 | 1.6 | 0.72 + 0.26M | 0.55M |
| C7 300 ms write timeout | ✓ | ◐ | 11 | 17.3 | 1.32 + 1.83M | 8.50M |
| C11 "show all hotels" fallback | ✗ | ✗ | 29 | 29.2 | 2.97 + 0.15M | 11.61M |
| C5 cache expiry as a date | ✓ | ✓ | 7.4 | 6.3 | 0.74 + 0.61M | 1.43M |
| **Total** | **7 ✓ 1 ✗** | **5 ✓ 2 ◐ 1 ✗** | **82** | **70** | **15.5M** | **28.5M** |

✓ fully solved · ◐ partial · ✗ missed. Minutes are investigation time (vpsmon's update run not included).
Tokens are raw totals (cached included). Both sides cover the same 8 bugs. Full write-ups: [reports/](reports/).

Other bugs (vpsmon only):

| Bug | vpsmon | vpsmon min | vpsmon tokens (inv + update) |
|---|---|---|---|
| C2 cache timeout unit | ✓ | 8.5 | 1.58 + 1.64M |
| C4 timeout + retries | ✓ | 8.6 | 1.84 + 0.54M |
| C1 search goroutine leak | ✓ | 6.2 | 0.83 + 1.65M |

## How the comparison was kept fair

- Same model, same snapshot, same deploy, same alert text or question at the same minute after the deploy.
- Same read-only `monitor` login on all servers.
- Qwen's prompt: only the four host addresses and the SSH line (what runs where is part of vpsmon's memory).
- Qwen's repo: an exact copy of vpsmon's own code repo (commit messages are only timestamps, no `vendor/`),
  with the release added the way vpsmon records it. Neither side saw the real commit messages in `patches/`.
- Qwen Code's auto-memory off and wiped before each bug; vpsmon stopped during Qwen runs.
- 
## Layout

- `patches/`: hotel changes. `change-*` are the base setup; the others are the bugs (one branch each, applied on `main`).
- `infra/`: VM setup, deploy and monitoring config. `secrets.env.example` shows the variables; the real file is not included.
- `testkit/`: runners. `incidents/run-c.ps1` (vpsmon run), `incidents/run-q.ps1` (Qwen run), `run-all-*.ps1`,
  snapshot and calibration scripts; `qalert.py`, `qrepo.py`, `qsum.py` support the Qwen runs.
- `answer-keys/`: what each bug is and how it was graded (written before the runs).
- `results/vpsmon/<bug>/`: graded investigation, update run, alerts and signals. `results/qwen/<bug>/`: prompt, full
  Qwen Code log (`qwen.jsonl`), summary, alerts and signals.
- `REPLICATE.md`: how to rebuild the whole setup on another PC. The DeathStarBench source it refers to is not included;
  take `hotelReservation` from https://github.com/delimitrou/DeathStarBench at commit `6ecb097` and apply `patches/`.

Do not copy `answer-keys/` or `patches/` onto the test VMs: the agents under test must not be able to read them.
