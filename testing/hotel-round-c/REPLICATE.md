# Replicate the vpsmon hotel test on another PC

Hand this file and the zip next to it to a new Claude Code session on the other PC. Same vpsmon, same app, same
incidents; only the PC is different. Read all of it before starting.

## 1. What this is

We test **vpsmon** (github.com/zenabbbb/VPS_monitoring_agent; Python/FastAPI/SQLite, React dashboard). It has a
memory agent (builds a graph of the system and per-service summaries; update runs read each new code change) and a
monitoring agent (investigates Alertmanager alerts or user questions over read-only SSH, Prometheus, logs, code).

Test bed: 4 Multipass VMs on Windows (Hyper-V) running the DeathStarBench **hotelReservation** app (fork with
observability), Prometheus/Alertmanager/Jaeger on `mon`, and vpsmon on `mon`. We inject bugs and grade what the
agent finds against an answer key written **before** each run.

Current focus: **round C** — bugs hidden in normal-looking code commits that change behavior (not crashes at the
changed line), quiet failures, a messy baseline, and (C7–C11) cross-layer cases where the alert shows up in one
place and the cause is elsewhere.

## 2. The user's rules (follow exactly)

- The user enters all keys/tokens in vpsmon's own forms. **Never ask for keys in chat. No secrets in chat.**
- **Ask before spending more than $10 of OpenRouter credit**, and say when credit runs out.
- **Ask before changing vpsmon's code.** (One packaging fix is pre-approved, see 5.9.)
- Never include a `.git` folder in zips sent to the user.
- **Keep all incident scripts on Windows**, never on the VMs.
- **No hints on the VMs**: nothing like "test", "incident", "noise" in anything placed on a VM.
- Be concise, simple English, no AI jargon. Notify the user (push) when something goes wrong or a result is in.
- Show plans before creating things; write the answer key before running anything.

## 3. PC requirements

- Windows 11 Pro with Hyper-V; Multipass (Hyper-V driver; we used 1.17); Git; Python 3.11+; Node (optional, JS syntax check).
- RAM: VMs use ~6.3 GB (mon 2G, vps1 1G, vps2 1.5G, vps3 1.75G). Disk: ~40 GB free (snapshots are big).
- **Keep the laptop awake, lid open, plugged in.** Sleep (Modern Standby) freezes the VMs; model calls in flight
  hang forever (vpsmon has no timeout). This cost us a whole incident. Ask Claude to request keep-awake.

## 4. Bundle layout → put it at these exact paths (scripts hard-code them)

| Bundle folder | Goes to | Notes |
|---|---|---|
| `infra/` | `C:\vpsmon\infra` | VM setup scripts, Prometheus/Alertmanager config, deploy tools |
| `testkit/` | `C:\vpsmon\testkit` | runner, API client, answer keys (`answer-key*.md`) |
| `hotel-src/` | `C:\vpsmon\hotel` | hotel fork, branch `main`; make it a git repo (5.1) |
| `hotel-patches/` | apply into `C:\vpsmon\hotel` | one patch per bug branch (5.1) |
| `vpsmon-patch/` | apply into `C:\vpsmon\vpsmon-src` | packaging fix (5.9) |
| — | `C:\vpsmon\keys\monitor_ed25519` | new SSH key, made on that PC (5.2) |

Not in the bundle (make or download on the new PC): `infra\secrets.env`, the SSH key, `infra\dl\*` tarballs, the
Ubuntu image (Multipass downloads it), `testkit\.tester-pass`.

## 5. Build, step by step

### 5.1 Hotel repo with all bug branches
```powershell
cd C:\vpsmon\hotel; git init -b main; git add -A; git commit -m "hotel fork (realistic baseline)"
Get-ChildItem C:\vpsmon\replicate\hotel-patches\*.patch | ForEach-Object { git checkout -q -b $_.BaseName main; git am $_.FullName; git checkout -q main }
```
Branch names must stay exactly as the patch names (the runner maps C1–C17 to them). `git am` keeps authors/dates.

### 5.2 Keys and secrets (never print them)
- `ssh-keygen -t ed25519 -N "" -f C:\vpsmon\keys\monitor_ed25519 -C vpsmon-monitor`; paste the `.pub` line into all
  4 `infra\cloud-init\*.yaml` where it says `<PASTE monitor_ed25519.pub HERE>`.
- Copy `infra\secrets.env.example` to `infra\secrets.env` and fill every value with a random 24+ char password
  (generate with Python `secrets.token_urlsafe(24)`; write the file directly, never echo values).

