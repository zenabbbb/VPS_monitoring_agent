# VPS Monitor

Self-hosted system that builds and maintains the **memory** of an application running on one or more VPSes:
a knowledge graph, short summaries and log suggestions. A Monitoring Agent uses this memory to investigate
production problems and write reports.

- **Code copy**: a private git copy of the codebase, committed after each change (5 quiet minutes).
- **Memory Agent**: builds and updates the graph, summaries and log suggestions. Default model: Qwen3.8 27B through
  OpenRouter (an OpenRouter API key is all you need); any LLM that LiteLLM supports works.
- **Write flow** (read-write mode): applies config log changes on servers after a code check, a dry run and a
  Jev check, with backups, tests, auto-restore and undo. Code logging changes are offered as patches only.
- **Monitoring Agent**: investigations started by hand or by Prometheus Alertmanager. Read-only on servers; reads
  logs over SSH (secrets stay blocked); writes a report (verdict, confidence, evidence, recommendation) and notes in a
  cheatsheet.
- **Dashboard** (React) and **MCP server** for the developer's own agent.

See `DESIGN.md` for the decisions and `docs/API.md` for the dashboard API.

## Testing it (start here)

To test VPS Monitor, read [TESTING.md](TESTING.md) and watch the demo video [docs/vpsmon-demo.mp4](docs/vpsmon-demo.mp4)
(2 min 42 s). TESTING.md has 1-click AWS launch links for two test apps (Social Network and Hotel Reservation),
step-by-step instructions, how we graded vpsmon against plain Qwen Code, and our results.

## Install (Debian 12+, main server)

```bash
git clone <this repo> vpsmon && cd vpsmon
```

```bash
(cd frontend && npm ci && npm run build)   # needs Node.js 20+; can be done on another machine
```

```bash
sudo ./deploy/install.sh
```

The service listens on `127.0.0.1:8080`. Do the setup wizard through an SSH tunnel, so nobody else can reach it first:

```bash
ssh -L 8080:127.0.0.1:8080 root@<main server>
```

Then open http://localhost:8080.

The `vpsmon` user must be able to read the codebase folder:

```bash
sudo setfacl -R -m u:vpsmon:rX /srv/app && sudo setfacl -R -d -m u:vpsmon:rX /srv/app
```

### HTTPS for remote access

Passwords and MCP tokens must not travel over plain HTTP. Example with Caddy (`/etc/caddy/Caddyfile`):

