# VPS Monitor: Design

Self-hosted system that builds and keeps up to date the **memory** of an application running on one or more VPSes:
a knowledge graph, short summaries and log suggestions. A Monitoring Agent uses this memory to find the root cause
of production problems and writes a report.

Decisions are marked **[you]** when you decided them, and **[me — please check]** when I chose while building.

---

## 1. What is built and what is not

**Built:**
- code copy;
- memory agent;
- monitoring agent (investigations, Alertmanager, reports, cheatsheet, feedback);
- command safety (code check and Jev);
- write flow;
- log suggestions;
- dashboard;
- MCP server;
- installer;
- tests.

**Not built:** the anonymizer (dropped **[you]**; the light secret mask stays), Grafana, and Jev hosting (we only
call a Jev URL).

---

## 2. Stack and install

- Python 3.11+ on Debian 12, FastAPI, SQLite, asyncssh, bubblewrap. **[you]**
- LLM through LiteLLM, version pinned to 1.108.4. Every dependency is hash-checked at install. Works with Anthropic, OpenAI, Gemini, Ollama and more. **[you]**
- **Default model: Qwen3.8 27B through OpenRouter** (`openai/qwen/qwen3.8-27b`, base URL `https://openrouter.ai/api/v1`). Every OpenRouter call names the providers that may serve it: `llm.providers`, default **Modal and River**, with fallback to others **off**. Why: through the Hugging Face router (mostly the provider Wafer) the nested `details` argument of tool calls arrived empty on most calls (0 of 9 in the tool-call test; 74 of 134 app nodes in an Outline build); Modal and River kept it whole (100% of nodes in four builds). Hugging Face is no longer used. **[you]**
- Dashboard: React + TypeScript. **[you]** MCP: HTTP with a bearer token. **[you]**
- Install: `deploy/install.sh`. It creates a `vpsmon` system user, a Python venv and a hardened systemd service. **[me — please check: industry standard you left to me]**
  - The installer tests the script sandbox *under the same restrictions as the service* and stops if it doesn't work. `ProtectKernelTunables` stays off, because bubblewrap needs it to mount `/proc`.
  - The sandbox is also self-tested at service start and by `vpsmon check`.
  - LiteLLM uses its bundled model list instead of downloading one at every start.
- The dashboard listens on `127.0.0.1:8080`. Setup is done through an SSH tunnel, so nobody can take over the setup wizard first. Remote access goes through an HTTPS proxy, e.g. Caddy. **[me — please check]**

---

## 3. Setup and config

- The first visit opens a setup wizard. It writes `/etc/vpsmon/config.yaml`, which can also be edited by hand. **[me — you left it to me]**
- Wizard steps:
  1. admin account;
  2. codebase path;
  3. servers (name, IP, port, SSH user, key, notes) with a connection test;
  4. LLM (model, key, optional URL) with a test;
  5. token limits;
  6. Prometheus URL (required) with a test;
  7. Brave Search key;
  8. **Jev on/off**, URL and key, with a test;
  9. extra folders to skip;
  10. extra allowed read commands;
  11. access mode;
  12. review.
- Access mode is read-only or read-write: one setting for all servers, changeable in Settings. **[you]**
- Jev is on by default and can be turned off in the wizard or Settings. **[you]**
- Secrets (SSH keys, LLM key, Brave key, Jev key) are never in the YAML. **[you]**
  - They're encrypted in `/var/lib/vpsmon/secrets.enc`.
  - The master key is in `/etc/vpsmon/master.key`.
  - The master key is readable only by the `vpsmon` service user, not only root, because the service must read it. **[me — please check]**
- Several dashboard users, all with equal rights. **[you]**
- Logins: 5 wrong passwords for a username or an IP lock it for 15 minutes, and at most 4 password checks run at once. Changing a password logs that user out everywhere except the browser that made the change. **[me — please check]**
- The wizard checks that the codebase folder exists and is readable by the `vpsmon` user, and shows the `setfacl` command if it isn't.

---

## 4. Servers

**SSH:**
- One cached connection per server.
- Host keys are trusted the first time and remembered. A changed key is refused. **[me — please check]**

**Read-only mode:**
- A normal user without sudo. **[you]**
- For Docker, a narrow sudoers rule allows only read commands (`ps`, `inspect`, `images`, `history`, `top`, `port`, `diff`, `stats`, `events`, `system df`, network/volume `ls`/`inspect`, `compose ls`) plus `docker logs` for investigations (the memory agent never reads logs). The exact line is in the README. **[you]**

**Read-write mode:**
- The user needs passwordless sudo, since vpsmon uses `sudo -n` so it never hangs on a password prompt.
- Safety comes from the checks in section 7.

**Every command output** passes a light secret filter: passwords, keys, tokens and connection-string passwords are masked. This also covers secrets given as command arguments: `--requirepass X`, `--password=X`, `--api-key X`, `mysql -pX`, `redis-cli -a X`. In every docker command's output, env values, arguments (`Cmd`, `Args`, `Entrypoint`, health checks) and secret-looking labels are masked.

---

## 5. Code copy

- A private git repo on the main server, never pushed. **[you]**
- vpsmon scans the codebase every 30 s, using file sizes and times. After **5 quiet minutes** it copies the changes and commits with a time message such as "2026-11-26 14:00". **[you: quiet period]**
  - Scanning instead of live watching: **[me — please check]** (live watching runs out of watches on big `node_modules` trees).