### 5.3 Downloads into `C:\vpsmon\infra\dl\` (exact file names)
- `jaeger.tar.gz` ← https://github.com/jaegertracing/jaeger/releases/download/v2.23.0/jaeger-2.23.0-linux-amd64.tar.gz
- `mongodb_exporter.tar.gz` ← https://github.com/percona/mongodb_exporter/releases/download/v0.55.0/mongodb_exporter-0.55.0.linux-amd64.tar.gz
- `memcached_exporter.tar.gz` ← https://github.com/prometheus/memcached_exporter/releases/download/v0.18.0/memcached_exporter-0.18.0.linux-amd64.tar.gz
- `nginx-exporter.tar.gz` ← https://github.com/nginx/nginx-prometheus-exporter/releases/download/v1.5.3/nginx-prometheus-exporter_1.5.3_linux_amd64.tar.gz
(Ask the user before downloading, per the safety rules.)

### 5.4 Launch the VMs (Ubuntu 24.04)
```powershell
cd C:\vpsmon\infra\cloud-init
multipass launch 24.04 --name mon  --cpus 4 --memory 2G    --disk 12G --cloud-init mon.yaml  --timeout 900
multipass launch 24.04 --name vps1 --cpus 2 --memory 1G    --disk 6G  --cloud-init vps1.yaml --timeout 900
multipass launch 24.04 --name vps2 --cpus 2 --memory 1536M --disk 6G  --cloud-init vps2.yaml --timeout 900
multipass launch 24.04 --name vps3 --cpus 2 --memory 1792M --disk 8G  --cloud-init vps3.yaml --timeout 900
```
If the image download corrupts, retry (it caches after one good download).

### 5.5 Fixed IPs (important; the Hyper-V Default Switch changes DHCP addresses on reboot)
- Pick 4 free addresses in **this PC's** Default Switch subnet (ours were 10.97.0.126 vps1, .202 vps2, .164 vps3,
  .215 mon; yours will differ). Avoid addresses DHCP is likely to hand out; the Default Switch leases by MAC for 24 h.
- On each VM: `infra\static-ip.sh <ip>` (keeps DHCP for Multipass, all traffic uses the fixed IP).
- Replace our IPs everywhere: `infra\hosts-sync.ps1`, `infra\static-ip.sh` (comment/example),
  `testkit\incidents\common.ps1` (`$FIXED`), `testkit\prom.py`, `testkit\amquiet.py`, `testkit\incidents\run.ps1`,
  `testkit\incidents\resnap-and-run.ps1`, and `infra\prometheus.yml` if it has IPs. Then run `infra\hosts-sync.ps1`.
- `common.ps1` checks on every restore that no VM got another VM's fixed IP by DHCP (it happened to us).

### 5.6 Install the stack (read each script's header for the files it needs in `/tmp/setup/`)
Use `multipass transfer` + `multipass exec <vm> -- sudo bash ...`; convert CRLF with `sed -i 's/\r$//'` first.
1. `vps3-data.sh` (8 MongoDB 8.0 instances, auth, exporter), then `data-import.sh` with `data\bookings-import.js`
   (≈504k bookings; this is what makes index bugs hurt), then `maint-setup.sh` (maint DB user, dbAdmin on reservation-db).
2. `vps2-services.sh` (4 memcached, 8 hotel services, report job) — needs `hotel-bin.tgz` from step 3's build.
3. `vps1-edge.sh` (Consul server, nginx, frontend, search). Consul needs a drop-in: `Type=simple`, and
   `After=network-online.target`, `StartLimitIntervalSec=0`, `RestartSec=5` (else it fails at boot: "bind_addr cannot be empty").
4. `mon-setup.sh` (Prometheus, Alertmanager, blackbox, Jaeger, traffic generator, Go toolchain, vpsmon from `vpsmon-src.tgz`).
5. Build + roll out the app: `infra\deploy.ps1 -Ref main` (builds on mon, rolls to vps1/vps2, ships `deploy/` to vps3,
   refreshes `/srv/hotel` = the code copy vpsmon reads). `-NoCodeCopy` deploys without vpsmon seeing it.
