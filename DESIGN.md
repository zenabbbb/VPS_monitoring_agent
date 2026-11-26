# VPS Monitor: Build Plan (everything except the monitoring agent and its triggers)

## Stack
- Python 3.11+ (Debian 12), FastAPI, SQLite, asyncssh, LiteLLM (exact version pinned, hash-checked), watchdog, bubblewrap.
- Dashboard: React + TypeScript (Vite), served by FastAPI.
- MCP server: HTTP + token, in the same app.
- Install: one install script. It creates a `vpsmon` system user, a Python venv, builds the frontend and adds a systemd service.

## Setup and config
- First visit to the dashboard opens a setup wizard. The wizard writes `/etc/vpsmon/config.yaml`, which can also be edited by hand.
- Wizard fields:
  - Codebase path on the main VPS.
  - For each VPS: name, IP, SSH user, SSH key, notes.
  - LLM: model name, API key, optional base URL.
  - Max tokens per investigation.
  - Max tokens for graph and summaries.
  - Prometheus address (required).
  - Brave Search key.
  - Jev URL.
  - Extra folders to skip.
  - Extra allowed read commands.
  - Access mode: read-only or read-write, one setting for all VPSes, changeable later in settings.
- Secrets (SSH keys, API keys) are kept out of the YAML. They're encrypted in `/var/lib/vpsmon/secrets.enc`, with the master key in a root-only file.
- Dashboard users: several logins, all with equal rights.

## Code copy
- A watcher on the codebase folder waits for 5 quiet minutes, then copies the changed files into a local git repo and commits with a timestamp message (e.g. "2026-11-26 14:00"). The repo is never pushed.
- Skipped when copying:
  - built-in junk: `node_modules`, `venv`, `dist`, `build`, `.git`, caches;
  - your extra folders;
  - secret files: `.env`, `*.pem`, `id_*`, etc.
- After each commit, the memory agent updates only the changed parts of the graph and anything that depends on them.

## Memory agent
- One agent per run. When its context gets close to full, older messages are summarized.
- Works with any model, through LiteLLM.
- Tools:
  - Code copy (Claude Code style): `read_file`, `grep`, `glob`, `list_dir`, `git_log`, `git_diff`, `git_show`. The instructions tell the model to use these and not to read the code file by file.
  - `run_script`: runs the agent's own scripts in bubblewrap. Code copy is read-only, no network, 60 s limit.
  - `ssh_read`: runs read commands on a VPS. In read-only mode, only the built-in read-only list plus your config extras are allowed.
  - `web_search` (Brave) and `web_fetch`: used to find default config files online.
  - Graph tools: `graph_upsert_node`, `graph_upsert_edge`, `graph_delete`, `graph_query`.
  - `write_summary`: service summaries and `system.md`.
  - `suggest_config_log`: replaces the planned `ssh_write` + `add_log_recommendation`. In read-write mode it runs the write flow below.
  - `suggest_code_log`: replaces `propose_code_patch`.
  - `prometheus_query`: lists targets, metric names and series.
  - `update_plan`: the agent's step list. It survives context compaction.
- Light secret filter on everything the agent reads: keys, passwords, tokens and connection strings are masked by pattern. No personal-data anonymizer.
- Token limit: when reached, the partial graph is saved and the build pauses. A dashboard banner asks the user whether to continue. Approving through MCP is off by default and can be turned on per MCP token.
- Docker read access on VPSes that use Docker: through a narrow sudoers rule that allows only `docker ps`, `docker inspect` and `docker logs`. Setup docs provide the line (no `docker logs`: the memory agent does not read log contents).

## Graph
- Stored in SQLite (`nodes` and `edges` tables with JSON details). A fixed script turns it into markdown for the LLM.
- Level 1 and Level 2 follow your spec. Additions:
  - The L1 service node gets a short `logs` list.
  - New L2 kind `log_source` (type resource): path or command, format, what it records, default or custom. Edge: `service writes_to log_source`.
- Config comparison is about log settings only. The agent finds each service's default config online, compares it to the real one, and records the non-default logs.