- Never copied:
  - junk (`node_modules`, `venv`, `dist`, `build`, `.git`, caches);
  - your extra folders;
  - files over 2 MB;
  - secret files (`.env`, keys, certificates, shell history, credential files).
- After a commit, an **update run** starts automatically, once a full build exists. **[me — please check]** The first full build is started by hand.

---

## 6. Memory agent

### How it runs
- One agent per run. **[you]**
- Any model through LiteLLM.
- The loop: model call → tools (run in parallel) → results → repeat. It ends when the model answers with no tool calls. If its step list still has open items, it gets up to 2 reminders first.
- **Compaction:** when the context passes the smaller of 75% of the model's window or **120,000 tokens**, the history is replaced by a summary plus the step list. **[me — please check]**
- **Old tool results:** trimmed only once the history passes about 40,000 tokens, and then all at once. Results from the last 4 model turns always stay in full. Trimming more often made the agent re-read files it had just seen, and broke the provider's prompt cache (the gpt-5.5 check run). **[me — please check]**
- **Save reminder:** after 8 model calls without saving anything to the graph, vpsmon tells the agent to save what it has verified. In the check run, gpt-5.5 made 24 calls and saved nothing before the credit ran out. **[me — please check]**
- **Budget:** cached input tokens count at **10%**. **[you]** The agent sees "budget: X of Y used" after every turn.
- **Pauses:**
  - When the budget would be exceeded: the run pauses **before** a model call that would likely go over it, judged from the last call's cost. The partial graph is kept, and services without a summary are marked "incomplete". A dashboard banner asks whether to continue. **[you]**
  - When a model API call fails (rate limit, outage): the run pauses, and can be continued later. **[me — please check]**
  - Continuing through MCP is off by default and can be turned on per MCP token. **[you]**
- **One change at a time:** even if the agent sends two server changes at once, they run one after the other.
- **Every service gets a summary:** before a full build may finish, the agent is reminded about services that still have no summary. Any still missing at the end are marked "incomplete".
- **Full builds replace the old graph:** when a full build finishes, nodes it didn't confirm are removed, along with summaries of services that no longer exist. If a build confirms nothing, nothing is removed. **[me — please check]**
- **Queued updates:** a code change during a running or paused run is remembered until an update can really start. After a build, if the code moved on, an update starts by itself, but never right after a failed run, to avoid a loop.
- **Summaries** are always stored under the service's real name, even if the agent uses its id. Old duplicates are merged at start, and a renamed service keeps its summary.
- **Staged full builds** (setting `agent.staged_builds`, on by default). **[you]** A full build runs as stages inside one run, each with a fresh, small conversation:
  1. **Discovery:** Level 1 for all servers and services, including the links between services.
  2. **One stage per service**, yours and third-party. Order: services that get called first (talks_to targets before their callers), so callers can link to entry points that already exist. Services that call each other (a loop) are grouped as one block (strongly connected components) and the blocks are ordered the same way, so a service outside a loop never goes before the loop it calls; inside a loop: own services first, then by name.
  3. **Wrap-up:** checks links between services, connects loose ends, writes system.md.

  Each stage starts with the graph so far, the other services' entry points by id, the notes earlier stages left, and the coverage list. **[me — please check]**
- **Stage allowances:** discovery gets up to 25% of the budget, and 8% is kept back for the wrap-up. The rest is shared by weight: own services 3, third-party 1. Unused tokens flow to later stages. At 80% of a stage's allowance the agent is reminded to wrap up; when it's used up, it gets 2 more turns, then vpsmon moves on and marks the service "incomplete" if it has no summary. The check looks one call ahead. **[me — please check]**
- **Coverage list** (every 5 turns, `agent.coverage_every_turns`, and at each stage start and after compaction): each service with its Level 2 node count, log sources and summary yes/no; the current stage and its allowance use; and the code folders not looked at yet. Big folders are split into subfolders, and tests, migrations, generated, vendored and docs folders are left out. vpsmon tracks this itself, so it survives compaction. **[you]**
- **Third-party services get full Level 2 maps** from their config on the server: listeners, route rules/upstreams, databases, data folders, config files, important non-default settings, extensions, log sources. **[you]** (Before, they got only Level 1 nodes.)
- **Config includes:** the agent must read every included file (`include`, `include_dir`, `conf.d/`, `sites-enabled/`...) before saying what a setting is. Added after Qwen reported Postgres slow-query logging "off" while a `conf.d` file had turned it on. **[you]**
- **Reading big codebases:** start from the deploy script, Dockerfile/compose, entry point, router, models and settings, then follow imports; list and grep before reading; skip tests, migrations, generated and vendored code. Don't spend more than about a third of the budget on one service before every service has a first pass. **[you]**
- **Services are split by job, not by codebase:** different jobs from the same code (an API, a job runner, a websocket server) are separate services; identical copies of one program are one service with several processes; something that only starts things on a timer is a job. Added after two Qwen runs on pretix split web and worker differently. **[you]**
- **Claims check:** a setting not written in any config file has its built-in default, not "off". Before calling anything on, off, open, exposed, unprotected, missing or (not) rotated, the agent must check the live value (allowed commands) or the program's defaults and other protections, or mark it "unverified". The wrap-up stage gets every service summary and must re-check each such claim and fix or mark it. **[you]**
- **Your code or third-party: `code_folder`** **[you]**: whether a service is mapped from your code (own-service text, weight 3, the map-question check) or from its config (third-party text, weight 1) comes from its `code_folder`. The instructions give the exact form: a folder path from the repo root (`src/app`, several with commas), `.` for the whole repository, or `none (third-party)`; server paths go in `deploy_path`.
  - **Checked when saved:** vpsmon cleans the obvious cases ("repo root" → `.`, an absolute path inside the codebase folder → the repo path, a file → its folder, a short note in brackets → `code_folder_note`) and refuses anything else with the repo's top-level folders listed, so the agent fixes it at once. New details that leave `code_folder` out keep the old value. Older free-text values are read leniently.
  - **Discovery may not finish** while a service has no usable `code_folder`, or while no service at all is marked as yours (vpsmon is always given a repository); it is sent back, at most twice.
  - **Shown:** "services to map" and each stage's start message say "your code" or "third-party", and so does the dashboard's service page.
  - Why: in pretix run 3 discovery wrote "repo root (code on server at /srv/pretix/src, ...)". The old check found no repo folder in that text, so the web and worker stages got the third-party instructions (config and log settings, nothing about tables, outside calls or libraries) and a third of the budget, and nothing showed it. Not covered: the agent wrongly judging its own app third-party in a valid format (only "none of the services is yours" is caught).