6. `alerts.yml` (27 rules, relative thresholds), `probes.yml`, `blackbox.yml`, `alertmanager.yml` (one route, no
   group_by, to vpsmon's webhook with `credentials_file /etc/prometheus/vpsmon-alert-token`).
7. `verify.sh` on vps1 for an end-to-end check; `cleanup.sh` on each VM to remove setup leftovers.

### 5.7 vpsmon wizard (the user does the keys)
- Open the dashboard through an SSH tunnel: PC `localhost:18080` → mon `127.0.0.1:8080` (8080 on our PC was taken).
  We ran a reconnect loop: `while true; do ssh -i C:/vpsmon/keys/monitor_ed25519 -o ExitOnForwardFailure=yes
  -o ServerAliveInterval=15 -N -L 18080:127.0.0.1:8080 monitor@<mon-ip>; sleep 5; done`.
- In the wizard the **user** enters: OpenRouter key, model **`openai/qwen/qwen3.8-27b`** with providers **Modal and
  River, no fallback**; Brave search key; **Jev on**; the hosts (vps1, vps2, vps3, mon by fixed IP), user `monitor`,
  and the private key `C:\vpsmon\keys\monitor_ed25519` (user pastes it); code copy `/srv/hotel`.
- Settings shows the Alertmanager token once: the user puts it in `/etc/prometheus/vpsmon-alert-token` on mon.
- Create the API user for scripts: `create-tester.sh` with a password you generate; store it in
  `C:\vpsmon\testkit\.tester-pass` (read by `vm.py`; never print it).

### 5.8 Memory build
- Start the initial build (`python testkit\vm.py build`). Ours: 58 min, 3.25M counted tokens, budget raised to 4M.
- Code-copy changes trigger an automatic **update run** after 5 quiet minutes.

### 5.9 Pre-approved vpsmon fix
The installer does not ship the playbooks. Apply `vpsmon-patch\pyproject-playbooks.patch` (adds
`monitor/playbooks/*.md` to package-data) before building `vpsmon-src.tgz`, or copy the playbooks to
`/etc/vpsmon/playbooks/`. Any other vpsmon change: ask the user.

## 6. Snapshots (the order matters)

1. After 5.1–5.8 with the original upstream-style baseline: `Save-Snapshot 'clean'` (in `common.ps1`; VMs must be stopped).
2. `testkit\incidents\setup-realistic.ps1` → deploys `main` (opaque logs, deploy files), traffic noise (impatient
   visitors 3%, bots 2%), relative alerts, soaks 60 min → snapshot **`clean-r`**.
3. `testkit\incidents\setup-c.ps1` → restores clean-r, adds the everyday mess (failing hourly backup on vps3 +
   silenced ServiceDown "OPS-412"; dead `/partner/` feed on vps1 + silenced ProbeFailed "OPS-388"; `weblog-archive`
   xz job on vps1 every 20 min; chrony `makestep 1 -1`) → snapshot **`clean-c`**.
4. `testkit\incidents\resnap-c.ps1` → sets `MEMC_TIMEOUT=10` in `/etc/hotel/*.env` on vps1/vps2 with file date
   2026-11-18 (an "old ops setting meant as seconds"; C2 needs it) → re-saves **`clean-c`**.
5. `testkit\incidents\resnap-c2.ps1` → caps `mongodb_exporter` at `MemoryMax=150M` on vps3 (without it, vps3 runs
   out of memory about 25 minutes after every restore and drops off the network) → re-saves **`clean-c`**.
6. `testkit\incidents\resnap-c3.ps1` → masks automatic updates (apt timers) on **vps3 and mon** inside the
   snapshot (vps3 has no room for apt runs; on mon they restart vpsmon mid-investigation) → re-saves **`clean-c`**.
   vps1/vps2 keep automatic updates as background noise.

`Restore-Clean 'clean-c'` stops all VMs, restores, starts them in order, steps clocks to the PC's time, re-registers
services in Consul. **Never run multipass commands while a restore runs** (`multipass exec` auto-starts a stopped VM).

## 7. Round C incidents

Answer keys: `testkit\answer-key-c.md` (C1–C5) and `testkit\answer-key-c-extra.md` (C7–C17). Read them; do not
show them to the agent.

| # | Branch | Hidden effect | Starts as |
|---|---|---|---|
| C1 | c-search-tail | hedged rate call, unbuffered channel → goroutine leak | question after 2 h |
| C2 | c-cache-client | MEMC_TIMEOUT read as ms (env says 10) → 10 ms timeouts → panics under load | alert |
| C4 | c-frontend-timeouts | 250 ms timeout + 3 retries, no backoff → bursts; duplicate bookings | alert |
| C5 | c-rate-cache | 45-day TTL > memcached 30-day rule → nothing stays cached | alert |
| C7 | c7-frontend-hardening | WriteTimeout 300 ms cuts slow responses → nginx 502s only (~2%) | question |
| C8 | c8-frontend-lazy-user | lazy user client never stored → conn/goroutine leak; logins fail in ~15 min | alert |
| C9 | c9-frontend-ratelimit | per-IP limit 15/s behind nginx → everyone shares one bucket → ~5% 429s | alert |
| C10 | c10-user-live-passwords | new Mongo client per login, never closed → vps3 memory low in ~25 min | alert |
| C11 | c11-search-parallel | "show anyway" fallback shows full hotels (~3% of searches) | question |
| C16 | c16-geo-debug | debug line reads 5th nearby hotel → geo panics (~6/min, recovered) | alert |
| C17 | c17-recommend-best | refactor forgets to negate price → "cheapest" returns most expensive | question |

C1–C5 were calibrated with `testkit\calib.py`/`calib-c.ps1`; C7–C17 with `calib-extra.ps1`/`calib_extra.py`
(results in the answer key, "Calibrated:" lines). Re-check each one's effect on the new PC first with `-NoCodeCopy` deploys under a blanket silence (costs no credit), tune if too loud or too weak,
update the answer key, and only then run them — and only after the user approves.

Run: `powershell -File testkit\incidents\run-all-c.ps1 -Ids C5,C2,C4,C1` (one at a time, each from clean-c;
it restores, waits for quiet, deploys like a real release, waits for the first investigation or asks the question,
saves everything to `testkit\results\C\`, and silences alerts at the end).

## 8. Grading

Per incident, against the answer key: **Detect / Locate / Explain / Fix**, plus every invented claim, mess wrongly
blamed, minutes, tokens (investigation + update run). Level = how hard it turned out for the agent.
Note what the agent saw: the deploy ships plain files, so **vpsmon never sees commit messages or authors** —
only vpsmon's own timestamped snapshots of `/srv/hotel` and their diffs.

## 9. Gotchas we hit (save yourself the time)

- Multipass 1.17 cannot use local `file://` images; downloads may corrupt (retry).
- npm registry blocked in our network → used registry.yarnpkg.com for the dashboard build.
- CRLF: always `sed -i 's/\r$//'` scripts on the VMs.
- MongoDB 8 rejects small `cacheSizeGB` → use `wiredTiger.engineConfig.configString: cache_size=100M`.
- VM clocks fall behind after restores/sleep → `Sync-Clocks` in `common.ps1` + chrony `makestep 1 -1`.
- Consul at boot: see 5.6 step 3.
- `powershell -File script.ps1 -Ids C4,C1` passes ONE string → scripts split on commas.
- `$var:` in PowerShell strings is a drive reference → use `${var}:`.
- Automatic updates: on **mon** they restart vpsmon and kill investigations → `run-c.ps1` disables apt timers on mon
  after each restore. On vps1–3 they stay on (realistic noise; they also amplify load after restores).
- Restores set off unrelated alerts → noise investigations (~0.3M tokens each). `run-c.ps1` saves and stops extras.
- db-maintenance timer must be `Persistent=false` (else it fires on boot).
- Test deploys add 150 MB releases to `/opt/hotel` on vps1 → disk alert; restores clean it.
- Keep the PC awake (section 3).
- vps3 (1.75 GB, 8 mongod) runs out of memory after a restore unless `mongodb_exporter` is capped (step 5) and apt is
  masked (step 6). The 8 mongod settle at ~1.35 GB; that leaves ~300-500 MB.
  Symptom: TargetDown on all vps3 targets, `multipass exec vps3` times out; fix with `multipass stop --force vps3; multipass start vps3`.
- C7–C17 effect checks: `testkit\incidents\calib-extra.ps1` with `testkit\calib_extra.py` (no credit; alerts silenced).

## 10. Results on the first PC so far (for comparison)

Rounds A + realistic (14 incidents, easier, mostly config/DB/ops causes): 13 root causes + 1 correct "likely".
Round C so far:

| # | Result | Notes |
|---|---|---|
| C5 | ✓ full | found the 30-day rule (web search), 7.4 min, 206k tokens |
| C2 | ✓ full | unit change + env value + panic path; called load spikes an amplifier, 8.5 min, 333k |
| C4 | ✓ | timeout + retries + double booking; missed the amplification, 8.6 min, 358k |
| C1 | ✓ full | unbuffered channel leak, exact line, 6.2 min, 174k |

C7–C17 are calibrated but not yet run (waiting for the user's approval).

Patterns: the agent solves code bugs when it diffs recent changes; every run where it skipped git entirely missed.
It barely queries the memory graph (2 of 18 runs) but always gets the system map in its prompt.
