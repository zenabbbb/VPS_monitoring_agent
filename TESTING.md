# VPS Monitor: how to test it (Social Network and Hotel)

## Overview

VPS Monitor (vpsmon) is an AI agent that watches servers read-only and finds the cause of problems. You can test it on two apps, each set up on AWS with one click.

- **Memory agent:** maps the system first. It builds a knowledge graph of hosts, services, routes and code locations, plus short summaries.
- **Monitoring agent:** investigates alerts and plain-language questions ("booking fails for some users"). It writes a report with the root cause, evidence and the fix.

| Test bed | App | How it runs | Launch link | Our test results |
| --- | --- | --- | --- | --- |
| A. Social Network | DeathStarBench socialNetwork: a small Twitter-like site, 11 C++ services | Docker Compose on 3 servers | [Launch Social Network](https://us-east-1.console.aws.amazon.com/cloudformation/home?region=us-east-1#/stacks/quickcreate?templateURL=https%3A%2F%2Fsocialnet-launch-6f76f967.s3.amazonaws.com%2Fsocialnet-stack.yaml&stackName=socialnet) | None yet: this test bed is new and we have not run our bug tests on it |
| B. Hotel Reservation | DeathStarBench hotelReservation: hotel search and booking, 10 Go services | systemd services on 3 servers | [Launch Hotel](https://us-east-1.console.aws.amazon.com/cloudformation/home?region=us-east-1#/stacks/quickcreate?templateURL=https%3A%2F%2Fhotel-launch-7cb525c6.s3.amazonaws.com%2Fhotel-stack.yaml&stackName=hotel) | All our results (section "Our results on the Hotel app") |

We suggest starting with the Social Network: it is new, so your tests there are fresh results. All our grading so far was done on the Hotel app, on a 4-server copy of the same setup.

Each stack has 3 app servers plus a 4th server, **mon**, that runs vpsmon, Prometheus, Alertmanager and background traffic. Both stacks start with clean code, without bugs, so you can add your own.

The video [docs/vpsmon-demo.mp4](docs/vpsmon-demo.mp4) (2 min 42 s) walks through the dashboard, the graph, the service maps and an investigation.

## Before you start

You need an AWS account and an OpenRouter API key. Nothing has to be installed on your computer.

| Item | What to do | Cost |
| --- | --- | --- |
| AWS account | Sign in to the AWS console. Both stacks run in **us-east-1 (N. Virginia)**. | Social Network about $0.15/hour, Hotel about $0.14/hour, while running |
| OpenRouter key | Create one at openrouter.ai and add a few dollars of credit. You paste it into vpsmon's own Settings page, never anywhere else. | Model Qwen3.8 27B: $0.06 per million input tokens, $1.96 per million output |
| A dashboard password | Pick one you don't use elsewhere (at least 10 characters). The dashboard is plain HTTP. | — |

Typical token use per stack: a full graph build is 3–4 million tokens, and one investigation is 0.1–0.7 million. Delete each stack when you finish (last section), so it stops costing money.

You can run both stacks at the same time; they use separate networks.

## Part A: Social Network, A to Z

This is a fresh test bed: we built it and checked that it starts, but we have not graded vpsmon on it.

| Server | Private IP | Runs |
| --- | --- | --- |
| vps1 (front) | 10.97.0.126 | nginx web server (site, port 8080), media frontend (8081), Jaeger traces UI (16686) |
| vps2 (app) | 10.97.0.232 | the 11 app services (C++, Thrift) |
| vps3 (data) | 10.97.0.164 | 6 MongoDB, 3 Redis, 4 Memcached |
| mon | 10.97.0.215 | vpsmon dashboard (port 8080), Prometheus, Alertmanager, background traffic (about 3 requests/second) |

### A1. Launch (10–15 minutes)

1. Sign in to AWS and open the [Social Network launch link](https://us-east-1.console.aws.amazon.com/cloudformation/home?region=us-east-1#/stacks/quickcreate?templateURL=https%3A%2F%2Fsocialnet-launch-6f76f967.s3.amazonaws.com%2Fsocialnet-stack.yaml&stackName=socialnet).
2. Fill in **AdminPassword**. Optionally set **AllowedCidr** to `your-ip/32` so only you can reach the servers.
3. Click **Create stack** and wait for **CREATE\_COMPLETE**. The stack only finishes once the site is up, the test data is loaded and vpsmon is set up.
4. Open the **Outputs** tab: it lists the vpsmon dashboard, the site, Jaeger and the 4 server IPs.

### A2. Try the site

1. Open **WebSite** and log in as `username_1` / `password_1` (any number from 0 to 961 works).
2. Read the home timeline, write a post, follow someone.
3. Open **JaegerTraces**, pick `compose-post-service`, click **Find Traces**.

Test data: 962 users with their follows (Reed College Facebook graph) and about 10 posts each.

### A3. Set up vpsmon and build the memory (about 1 hour)
Please note that the less token you use for generating the memory the less time it takes to be constructed, we suggest 3M.
1. Open **VpsmonDashboard** and log in as `admin` with your password.
2. **Settings → LLM API key:** paste your OpenRouter key and save.
3. **Agent runs → Start full build.** The run page shows each step live. If it reaches its token limit it pauses; click **Continue**.
4. When it ends, open **Graph** and **Summaries**. Check that every container shows up as a process on the right server, and that each service has a map.

### A4. Open a terminal on a server

EC2 console → **Instances** → pick `socialnet-vps1-front`, `socialnet-vps2-app`, `socialnet-vps3-data` or `socialnet-mon` → **Connect** → **EC2 Instance Connect** → **Connect**. User `ubuntu`, no key needed. On vps1–3, in `/opt/socialNetwork`:

```bash
sudo docker compose -p socialnet ps                       # what runs on this server
sudo docker compose -p socialnet logs -f user-service     # follow one service's log
sudo docker compose -p socialnet restart user-service     # restart one service
```

### A5. Inject a bug

| Kind | Where | How to apply |
| --- | --- | --- |
| Front-end logic (Lua) | vps1: `nginx-web-server/lua-scripts/...` | `sudo docker compose -p socialnet restart nginx-thrift` |
| Web pages | vps1: `nginx-web-server/pages/...` | refresh the browser |
| Service settings (timeouts, addresses, pool sizes) | vps2: `config/service-config.json` | `sudo docker compose -p socialnet restart` |
| Databases and caches | vps3: `docker-compose.vps3.yml` (memory, limits, flags) | `sudo docker compose -p socialnet up -d` |
| App code (C++) | vps2: `src/<Service>/...` | `sudo sn-rebuild` (10–20 min) |
| Infrastructure | any server | stop a container, fill the disk, limit CPU, slow the network with `tc` |

After changing code or config files, run `sudo sync-code` on mon. It copies the deployed code into `/srv/app`, the folder vpsmon watches. vpsmon saves the change after 5 quiet minutes and, once the graph exists, starts an update run that reads it.

### A6. Investigate

1. Wait until the bug shows: errors, slow pages or wrong results on the site.
2. **Investigations → New investigation.** Describe the problem as a user would ("posts with links fail"), not the cause.
3. Read the report: verdict, root cause, evidence, and the suggested fix. Grade it as in "Run your own graded test" below.

Prometheus on mon collects server metrics (node exporter) and container metrics (cAdvisor) every 15 seconds, and vpsmon queries it during every investigation (CPU, memory, restarts, trends before and after the bug). Prometheus also has 9 alert rules (server down, CPU, memory, disk, out-of-memory kills, containers stopping or restarting), and Alertmanager is set up to send them to vpsmon. To let alerts start investigations on their own:

1. **Settings → Alertmanager → Create new token**, copy it.
2. On mon: `sudo nano /etc/prometheus/vpsmon-alert-token`, paste, save, then `sudo systemctl restart prometheus-alertmanager`.

Each alert then starts an investigation, which spends tokens. Empty the file to turn it off again.

## Part B: Hotel Reservation, A to Z

This is the app all our results come from. The stack rebuilds our 4-server test bed on AWS, with clean code (no bugs) and the same monitoring: Prometheus, 27 alert rules, Alertmanager and Jaeger. Allow about 2.5 hours, including a 1-hour graph build.

| Server | Private IP | Runs |
| --- | --- | --- |
| vps1 (edge) | 10.97.0.126 | nginx (site, port 80), Consul (service registry), frontend and search services |
| vps2 (services) | 10.97.0.232 | profile, geo, rate, recommendation, user, reservation, review, attractions; 4 memcached; report job |
| vps3 (data) | 10.97.0.164 | one MongoDB 8.0 per service (ports 27017–27024), database upkeep jobs |
| mon | 10.97.0.215 | vpsmon (port 8080), Prometheus, Alertmanager, Jaeger (16686), background traffic (about 15 requests/second) |

### B1. Launch (25–35 minutes)

1. Open the [Hotel launch link](https://us-east-1.console.aws.amazon.com/cloudformation/home?region=us-east-1#/stacks/quickcreate?templateURL=https%3A%2F%2Fhotel-launch-7cb525c6.s3.amazonaws.com%2Fhotel-stack.yaml&stackName=hotel).
2. Fill in **AdminPassword**, optionally **AllowedCidr**, and click **Create stack**.
3. Wait for **CREATE\_COMPLETE**. mon builds the Go services, loads the databases (about 500,000 past bookings) and sets up the other servers, so this stack takes longer than the Social Network.
4. Open **Outputs**.

### B2. Try the site

1. Open **WebSite**. Search hotels for dates in April 2015, open the recommendations, log in as `Cornell_1` / `1111111111` (any number 0–500: `Cornell_7` / `7777777777`) and book a room.
2. Open **JaegerTraces**, pick `frontend`, click **Find Traces**.

Test data: 80 hotels, 501 users, about 500,000 bookings (May 2015 – Dec 2016).

### B3. Set up vpsmon and build the memory
Please note that the less token you use for generating the memory the less time it takes to be constructed, we suggest 3M.
Same as A3: log in as `admin`, paste the OpenRouter key under **Settings: secrets LLM API key**, then **Agent runs → Start full build**. Our builds on this app took 58–101 minutes and 3.3–4.1 million tokens.

Optional, to let alerts start investigations on their own (as in our alert-driven tests):

1. **Settings → Alertmanager → Create new token**, copy it.
2. On mon: `sudo nano /etc/prometheus/vpsmon-alert-token`, paste, save, then `sudo systemctl restart prometheus-alertmanager`.

Each alert then starts an investigation and spends tokens. Empty the file to turn it off.

### B4. Open a terminal on a server

EC2 console → **Instances** → `hotel-vps1-edge`, `hotel-vps2-services`, `hotel-vps3-data` or `hotel-mon` → **Connect** → **EC2 Instance Connect**. User `ubuntu`.

```bash
systemctl list-units 'hotel@*'               # vps1/vps2: services on this server
sudo journalctl -u hotel@reservation -f      # follow one service's log
sudo systemctl restart hotel@reservation     # restart one service
systemctl list-units 'mongod@*'              # vps3: the databases
```

Setup log on every server: `/var/log/hotel-setup.log`.

### B5. Inject a bug

| Kind | Where | How to apply |
| --- | --- | --- |
| Service code (Go) | mon: `/opt/hotel-src/services/<service>/...` | `sudo hotel-deploy` on mon (build and roll-out, 3–5 min) |
| Service settings (log level, cache timeout, trace sampling) | vps1/vps2: `/etc/hotel/<service>.env` | `sudo systemctl restart hotel@<service>` |
| Web server (timeouts, keepalive) | vps1: `/etc/nginx/sites-available/hotel` | `sudo nginx -t && sudo systemctl reload nginx` |
| Caches | vps2: `/etc/memcached-<name>.conf` | `sudo systemctl restart memcached@<name>` |
| Databases | vps3: `/etc/mongod-<name>.conf` | `sudo systemctl restart mongod@<name>` |
| Database upkeep jobs | mon: `/opt/hotel-src/deploy/...` | `sudo hotel-deploy` |
| Infrastructure | any server | stop a service, fill the disk, limit CPU, slow the network with `tc` |

`sudo hotel-deploy` builds the code, restarts the services one by one, and copies the code into `/srv/app`, the folder vpsmon watches. `sudo hotel-deploy --no-code-copy` rolls out the same way but vpsmon never sees the new code: this is how to test an "old" bug with no diff.

### B6. Investigate

Ask a question under **Investigations → New investigation**, or let an alert start one. Grade the report as in "Run your own graded test".

## How we tested on the Hotel app

We ran two kinds of tests on the same 4-server Hotel test bed, always with the same model (Qwen3.8 27B on OpenRouter) and an answer key written before each run.

| Test | Question it answers | vpsmon setup | Compared with | Bugs |
| --- | --- | --- | --- | --- |
| Rounds C and D | Is vpsmon better than a plain coding agent given the same access? | Full vpsmon: memory, system map, playbooks, alerts, git diff of new code | Qwen Code (plain Qwen with no memory, no map, no playbooks), same model, same read-only SSH login, a copy of the code | 12 shared bugs + 3 vpsmon-only |
| Memory vs no memory (SBS, N1, B2) | Does the memory help when there is no useful git diff? | vpsmon **without git tools**, with its memory graph | The same vpsmon, also without git, with the memory switched off | 6 + 6 + 15 bugs |

### Why we tested without git

In rounds C and D, vpsmon found most code bugs by reading the diff of the latest release. Real systems often give no such diff:

- the bug is old: it was in the code before monitoring started, or shipped months ago;
- deploys copy built files or containers, with no history on the server;
- many small changes land together, so the diff is too big to point at one line.

So we removed git from the monitoring agent and placed the bugs in the code **before** the memory was built. The agent then has only its memory, the live servers (logs, metrics, `ss`, `ps`) and the current code. Comparing that with the same agent without memory shows what the memory adds on its own.

### How each bug was run

1. Restore the same clean snapshot of all 4 servers.
2. Deploy one release with the bug, hidden in a normal-looking code change (no crash at the changed line).
3. Wait for an alert, or ask a vague customer question ("cheapest hotels look expensive").
4. Let the agent investigate on its own until it writes its report.
5. Grade the report against the answer key.

| Score | Meaning |
| --- | --- |
| Detect | Says something is wrong in the right area |
| Locate | Names the right service and the file and line, or the config key |
| Explain | Explains why it causes what users see |
| Fix | Gives a fix that would work |

We also counted minutes to the first correct mention, total minutes, tokens, invented claims, and background problems wrongly blamed (we left a failing backup job and a dead partner feed running on purpose).

## Our results on the Hotel app

Against plain Qwen Code, vpsmon solved 10 of 12 shared bugs against Qwen's 8 (plus 2 partial), using 37% fewer tokens. Without git, the memory found 14 of 14 scored bugs against 12 without it, using 39% fewer tokens.

Full details in this repo: rounds C and D in [testing/hotel-round-c](testing/hotel-round-c/README.md) and [testing/hotel-round-d](testing/hotel-round-d/README.md) (answer keys, reports, Qwen results); memory vs no memory in [benchmark](benchmark/README.md), with the N1 comparison in [benchmark/results/N1/comparison.md](benchmark/results/N1/comparison.md).

### All runs at a glance

| Run | Bugs | vpsmon | Compared with | Result for compared side | Tokens: vpsmon vs compared |
| --- | --- | --- | --- | --- | --- |
| Round C | 8 shared | 7 solved, 1 missed | Qwen Code, same model | 5 solved, 2 partial, 1 missed | 15.5M vs 28.5M raw (vpsmon incl. update runs) |
| Round C, vpsmon only | 3 | 3 solved | — | — | 8.1M raw |
| Round D (both at the same time) | 4 | 3 solved, 1 missed | Qwen Code, same model | 3 solved, 1 missed | 7.05M vs 7.5M raw (4.2M investigations + 2.85M update runs) |
| SBS run 1 (no git) | 6 | 5 found | vpsmon without memory | 4 found | 2.04M vs 2.81M weighted |
| B2 (no git, memory only) | 6 | 4 found | — | — | 4.14M build |
| N1 (no git, 15 new bugs) | 14 scored | 14 found | vpsmon without memory | 12 found | 2.20M vs 3.63M weighted |

Raw tokens count everything sent, cached included. Weighted tokens = uncached input + 10% of cached input + output, closer to what you pay.

### vpsmon vs plain Qwen Code (rounds C and D)

| Bug | What users see | vpsmon | Qwen | Minutes vpsmon / Qwen | Tokens vpsmon (inv + update) / Qwen |
| --- | --- | --- | --- | --- | --- |
| C16 | Geo reads a 5th hotel that is not there: some searches fail | Solved | Solved | 3 / 1.4 | 0.38 + 0.95M / 0.83M |
| C8 | User client never saved: logins and bookings hang | Solved | Solved | 17 / 8.7 | 1.20 + 0.91M / 2.42M |
| C10 | New database client per login, never closed | Solved | Solved | 3.5 / 2.9 | 0.45 + 1.70M / 1.62M |
| C9 | Rate limit behind nginx: all users share one limit | Solved | Partial | 7.5 / 2.4 | 0.83 + 0.47M / 1.56M |
| C17 | "Cheapest" shows the most expensive hotels | Solved | Solved | 3.7 / 1.6 | 0.72 + 0.26M / 0.55M |
| C7 | 300 ms write timeout: nginx 502 errors | Solved | Partial | 11 / 17.3 | 1.32 + 1.83M / 8.50M |
| C11 | "Show all hotels" fallback shows full hotels | Missed | Missed | 29 / 29.2 | 2.97 + 0.15M / 11.61M |
| C5 | Cache expiry read as a date: nothing stays cached | Solved | Solved | 7.4 / 6.3 | 0.74 + 0.61M / 1.43M |
| D1 | Profile cache key prefix wrong | Solved | Solved | 4.8 / 2.5 | 0.63 + 1.01M / 0.96M |
| D2 | Slow-log map written without a lock: restarts | Solved | Solved | 2.3 / 2.4 | 0.26 + 0.75M / 0.43M |
| D3 | Last night of a stay not checked | Missed | Missed | 18.5 / 19 | 2.35 + 0.54M / 5.55M |
| D4 | 8 ms time budget for rate lookups | Solved | Solved | 6.4 / 2.1 | 0.98 + 0.55M / 0.57M |
| **Total** |  | **10 solved** | **8 solved, 2 partial** | **114 / 96** | **22.6M / 36.0M** |

vpsmon was more complete and cheaper; Qwen was faster on easy bugs. The update-run tokens are paid once per release and shared by every investigation after it. vpsmon also solved C2 (cache timeout read in the wrong unit), C4 (tight timeout plus instant retries) and C1 (search goroutine leak), which we did not give to Qwen.

### Memory vs no memory, no git (run N1, 15 bugs in one release)

| # | Bug | Difficulty | Memory: D L E F | Memory min / tokens | No memory: D L E F | No memory min / tokens |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Search radius 10,000 km | Easy | 1 1 1 1 | 3.9 / 202k | 1 0 0 0 (wrong cause) | 11.1 / 417k |
| 2 | Geo index rebuilt on every search | Medium | 1 1 1 1 | 4.7 / 168k | 1 1 1 1 | 3.9 / 172k |
| 3 | De-duplication drops the last hotel | Medium | 1 1 1 1 | 5.0 / 168k | 1 1 1 1 | 18.4 / 641k |
| 4 | Nearest-hotel cache ignores location | Medium | 1 1 1 1 | 2.0 / 102k | 1 1 1 1 | 3.9 / 268k |
| 5 | Profile service memory leak | Medium | 1 1 1 1 | 3.8 / 126k | 1 1 1 1 | 4.9 / 144k |
| 6 | Phone number dropped from cache | Hard | 1 1 1 1 | 1.7 / 105k | 1 1 1 1 | 3.2 / 166k |
| 7 | Only 100 users loaded | Medium | 1 1 1 1 | 3.5 / 165k | 1 1 1 1 | 11.6 / 346k |
| 8 | Any password accepted for 5 minutes | Hard | 1 1 1 1 | 1.4 / 83k | 1 1 1 1 | 3.2 / 116k |
| 9 | Stays across a month end counted wrong | Medium | 1 1 1 1 | 1.4 / 69k | 1 1 1 1 | 2.0 / 71k |
| 10 | Reviews off by one | Medium | 1 1 1 1 | 2.5 / 119k | 1 1 1 1 | 3.5 / 190k |
| 11 | Latitude and longitude swapped | Easy | 1 1 1 1 | 2.3 / 148k | 1 1 1 1 | 4.7 / 146k |
| 12 | Museums read the restaurant index | Easy | 1 1 1 1 | 0.9 / 70k | 1 1 1 1 | 2.5 / 91k |
| 14 | Geo database logs every query | Easy | 1 1 1 1 | 1.4 / 83k | 1 1 1 1 | 7.3 / 159k |
| 15 | Reservation database capped at 5 connections | Hard | 1 1 1 1 | 15.8 / 592k | 1 0 0 0 (wrong cause) | 16.3 / 702k |
| **Total (14 scored)** |  |  | **14 of 14** | **50 min / 2.20M** | **12 of 14** | **96 min / 3.63M** |

D L E F = Detect, Locate, Explain, Fix (1 = yes). Tokens are weighted. Bug 13 (cleanup job deletes all bookings) never fired, because the job kept failing, so it was not scored. Counting the memory's update run (1.09M), memory still used 10% fewer tokens in total.

- On bug 15 the update run had already marked the 5-connection cap as a weak spot in the graph, so the memory side named it in 0.3 minutes. The no-memory side never found it.
- No-memory reports had 2 wrong causes and 1 invented claim; memory reports had none. Memory suggested one harmful fix on the unscored bug 13.
- Neither side blamed the background problems we left running.

### Earlier memory runs (6 bugs, no git)

| Run | With memory | Without memory | Note |
| --- | --- | --- | --- |
| SBS run 1 | 5 of 6 found, 2.04M weighted | 4 of 6 found, 2.81M weighted | Memory found a silent cache bug (45-day expiry, so nothing cached) in a general health review, with no alert |
| SBS run 2 (repeat) | 5 of 5 asked found | 5 of 5 asked found | Memory reached the cause faster on 2 bugs, but was not cheaper: that build's graph was weaker (5 incomplete maps) |
| B2 | 4 of 6 found | — | The 2 misses had no alert or were hidden by another live bug |

What we learned: the memory helps most when the graph is complete. A weak graph can send the agent down a dead end. The agent also tends to keep checking after it has the answer, which costs tokens.

## Run your own graded test

Run vpsmon and plain Qwen **at the same time, on the same bug**, so you can watch both side by side. This is how we ran round D. Write the answer key first, plant one bug, then start both with the same question at the same moment: both see the same live system, the same symptoms and the same minute after the deploy.

Set up Qwen (step 4, part 1) before you plant the bug, so both can start together. Keep two windows open: the vpsmon investigation page in the browser, and the mon terminal running Qwen.

### 1. Plan the bug and write the answer key

1. Pick a bug that misbehaves only at runtime (a wrong limit, a unit mix-up, a leak), not a crash on the changed line.
2. Write down before you start: the service, the file and line (or config key), why it causes the symptom, and the fix.
3. Write the question a customer would ask, without naming the cause: "some searches return no hotels".

### 2. Choose the scenario

| Scenario | How | What it tests |
| --- | --- | --- |
| New release (vpsmon sees the diff) | Build the graph first, then plant the bug and run `sudo sync-code` (Social Network) or `sudo hotel-deploy` (Hotel) | vpsmon with everything, as in rounds C and D |
| Old bug (no diff) | Plant the bug and deploy **before** the graph build. On Hotel you can also use `sudo hotel-deploy --no-code-copy` | The memory alone, as in our no-git runs |

### 3. Start vpsmon and Qwen together

1. Wait until the bug shows on the site or in an alert (5–30 minutes, depending on the bug).
2. Have the Qwen command from step 4 typed and ready in the mon terminal.
3. **Investigations → New investigation**, paste the question, click start, and press Enter in the Qwen terminal right away. Note the start time.
4. Watch both: the vpsmon page shows each step live, and Qwen prints its steps in the terminal.
5. When each report is in, note its minutes and tokens (vpsmon shows them on the investigation page).

### 4. Set up and run plain Qwen (no memory, no map, no playbooks)

This is our baseline: the same model in Qwen Code, with only the server addresses, the same read-only login and a copy of the code. Run it on mon as a separate user without sudo, so it cannot change anything.

1. Open a terminal on mon (A4 or B4) and set up the user once:

```bash
sudo useradd -m -s /bin/bash qwen
sudo install -m 0600 -o qwen /root/vpsmon-key/id_ed25519 /home/qwen/monitor-key
sudo rsync -a /srv/app/ /home/qwen/code/ && sudo chown -R qwen:qwen /home/qwen/code
sudo -iu qwen
export PATH=/opt/node-v22.20.0-linux-x64/bin:$HOME/.local/bin:$PATH
npm install -g --prefix ~/.local @qwen-code/qwen-code
```

2. Point Qwen Code at OpenRouter. Type your key yourself into the terminal; don't share it:

```bash
export OPENAI_BASE_URL=https://openrouter.ai/api/v1
export OPENAI_API_KEY=<your OpenRouter key>
export OPENAI_MODEL=qwen/qwen3.8-27b
```

3. Save the prompt below as `~/prompt.txt` (`nano ~/prompt.txt`), with your question in it. The server addresses are the same on both stacks. Then start Qwen in the code folder:

```bash
cd ~/code && qwen --approval-mode yolo "$(cat ~/prompt.txt)"
```

```text
I run the app in this repo on 4 Ubuntu servers:
- vps1 10.97.0.126
- vps2 10.97.0.232
- vps3 10.97.0.164
- mon 10.97.0.215

You can log in to any of them with: ssh -i ~/monitor-key -o StrictHostKeyChecking=no monitor@<ip>
That account is read-only. Don't change anything on the servers.

<the same customer question or alert text you gave vpsmon>

Find the root cause and tell me how to fix it.
```

4. Note the minutes and the tokens (OpenRouter's activity page shows each run's tokens).
5. Before the next bug, clear Qwen's memory: `rm -rf ~/.qwen/memories ~/.qwen/projects`.

### 5. Grade both reports

| Bug | Side | Detect | Locate | Explain | Fix | First right mention (min) | Total (min) | Tokens | Invented claims |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| your bug | vpsmon |  |  |  |  |  |  |  |  |
| your bug | Qwen |  |  |  |  |  |  |  |  |

Solved = all four scores. Partial = right area but wrong spot or wrong reason. Missed = wrong cause.

### 6. Reset between bugs

Undo the bug (put the file back and redeploy), wait 10 minutes for the site to settle, and start the next one. For a fully clean start, delete the stack and launch it again.

## Delete everything and troubleshooting

When you finish: CloudFormation → select the stack → **Delete**. This removes all 4 servers and the network, so nothing keeps costing money.

| Problem | What to do |
| --- | --- |
| Stack fails with "more vCPU capacity than your current vCPU limit" | New AWS accounts allow 16 vCPUs; each stack uses 8. Delete another stack, or ask AWS for a higher limit (Service Quotas → EC2 → Running On-Demand Standard instances). |
| Stack fails during setup | Open a terminal on mon and read `/var/log/vpsmon-setup.log` (Social Network) or `/var/log/hotel-setup.log` (Hotel). To keep the servers for reading, launch with **Stack failure options → Preserve successfully provisioned resources**. |
| Graph build pauses | It reached its token limit. Click **Continue** on the banner; the partial graph is kept. |
| A build or investigation says "Missing credentials" | The OpenRouter key is not saved: **Settings → LLM API key**. Then continue the paused run. |
| Dashboard not reachable | Check that **AllowedCidr** includes your IP, and that you use `http://` (not https) and port 8080. |
| vpsmon itself | On mon: `sudo journalctl -u vpsmon -f` |