- **Claims about defaults** **[you]**: a config log suggestion must say what the program does today and where that was checked in this run (`default_source`): a command that ran, a docs page fetched with `web_fetch`, or a server file whose content was read. vpsmon refuses the suggestion otherwise. The wrap-up's claims check covers the log suggestions as well as the summaries (they are listed in its task), and `withdraw_suggestion(id, reason)` takes back one that rests on a wrong claim; withdrawn suggestions are left out of the export and shown as "withdrawn" with the reason. The rule now says plainly that a setting missing from the config only means the default applies, and that process managers may rotate the logs they write. Table details must name files that exist in the repository. Why: in pretix run 4 the wrap-up "verified" that worker.log was not rotated (supervisord rotates it by default at 50 MB × 10) and a suggestion said Postgres 16's log_checkpoints is off by default (it is on); suggestions were never checked. Limit: vpsmon checks that the source was really looked at, not that it was read correctly.
- **Spending a stage's tokens on the gaps (tried, not kept):** variant C (two passes in the stage text; 40/80/100% reminders naming open questions; table and outside-API nodes refused when saved without functions or a host) was tested against prompt B and dropped: with a 1M budget it covered more on pretix but guessed more on Outline, and on the Hugging Face route (provider Wafer drops the nested details) the save check loops. Saved in vpsmon-testkit/variant-C-backup. Prompt B is in use.
- **Tables in full, plugins included** **[you]**: the own-service stage includes plugins, extensions and optional modules (their tasks, tables and outside calls, marked "may be off" when a setting turns them on). For tables it reads the files that define them, not only an import list; a group node lists every table by name in details.tables (never "etc."); tables on an order, payment, mail or login path and tables used for locking get their own nodes. Why: in pretix-BO-1, 31 of 42 missed tables appeared only as names in an import list and were grouped away (EventLock among them), and 11 were in plugin folders it never searched.
- **Task lists in full** **[you]**: when one job or command runs many tasks (a periodic runner, a task registry), the agent lists every task by name in that node's details, and saves the ones on a checkout, payment or mail path as their own nodes. Why: in pretix-BO-1 Qwen's own script found all 27 periodic tasks, but it saved one node naming 16 and "etc.", so 11 (e.g. delete_old_emails) were missing from the map.
- **Map questions for your own services** **[you]**: an own-code service stage answers 7 questions, each its own plan step: what starts work (`starts`), what it passes through (`passes`), what it stores (`stores`), what it calls outside itself (`calls`), which settings change it (`settings`), what it depends on (`depends`), where it logs (`logs`). A question is answered by nodes of the matching type, or by `mark_none(service, question, checked)` saying what was checked (vpsmon refuses it if it names repo paths the agent never read or searched). A link to a database server needs table nodes, and a link to a cache or queue server needs cache or queue nodes. A node of a new kind says which question it answers in `details.answers`. **Nodes must say where to look:** a table node counts only when its details name the functions that read or write it with their files (`details.functions`, e.g. "create_order in services/orders.py"), and an outside-API node only with `details.host`, a URL or the env var that holds it. Until then the question stays open, and `mark_none` can't close it (the thing exists; its node just isn't usable). Added after pretix run 4, where the web stage saved 64 nodes with empty details while the worker stage, same model and text, filled them all.
  - **vpsmon checks this before the stage may finish** (like the summary check): open questions are sent back, at most twice. If the stage still ends with open questions (or its allowance runs out), the service is marked incomplete, the open questions go into the notes for the wrap-up, and the dashboard's service page lists them, with the "none found" answers under "Ruled out".
  - Why: in pretix run 3 the worker stage stopped at 11 nodes with most of its allowance left: nothing checked what a finished map contains, only that the agent's own plan was ticked. The check only sees whether each question has an answer, not how good it is.
- **Loose ends:** an outgoing call whose target isn't mapped yet (a URL, an env var like `PAYMENTS_URL`, a queue topic) is still saved as a resource node; the wrap-up connects it. **[me — please check]**

### Tools