```
monitor.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

## Preparing each VPS

Create an SSH user for VPS Monitor and add the main server's key to it. What else it needs depends on the
access mode you pick in the wizard (one mode for all servers, changeable in Settings).

**Read-only mode.** A normal user without sudo. To see Docker containers without joining the `docker` group (which
is equal to root), allow only these commands in sudoers (`visudo -f /etc/sudoers.d/vpsmon`):

```
vpsmon-ro ALL=(root) NOPASSWD: /usr/bin/docker ps, /usr/bin/docker ps *, /usr/bin/docker inspect *, /usr/bin/docker images, /usr/bin/docker images *, /usr/bin/docker image ls *, /usr/bin/docker image inspect *, /usr/bin/docker image history *, /usr/bin/docker history *, /usr/bin/docker container ls *, /usr/bin/docker container inspect *, /usr/bin/docker top *, /usr/bin/docker port *, /usr/bin/docker diff *, /usr/bin/docker stats *, /usr/bin/docker events *, /usr/bin/docker system df, /usr/bin/docker system df *, /usr/bin/docker network ls, /usr/bin/docker network ls *, /usr/bin/docker network inspect *, /usr/bin/docker volume ls, /usr/bin/docker volume ls *, /usr/bin/docker volume inspect *, /usr/bin/docker info, /usr/bin/docker version, /usr/bin/docker compose ls, /usr/bin/docker compose ls *, /usr/bin/docker logs *
```

- `docker logs *` is for investigations: `read_log source=docker:<container>` reads a container's own log. The
  memory agent never reads log contents (vpsmon refuses `docker logs` for it). Leave it out if investigations
  should not read container logs.
- vpsmon's own rules decide what runs (no `exec`, `-f` follow, `stats` without `--no-stream`, `events` without
  `--until`, `rm`, `restart`...). The sudoers line is the second lock.
- No `docker compose -p NAME ...` forms: sudo's `*` also matches spaces, so a rule like `docker compose -p * ps`
  would match other compose commands too. The agent uses `docker ps --filter label=com.docker.compose.project=NAME`
  instead.
- Check the docker path with `command -v docker` (for example `/usr/bin/docker`, `/usr/local/bin/docker` or
  `/snap/bin/docker`) and use it in the line.
- If the user is already in the `docker` group, no sudoers line is needed.
- Rootless Docker or Podman: each user sees only their own containers, so the SSH user must be the one that runs
  them.

To read root-owned config files (e.g. `/etc/postgresql/*/main/postgresql.conf`), add read access for that user
with `setfacl`, or the agent records them as unreadable.

**Read-write mode.** The user needs passwordless sudo (the agent runs `sudo -n`). The targets of log changes vary
(nginx, postgres, app configs), so a narrow sudoers rule is not practical. Safety comes from the write flow instead:
hard blocks, dry run, Jev, backups, config test, health check, auto-restore, and the activity log with Undo.

## Using it

1. Finish the wizard. It asks for the servers, LLM, Prometheus, Brave key, Jev URL and access mode.
2. **Agent runs → Start full build.** The first build maps everything. Later code changes trigger update runs automatically.
3. If a build reaches its token limit it pauses. A banner asks whether to continue; the partial graph is kept.
4. Read the results under **Graph**, **Summaries**, **Log suggestions** and **Activity**.
5. **Investigations → New investigation**: ask about a problem. The report shows the verdict, evidence and what to
   change. Mark it wrong if it is, and tick memory entries that misled it.

### Alertmanager

**Settings → Alertmanager → Create new token**, then add the receiver shown there to your Alertmanager config
(URL `https://<host>/api/alertmanager`, the token as `authorization.credentials`, `send_resolved: true`). Each alert
group starts an investigation; alerts of the same group join it.

### MCP

Make a token in **Settings → MCP tokens**, then point your agent at `https://<host>/mcp` with
`Authorization: Bearer <token>`. For Claude Code:

```bash
claude mcp add --transport http vpsmon https://monitor.example.com/mcp --header "Authorization: Bearer vpsm_..."
```

Tools: `get_system_summary`, `list_services`, `get_service_details`, `search_graph`, `list_log_suggestions`,
`get_log_suggestion`, `list_changes`, `undo_change`, `restore_change`, `get_vps_status`, `list_paused_builds`,
`approve_continue`, `start_investigation`, `list_reports`, `get_report`, `give_feedback`.
`approve_continue` works only for tokens where it was turned on.

### Jev

The write flow and code patches need an OpenJev helper (or the hosted Jev API) reachable at the URL in settings.
OpenJev needs a GPU (24 GB for the GGUF Q4 build, 80 GB for the FP8 recipe), so run it on a GPU machine and give
VPS Monitor its URL and token. If Jev is not reachable, nothing is applied (the gate fails closed).
Note the OpenJev weights are licensed CC BY-NC 4.0 (non-commercial).

## Files on the main server

| Path | What |
|---|---|
| `/etc/vpsmon/config.yaml` | config (written by the wizard and Settings, hand edits fine) |
| `/etc/vpsmon/master.key` | key that encrypts the secrets; readable only by the `vpsmon` user |
| `/var/lib/vpsmon/secrets.enc` | SSH keys and API keys, encrypted |
| `/var/lib/vpsmon/vpsmon.db` | graph, summaries, suggestions, changes, runs, users (SQLite) |
| `/var/lib/vpsmon/repo/` | the private code copy (git) |
| `/var/lib/vpsmon/memory/system.md` | system summary for the Monitoring Agent |
| `/var/lib/vpsmon/patches/` | code logging patches |
| `/var/backups/vpsmon/<change id>/` | backups of config files changed on servers (on each server) |

Back up `/etc/vpsmon` and `/var/lib/vpsmon` separately: the encrypted secrets are useless without the key.

CLI: `vpsmon check`, `vpsmon create-user NAME`, `vpsmon reset-password NAME`.

## Development

```bash
uv venv && . .venv/bin/activate && uv pip install -e '.[dev]'
```

```bash
pytest
```

End-to-end test with mock LLM, Jev and Prometheus (needs a local SSH server, see `tests/e2e/`):

```bash
python tests/e2e/mocks.py &
```

```bash
VPSMON_ETC=/tmp/vm/etc VPSMON_DATA=/tmp/vm/data vpsmon serve
```

```bash
python tests/e2e/drive.py <ssh key file> <codebase path>
```

Browser end-to-end test (Selenium, records a video). Run as root in a throwaway container: it creates a local SSH
server on :2222 as the "VPS", a sample codebase, the mocks and a fresh vpsmon, then drives the dashboard in Chrome:

```bash
pip install selenium && sudo PYTHON=$(which python) tests/e2e/run_ui_e2e.sh vpsmon-e2e.mp4
```

Set `CHROMEDRIVER` / `CHROME_BIN` if they are not on the PATH, and `E2E_SLOW=0` for a fast run.

## Layout

```
vpsmon/
  config.py, secrets_store.py, db.py, auth.py   config, encrypted secrets, SQLite, users and tokens
  repocopy.py          code copy: scan, copy, commit
  ssh.py               SSH (one connection per VPS, trust-on-first-use host keys, output masking)
  readallow.py         read-only command allowlist
  shellparse.py        shell command parser (bashlex + heredocs)
  secretfilter.py      light secret masking
  sandbox.py           bubblewrap sandbox for agent scripts and dry runs
  graph/               graph store and markdown rendering
  agent/               memory agent: prompts, tools, run loop (budget, pause, compaction)
  monitor/             monitoring agent: prompts, tools, investigation loop and queue, Alertmanager intake
  writeflow/           effects check, Jev client, apply / restore / undo
  suggestions.py       log suggestions (config and code)
  web.py, prom.py      Brave search, web fetch, Prometheus
  api/routes.py, api/monitor_routes.py, mcpserver.py, main.py, cli.py
frontend/              React dashboard (builds into vpsmon/static)
deploy/                install script, systemd unit, hash-locked requirements
```