## Log recommendations
- Stored in a DB table with a status: proposed, blocked, applied, failed or undone.
- Shown in the dashboard and MCP, with a download-as-markdown option.
- Two kinds:
  1. **Service config logs.** In read-write mode they are applied automatically by the write flow below. In read-only mode they are only shown.
  2. **Code logging.** Always a git patch saved on the main VPS for the developer to apply. Never run on servers. Patches are checked by Jev: only adds logging? changes behavior? logs secrets or personal data?

## Write flow (read-write mode, no human approval)
1. The agent proposes the commands, an explanation, a test command and a restore command.
2. Our own parser (no AI) lists what the commands really do. Hard blocks: unreadable commands, deleting files, disk tools, changes to users, passwords, SSH or the firewall, and package installs.
3. Dry run on a copy of the file to get the exact diff.
4. Jev, called by URL, answers 3 questions. Defaults, editable in settings:
   - "Does it do only what the explanation says?" Must be ≥ 0.9.
   - "Risky or destructive?" Must be ≤ 0.1.
   - "Touches anything outside this service's logging?" Must be ≤ 0.1.

   A blocked proposal can be retried at most 3 times.
5. Back up the file, run the commands, run the test. If the test fails, or the service is down after 30 s, restore the backup.
6. Every change goes in the activity log (diff, Jev scores, output) with an Undo button. Also visible through MCP.

## Dashboard pages
- Setup wizard.
- VPS status: SSH reachable, last discovery, Prometheus up.
- Graph browser.
- `system.md` and service summaries.
- Log recommendations and patches.
- Activity log with Undo.
- Agent runs: live progress, tokens used, continue banner.
- Settings, users, MCP tokens.

## MCP tools
- Graph: `get_system_summary`, `list_services`, `get_service_details`, `search_graph`.
- Log suggestions: `list_log_suggestions`, `get_log_suggestion`.
- Changes: `list_changes`, `undo_change`.
- Status: `get_vps_status`.
- `list_paused_builds`, and `approve_continue`: only for tokens where it's turned on.
- Report tools come later, with the monitoring agent.

## Not built now
- Monitoring agent and its triggers.
- Reports.
- Anonymizer.
- Jev hosting (we only call its URL).

## Decisions made while building (please check)

1. **Code copy watcher.** It scans file sizes and times every 30 s instead of using inotify. inotify runs out of watches on big `node_modules` trees. The 5-minute quiet period is unchanged.
2. **Extra hard blocks in the write flow:**
   - `systemctl stop/disable/mask/start/enable`, and `kill`;
   - network tools (curl, wget, ssh, git);
   - interpreters (`bash -c`, python);
   - overwriting a file with `>` or `tee` without `-a`;
   - `mv`;
   - `chmod` that makes files world-writable or setuid;
   - writes to system paths (`/etc/ssh`, `/etc/sudoers*`, `/etc/cron*`, `/boot`, binaries).

   Any command the parser can't classify is also blocked.
3. **Order of a write.** vpsmon runs the edit commands first, then the agent's test command, then the reloads. After 30 s it runs the health check. This is the agent's command list regrouped, not its original order.
4. **Reads in read-write mode** still go through the read-only allowlist. Only `suggest_config_log` writes.
5. **No log contents for the memory agent.** It can't read `/var/log`, `*.log`, `journalctl` output or `docker logs`. It can list them and see journald fields. It also can't read `/proc/*/environ`, SSH keys, `/etc/shadow`, or docker env values (masked or blocked).
6. **The master key** is readable only by the `vpsmon` service user, not root-only. The service has to read it.
7. **The dashboard binds to 127.0.0.1 by default.** Setup is done through an SSH tunnel, so nobody can grab the wizard first. Remote access goes through an HTTPS proxy.
8. **The first full build is started by hand** (Agent runs → Start full build). Update runs start automatically after code changes, once a full build exists.
9. **Limits.** `system.md` defaults to 6,000 characters and service summaries are capped at 4,000. Compaction starts at 75% of the model's context. Script timeout is 60 s, and files over 2 MB are skipped in the code copy. The first four are settings.
10. **Incomplete marking.** When a build pauses, services without a summary are marked incomplete.
11. **SSH host keys** are trusted on first use and remembered. A changed key is refused.