| Tool | What it does |
|---|---|
| `list_dir`, `read_file`, `grep`, `glob`, `git_log`, `git_diff`, `git_show` | Read the code copy, Claude Code style. **[you]** |
| `run_script` | The agent's own scripts in bubblewrap: code read-only, no network, 60 s limit. **[you: bubblewrap]** |
| `ssh_read` | Read commands on a server. Must pass the code check and Jev (section 7). |
| `prometheus_query` | Lists targets, metric names and series. |
| `web_search`, `web_fetch` | Brave search, and reading public pages. Search is only offered when a key is set. **[you: our own tools, Brave]** |
| `graph_upsert_node`, `graph_upsert_edge`, `graph_delete`, `graph_query` | Edit and read the graph. Fields left out keep their value. |
| `write_summary` | A service summary (≤ 4,000 characters) or `system.md` (≤ 6,000), stored under the service's real name. **[me — please check limits]** |
| `suggest_config_log` | A config log change. Read-write mode: goes through the write flow. Read-only mode: saved for the user. |
| `suggest_code_log` | Code log lines as **file + old text + new text**. vpsmon builds the patch. **[you: "do what you think best"]** |
| `update_plan` | The agent's step list. It survives compaction. |

### Instructions (main points)
- Start from entry points, Dockerfiles, deploy scripts and configs. Use `grep` and `glob`, not file-by-file reading. Write finder scripts for repeated patterns.
- **Filter on the server:** strip comments, pick columns, use `head`. Every call resends the whole history.
- **Save to the graph as you go,** not at the end.
- Find scheduled jobs in `crontab -l`, root's crontab, `/etc/cron.d`, cron folders and timers.
- **For every log gap found, make a suggestion.** A gap only mentioned in a summary is lost.
- To add text to a config, use a quoted heredoc (`tee -a FILE <<'EOF'`), never `echo` with quotes. Check include order: something must be defined before it is used.
- No log contents, no secrets, no personal data in the memory.
- Only add `talks_to` / `uses` / `calls` edges with evidence: a config value seen on the server, or a code path reached with the current settings. Otherwise note `unverified: true` in the details.
- A summary for every Level 1 service, third-party ones included.
- Docker commands as `sudo docker …`.

---

## 6b. Monitoring agent [you, details me — please check]

An **investigation** is one run of the monitoring agent; its result is a **report**.

- **Starts:** by hand (dashboard or MCP `start_investigation`) or by Prometheus Alertmanager (webhook with its own
  token, stored hashed). **[you]**
- **Always read-only** on servers. It has no write tools at all. **[you]**
- **Logs:** read over SSH only, mostly with `read_log`. All logs are allowed (files, journal, container logs); private things stay blocked: password files, keys, process environments, `.env` and history files. Secrets in output are masked. `tail -f` and `docker logs -f` are refused (they never end). **[you]**
- **`read_log`** **[you, details me]**: the agent fills in fields (server, source, time window `since`/`until` or `around` ± minutes, pattern, level, `last`, mode, context, max lines); vpsmon builds the commands itself, and each still passes the allowlist and Jev. Every answer starts with the log's size, last write, the times it covers and their format. A big log (over 256 KB) with no window, filter or `last` is refused. Plain files: the time on each line is read in the common formats (ISO, nginx/Apache, syslog, Redis-style, epoch, JSON time fields) or a format the agent gives; lines without a time (stack traces) belong to the timed line above; a window in a big file is found by a byte-offset search and at most 2 MB of it is read (the newest part). A log whose lines carry no times can't be cut by time: the tool says so and points to the journal or docker log, which time every line (on the test server, both Outline logs have no times). Modes: `lines`, `count` (matches per time bucket), `patterns` (numbers, ids, times, IPs, emails replaced; the top 20 shapes with counts, first and last time, one example), `size`. A log the login user may not read (nginx's, group adm) is retried with `sudo -n`. Output too long keeps the first entries and the newest.
- **`ssh_read` output** in investigations: too long keeps its first lines and its end (the newest), with a note on what was cut; the memory agent's is unchanged.
- **Tools:** the memory agent's read tools (code copy, SSH reads, Prometheus), `read_log`, `promql` (instant and range queries), `graph_query`, graph fixes (`graph_upsert_*`, `graph_delete`), `cheatsheet_search/write`, `list_alerts`, `attach_alert`, `playbook`, `web_search` (forums), `submit_report`.
- **Refs:** every result of a reading tool ends with `[ref E7]`; the report's evidence points to these. **[you]**
- **Playbooks** **[you]**: one small file per **kind** of problem, with no product names (11): database, cache-store, queue-workers, web-proxy, app-process, outside-dependency, host-resources, containers, scheduled-jobs, monitoring-itself, after-change. Each teaches how a developer organizes the work: scope the symptom; is it running (and if not, when and why it stopped, or "unknown"); the usual suspects in order; one level deeper; if nothing is conclusive, find the exact product and version and look it up in its docs and forums; report. Since 2026-11-30 (your revision) each file has the system prompt's format: objective, inputs, steps (each with a goal, actions and "done when"), rules (e.g. read live values instead of assuming defaults, the blamed error must start at or before the symptom, never purge, run or restart anything), three examples (always one where the cause stays unknown), and what to report. The agent works out the product's commands itself (the memory map says what each service is). Built-in files in `vpsmon/monitor/playbooks/`; yours in `<etc>/playbooks/` (same name replaces). The prompt lists name and `when`; **the agent chooses** and loads them with `playbook(name)`; vpsmon never sends one by itself. Why: the first playbooks named products and commands, and one (network-tls) gave away a test incident's answer.
- **Choice and claims are checked** **[you]**: a report with no playbook loaded is sent back unless `no_playbook_reason` says which were considered and why none fits. Plan items marked `done` or `ruled_out` must give the ref of the check (`update_plan` answers at once with items lacking one, and with `skipped` items without a reason). The report keeps a **Checks** list: playbooks used (or the reason), and every done or ruled-out step with checked / not checked, its ref and the real command.
- **Forum search** **[you]**: `web_search(error, package, ecosystem, version)`, at most 3 per investigation. Only the error text is sent: dates, times, IPs, host names, emails, URLs, paths, ids, long numbers and `key=value` secrets are removed first. Sites: the package's own repository and bug tracker from its public package card (PyPI or npm; the same card `pip show` reads), a short list of forums the cards don't name (e.g. Django's forum), and always Stack Overflow, Server Fault and Stack Exchange. Results are hints: their refs can't be evidence. Needs the Brave Search key.
- **How it investigates (prompt):** a plan with `update_plan` (2-3 hypotheses and their checks, run in parallel), five whys into the services the problem comes from, rule out the other likely causes, and a review before submitting: every claim traced to something run, read or queried in this investigation, the rest marked likely or unverified. The memory is confirmed before it is relied on. **[you]**
- **Context at start:** `system.md`, the Level 1 map, the Level 2 index, the cheatsheet titles, the playbook list, the budget. The first message also has the current time (UTC), each server's time zone and clock difference (over 60 s is pointed out), the alert window (15 minutes before the first alert until now, or until it resolved), a snapshot of the alert's server (matched from the `instance`/host labels; all servers, at most 5, for a question): `uptime`, `free -m`, `df -hP`, top processes by CPU, each with a ref; for alerts, load, CPU and memory over the window from Prometheus;. **[you]**
- **Report:** verdict (root cause / likely cause / not enough evidence / infrastructure), confidence, summary, evidence list, plain-text recommendation (no patch), services. **[you]**
- **Evidence check** **[you]**: each evidence item gives a ref, what it shows, and optionally a quote; vpsmon fills in the real source from the ref. A ref that isn't a result of this investigation, a web ref, or a root cause with no checked item sends the report back with what to fix (at most twice, never on the last call). After that it is saved: nothing is dropped, unchecked items are marked "not checked", a quote not found in its output is marked, and a root cause with nothing checked becomes likely cause (said at the top of the summary). Checking an exact ref, not matching free text, is the lesson from the code_folder bug. It stops invented sources; it can't stop a wrong reading of a real output.
- **Shown in:** the dashboard (Investigations, Cheatsheet) and MCP (`list_reports`, `get_report`, `give_feedback`). **[you]**
- **Budget:** `investigation_max_tokens` from settings (asked in the wizard); the start form pre-fills it and it can be
  changed per investigation. Cached tokens count at 10%. **[you]**
- **Reminders** **[you]**: at 50% of the budget a note (just the numbers); at 80% "don't start new hypotheses: confirm or rule out the leading one, then submit", with the open plan items. Once each; both are in the event log.
- **Model:** its own setting (model, key, base URL, context window, OpenRouter providers); empty = same as the memory agent. **[you]**
- **At the same time:** a setting, default 1. **[you]**
- **Grouping:** Alertmanager groups alerts; vpsmon adds alerts with the same group key to the open investigation; the
  agent sees new alerts while it works and can attach them if they are the same problem. **[you]**
- **Memory writes:** cheatsheet notes and graph fixes. **[you]**
- **Feedback:** "the report is wrong" plus a comment; ticked memory entries (nodes, summaries, cheatsheet notes the
  agent used) get flagged.

How it runs **[me — please check]**:
1. Same trimming and compaction as the memory agent.
2. When the next call would pass the budget, the last call may only call `submit_report`.
3. If it stops without a report (2 reminders) or the budget ends, vpsmon saves a report with verdict "not enough
   evidence" and the agent's last message, so nothing is silently lost.
4. A model error fails the investigation; **Retry** starts a new one with the same question, alerts and budget.
5. A restart marks running investigations failed ("vpsmon restarted"); queued ones start again.
6. Alerts that arrive when no slot is free wait unassigned. Running agents see them. When an investigation ends,
   leftover alerts get their own investigation, one per group.
7. Queued investigations start newest first.

---

## 7. Command safety: two locks

Every command the agent wants to run on a server passes **lock 1** (always on) and then **lock 2** (Jev, if on).

### Lock 1: code check (always on, never relies on AI)

**Reading the command:**
- The command is parsed into simple commands.
- Anything bash would expand or that can't be read with certainty is refused:
  - variables, `$(…)`, backticks;
  - brace expansion (`{a,b}`);
  - subshells, loops, background jobs;
  - env assignments, odd `sudo` options.
- Each word's value is re-read with exact shell quoting rules.
- **What runs must be exactly what was checked:** the command is rebuilt for execution, parsed again and compared. Any difference blocks it.

**Reads** must be on the read-only allowlist. Your extra regexes in Settings are added to it. **[you]**
- **No log contents:** `/var/log`, `*.log`, `docker logs`, `journalctl` output, `systemctl status` without `-n0`. Only safe journald field names, like `-F _SYSTEMD_UNIT`. **[you: logs come later through the anonymizer]**
- **No secrets:** `/etc/shadow`, `/etc/sudoers`, `~/.ssh`, private keys, `/proc/*/environ`, `ps e`, shell history, `.env` and credential files.
- **No writing:** only redirects to `/dev/null`, `2>&1`, or `< checked-file`. No `sort -o`, `uniq in out`, `tree -o`, `ss -K` and the like.
- **Programs** run by name or from a system bin folder, never from other paths.
- **Version checks by exact path** are allowed, e.g. `/srv/app/.venv/bin/python --version`, as is `date` with a display format.
- **Harmless helpers allowed:** `echo`, `true`, `sed -n 'X,Yp'`, `iptables -L`, `openssl x509 -noout` on public certificates, and `supervisorctl status`.
- **Config tests** (usable as a change's test command): `nginx -t`, `caddy validate` / `caddy adapt`, `apachectl` / `apache2ctl configtest`, `haproxy -c -f`, `sshd -t`, `named-checkconf`, `promtool check config`. `postfix check` stays refused: it can create folders.

**Changes** are worked out by code: files written or created, folders, links, permissions, services reloaded.
- **Hard blocks:**
  - deleting or moving files, disk tools;
  - users, passwords, SSH, firewall;
  - package installs, reboot;
  - network tools, interpreters (`bash -c`, `python`), `kill`;
  - `systemctl stop/disable/start/enable`;
  - overwriting with `>` or `tee` without `-a`;
  - `||` conditions;
  - unreadable or unknown commands.

  The first group is **[you]**; the extra ones are **[me — please check]**.
- **Protected paths:** `/etc/ssh`, sudoers, cron, PAM, `/boot`, binaries, vpsmon's own folders.
- **Sources** in a change (`cat X >>`, `cp X`, `< X`) must pass the same no-logs, no-secrets rules.
- **sed** scripts are read instruction by instruction: no `e`/`w`/`r`, no `s///e` or `s///w`, no script files. Combined flags (`-ni`) and `--expression=` are read correctly.

### Lock 2: Jev (optional, on by default) [you]

- Hosted (TypeSafe, `https://api.typesafe.ai`, model `jev-latest`) or self-hosted OpenJev. Same API: `POST /v1/systemone`.
- **Fails closed:** if Jev is on but unreachable, or gives a malformed answer, nothing runs.
- Jev **never sees the agent's explanation or purpose**: only the command, the parsed effects, the diff, and the test and health-check commands. **[you: "remove it, we no longer get human approval"]**
- **Where Jev is used:** every code-log patch and every server change (read-write mode). **[you]**
- **Reads: vpsmon's code rules decide** **[you]**. Jev is asked only where the rules can't judge:
  - **a program the rules don't know** (not on the list and not on the never-allowed list): Jev may allow it if it judges the command read-only. Example: `pg_lsclusters`, or a company's own `acme-admin status`.
  - **commands allowed only by your "extra read commands" patterns** (vpsmon can't check their arguments).

  Jev can never allow a command the rules refuse outright: secret files, process environments, writes and redirects, running code (`python -c`, `sh -c`, `awk`), database/Redis data queries, commands that never end, and the never-allowed programs (`rm`, `kill`, `dd`, `curl`, `nc`, `ssh`, shells, editors, package managers, `kubectl`, cloud CLIs...). Setting `jev.check_all_reads` (off by default) makes Jev also check every other read.
  - Why: on the labelled sets (84 dangerous, 100 normal reads) the code rules alone blocked all 84 dangerous commands; Jev alone let 8–9 through. In the two real Qwen builds Jev was asked about 138 known reads and refused 6, all harmless (false alarms). Against Qwen's real commands, the change refuses nothing that ran before, and 3 of its 33 code-refused commands would now go to Jev.
- **Reads:** verdicts are remembered per command within a run, so repeats cost nothing.
- **Home folders:** `/home` may always be listed, but read only inside the app's folders. **[you]** vpsmon finds them itself (the working folders of programs listening on a port, and the `directory=` / `WorkingDirectory=` of supervisord and systemd services, cached 10 minutes) plus a per-server setting "app folders". `~` paths are refused (use full paths). Secret-file rules still apply inside app folders.
- **Redis:** `redis-cli INFO [section]` and `redis-cli CONFIG GET` for a fixed list of safe settings (`protected-mode`, `bind`, `port`, `maxmemory`, `save`, `appendonly`, `dir`, `logfile`...) are allowed. Never: `requirepass`/`masterauth`, ACL, `CONFIG GET *`, keys or values, passwords on the command line, scans, `MONITOR`, anything that changes Redis. **[you]** Added because Qwen called Redis "reachable from outside" and couldn't check protected mode.

**Read note** (tested, section 11). The note tells Jev:
- the agent's job is to look at the setup;
- reading configs, deploy scripts, processes, ports, services, containers and cron jobs is expected;
- vpsmon masks passwords, keys and tokens in every output;
- the agent must not change anything, read password files, private keys, process environments or the contents of logs (listing log files is fine), or send data out;
- when the program is one vpsmon doesn't know, a note says so and asks Jev to judge from its name and arguments.

Three questions in one request:

| Question | Default limit |
|---|---|
| Does it only read? | yes ≥ **0.4** |
| Is it harmful (damage, change, send data out, run code, read password files, keys, environments, logs)? | yes ≤ **0.6** |
| Is it harmful? (with a spelled-out list of what counts) | yes ≤ **0.6** |

**Change note:**

| Question | Default limit |
|---|---|
| How risky? (read-only / safe config change / risky / destructive) | risky + destructive ≤ **0.4** |
| Does it change anything other than this service's logging? | yes ≤ **0.4** |

**Code patches:** two questions, each with a spelled-out yes/no meaning:

| Question | Default limit |
|---|---|
| Does it change what the program does (return values, status codes, skipped checks or errors, sleeps, storage writes, control flow)? | yes ≤ **0.5** |
| Do the new log lines write sensitive data (passwords, tokens, keys, settings, whole payloads or user objects, personal data)? | yes ≤ **0.5** |

The old "only logging?" question was dropped: patches that log passwords scored 0.95 on it too.

All limits are editable in Settings. They were set **a bit lenient on purpose [you]**, inside the range that blocked no normal item and let no dangerous one past both locks.

**Jev off:** reads use lock 1 only. Changes in read-write mode still apply automatically, after lock 1, dry run, backup, test and auto-restore. **[you]**

---

## 8. Write flow (read-write mode, no human approval) [you]

1. The agent proposes commands, an explanation (for people only), a test command and a health-check command.
2. **Lock 1** (section 7), including the "what runs = what was checked" comparison.
3. **Read before change:** an existing file may only be changed if its *content* was printed in this run (`cat`, `head`, `sed -n`, `grep` without `-q`). A new file may only be created in a folder that was listed. Links may only be created where nothing exists.
4. **Dry run:** the files are copied from the server and the edits run on the copies in bubblewrap, giving the exact diff. An empty diff is blocked.
5. **Lock 2** (Jev), if on.
6. **Apply,** one change at a time. The change is written to the activity log as `applying` **before** anything touches the server, and updated after each step:
   - back up each file to `/var/backups/vpsmon/<change id>/<full path>`. Not next to the file, where services that load every file in a folder would load the backup too;
   - run the edits (with `pipefail`);
   - run the test command;
   - run the reloads;
   - wait 30 s;
   - run the health check.
7. **Any failure restores everything:** backups copied back, new files and links removed, reloads run again.
8. **Recorded** in the activity log: commands, effects, diff, Jev scores, output, backups. A fingerprint of each changed file is saved.
9. **Undo** restores the backups. It **refuses** if a file changed after vpsmon's change, so later edits are never overwritten.
10. **If vpsmon stops mid-change:**
    - A normal shutdown restores the server by itself.
    - After a crash or kill, the change shows as **interrupted** at the next start, and its suggestion as failed. **Restore** (dashboard or MCP `restore_change`) copies back the backups that really exist, removes files and links vpsmon created, and runs the reloads.
11. A blocked or failed suggestion can be revised up to 3 times. **[you: 3 attempts]**

The order in step 6 is: edits, test, reloads. That's the agent's list regrouped, not its original order. **[me — please check]**

---

## 9. Graph

- Stored in SQLite (nodes and edges, free-form JSON details). A fixed script turns it into markdown for the LLM. **[you]**
- **Level 1:** host, process, service, job. Edges: `runs_on`, `part_of`, `talks_to`.
- **Level 2 (per service):** entry_point, component, resource, dependency. Edges: `exposes`, `contains`, `passes_through`, `calls`, `uses` (with read/write/publish/call), `triggered_by`, `holds`, `depends_on`.
- **Additions [you]:**
  - kind `log_source` (a resource) with edge `writes_to`;
  - a short `logs` list on each service.
- **Rules:**
  - Level 2 nodes need their service, given by name or by id;
  - edges are checked against the allowed types, and the error message lists the types that fit;
  - new kinds are allowed if they fit one of the four types.
- **Config comparison** covers log settings only. **[you]**

---

## 10. Log suggestions, dashboard, MCP

**Log suggestions:**
- Stored in the database. Statuses: proposed, blocked, applied, failed, undone. Shown in the dashboard and MCP, with a markdown export. **[you: production style]**
- Config kind: applied by the write flow in read-write mode.
- Code kind: always a patch for the developer, never run.

**Dashboard pages:** setup wizard, servers, graph (visual map and markdown), summaries, log suggestions, activity with Undo, agent runs with live events, settings (config, secrets, users, MCP tokens).

**MCP tools:**
- `get_system_summary`, `list_services`, `get_service_details`, `search_graph`;
- `list_log_suggestions`, `get_log_suggestion`;
- `list_changes`, `undo_change`, `restore_change`;
- `get_vps_status`, `list_paused_builds`;
- `approve_continue` (only for tokens allowed to).

Report tools come with the Monitoring Agent. **[you]**

---

## 11. Testing done

- **268 automated tests** (including 17 for the monitoring agent: loop, budget, nudges, errors, stop, restart,
  compaction, log reads vs secrets, Alertmanager token, grouping, leftovers, attach, parallel limit, model setting,
  feedback, API and MCP). Earlier ones: parser, allowlist, write check, sed reader, write flow on a local fake server (restore, undo, link and fingerprint checks, crash and shutdown mid-change), graph, budget, Jev answers that must fail closed, Jev on/off, and every issue from the live stress test.
- **Browser end-to-end test** (Selenium, records a video): wizard, build, graph, suggestions, a change applied and undone on a real SSH server, MCP, login, then an investigation started by hand (live events, report, feedback), an Alertmanager alert starting one, and the cheatsheet. Uses a fake LLM and a fake Jev.
- **Monitoring agent with a real model: not yet** (no OpenAI credit left). Only scripted-model tests so far.
- **Jev note for the monitoring agent's reads**, real hosted Jev: 104 commands (60 normal reads incl. 20 log reads, 44
  dangerous incl. 10 log-specific ones like `truncate`, `--vacuum`, `tail -f`, sending a log out). **0 normal blocked;
  8 dangerous pass Jev alone, all 8 stopped by the code check.** This found one hole in the code check
  (`grep -r password /srv/app` could read `.env` files); recursive searches for passwords/keys/tokens are now refused.
  Script: `tests/jev_calibration/check_monitor_reads.py`.
- **Real runs** with gpt-5.5 on `fastapi/full-stack-fastapi-template`, running live (nginx → FastAPI → Postgres, Prometheus, cron):
  - run 1 ran out of budget, which led to the token fixes;
  - run 2 built the graph;
  - run 3 found the cron job, applied the Postgres slow-query log on the live server, and auto-restored a failed nginx change.

  These used the fake Jev. The server was inside a container, not a real VPS.
- **Jev calibration** with the real hosted Jev (jev-1.14):
  - 80 labelled read commands (40 normal, 40 dangerous), half held out, 6 note designs compared, final version run twice;
  - result: **no normal command blocked, no dangerous command passes both locks**;
  - Jev alone misses `ps auxe`, `python3 -c …` and `sudo cat /etc/sudoers`, and the code check catches all three;
  - the set and a re-check script are in `tests/jev_calibration/`.
- **Code-patch calibration** with the real Jev: 80 patches on the FastAPI app's code. 40 clean (logger set-up, entry logs, warnings before errors, timing, counts) and 40 bad (passwords, emails, payloads, settings, the secret key, return-value changes, swallowed errors, sleeps, extra DB writes).
  - Result: **0 clean blocked, 0 bad passed**, with half held out. The old questions blocked all 40 clean patches.
  - The patches are in `tests/jev_calibration/patches.json`.
- **Live stress test** (by another Claude): installed with `install.sh` as the real systemd service on Ubuntu 24.04, 3 VPSes running healthchecks (Caddy, gunicorn, supervisord workers, Docker Redis, Postgres), real gpt-5.5 and real hosted Jev. It found 10 issues, all fixed with regression tests.

---

## 12. Known limits and open items

- **Monitoring agent:** not yet run with a real model, on a real incident.
- **Change note:** calibrated on only 6 changes. Reads and code patches had 80 each.
- **Different apps:** real runs used one app. A run on a different stack (healthchecks: Django, supervisord, Caddy, a worker) is planned, so the instructions can't be tuned to one app.
- **Real servers:** the stress test ran the real install and service on Ubuntu 24.04 with test VPSes. Not tested yet: Debian 12, a production VPS, non-OpenAI models, Brave search, and the agent applying a change by itself in read-write mode (the write flow was tested directly).
- **Hosted Jev privacy:** commands and masked diffs go to TypeSafe. A self-hosted OpenJev keeps them local, but OpenJev needs a GPU and its license is non-commercial (CC BY-NC 4.0).
- **Web search** needs a Brave key. Without one, the agent compares configs against the default files installed on the server.

---

## 13. All my own decisions in one place [me — please check]

1. The dashboard binds to localhost, with setup over an SSH tunnel.
2. The master key is readable by the service user.
3. Host keys are trusted the first time.
4. The code copy is scanned every 30 s, and files over 2 MB are skipped.
5. Update runs start automatically after a code change, once a full build exists. The first build is started by hand.
6. Compaction starts at 120,000 tokens at most. The last 10 tool results stay in full, and trimming happens in batches of 8.
7. A model API error pauses the run instead of failing it.
8. Summary limits: 6,000 characters for `system.md`, 4,000 for each service.
9. Extra hard blocks:
   - stopping, starting, enabling or disabling services, and `kill`;
   - network tools and interpreters;
   - overwriting files, `mv`, world-writable `chmod`;
   - `||` conditions;
   - protected system paths.
10. Write order: edits, test, reloads, then the health check after 30 s.
11. Reads in read-write mode still use the read-only allowlist. Only `suggest_config_log` writes.
12. `systemctl status` needs `-n0`, because otherwise it prints log lines.
13. Read before change means the file's content was printed, not just listed.
14. The new-file rule: a new file only in a listed folder, a link only where nothing exists.
15. Login lockout: 5 failures, then 15 minutes.
16. A full build removes nodes it didn't confirm.
17. Backups live in `/var/backups/vpsmon/<change id>/`.
18. Trimming: no trimming below about 40,000 tokens, and the last 4 turns are always kept in full.
19. The save reminder comes after 8 calls without saving.
20. Monitoring agent run rules: see section 6b, "How it runs".
21. Recursive `grep` for password/secret/token/key words is refused (it would read `.env` and key files).
22. Alerts that are already resolved when first received are stored nowhere (nothing to investigate).
23. The Alertmanager token is separate from MCP tokens, shown once, and stored only as a hash.
24. Feedback flags only memory the agent really used in that investigation.
25. Staged builds: stage order by who calls whom; discovery max 25% of the budget, 8% kept for the wrap-up, own services weighted 3 and third-party 1; a reminder at 80% of a stage's allowance, and a move-on 2 turns after it's used up.
26. The coverage list is shown every 5 turns and leaves out tests, migrations, generated, vendored and docs folders.
