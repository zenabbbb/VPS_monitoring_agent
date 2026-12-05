# vpsmon memory after the first full build

Everything the memory agent built, saved before the graph is rebuilt. Raw API answers are in `raw/`.

## Runs

- run 1: initial done, tokens 4048878 / 4500000, 2026-12-03T00:06:25+00:00 to 2026-12-03T01:19:28+00:00

## Summaries

### system

# system

Hotel booking demo (DeathStarBench-style) across 4 Ubuntu 24.04 VPSes: **vps1** (edge: nginx :80, consul registry, frontend :5000, search :8082), **vps2** (8 Go gRPC services :8081-8089 + 4 memcached instances :11211-11214), **vps3** (8 MongoDB 8.0 instances :27017-27024 + backup/maintenance jobs), **mon** (Prometheus, Alertmanager, Jaeger, blackbox, node-exporters, vpsmon, hotel-traffic loadgen). All app code is one Go repo deployed from /opt/hotel/current via systemd hotel@%i units; each service registers in consul (srv-*) and resolves peers by name.

**Request flow.** Browser (or hotel-traffic at 15 RPS) -> nginx :80 (proxies / to 127.0.0.1:5000) -> frontend -> gRPC fan-out: /hotels => search.Nearby (which calls geo.Nearby + rate.GetRates) then reservation.CheckAvailability + profile.GetProfiles in parallel; /recommendations => recommendation.GetRecommendations + profile.GetProfiles; /user,/review,/restaurants,/museums,/cinema => user.CheckUser + the domain service; /reservation => user.CheckUser + reservation.MakeReservation (booking). Per-service data path: memcached read-through in front of the service's own MongoDB on vps3 (rate has 45d TTL; review/profile/reservation keys have NO TTL); geo/attractions/recommendation/user load all data into memory at startup and never refresh.

**Observability.** Prometheus (mon:9090, 7d retention, 40 targets, 11 jobs, ~25 alert rules) -> Alertmanager :9093 -> single webhook receiver POST /api/alertmanager to vpsmon (127.0.0.1:8080) - vpsmon is the alert intake and has NO secondary receiver. Traces: jaeger-client-go UDP 6831 -> Jaeger all-in-one on mon (in-memory store, 20000-trace cap, lost on restart; UI :16686). App logs: zerolog JSON -> journald (`journalctl -u hotel@<name>`); nginx custom hotel access format (rt/urt/us) at /var/log/nginx/hotel_access.log; MongoDB per-instance files /var/log/mongodb/<name>.log, logrotate daily keep 7. Blackbox probes 5 vps1 endpoints (job blackbox).

**Known weak spots (evidence-backed).** (1) Auth is username+password in URL query strings on 6 frontend routes, so credentials land unmasked in nginx access log; failed auth on 5 handlers does not stop the downstream call; /reservation MakeReservation failures return a bare 500 with no server-side log. (2) Dropped error text: Msgf with no %v in attractions, geo, profile, rate, recommendation, reservation (3 sites), review (2 sites), user loadUsers - mongo failures log no root cause (code-log suggestions #1-#10 saved, unapplied). (3) In-memory indexes (geo, attractions, recommendation, user) go stale forever until restart; a failed startup load makes them serve empty/wrong results while staying consul-healthy. (4) profile/review/reservation cache negative or stale results with no TTL (profile caches "null" after a mongo failure; review caches empty list forever). (5) Single-node consul, unauthenticated UI :8500; all MongoDB ports on 0.0.0.0 with per-user auth only; all 4 memcached on 0.0.0.0, no auth, no TLS; Prometheus :9090 lifecycle endpoints unauthenticated on all interfaces; Jaeger UI/OTLP unauthenticated on 0.0.0.0. (6) nginx /partner/ location targets 127.0.0.1:9300 which has no listener on vps1 (dead route, 502; the hotel-traffic service it probably means runs on mon) - its blackbox probe therefore fails by design. (7) vpsmon has no self-metrics; single LLM provider (OpenRouter qwen3.8-27b, no fallbacks); alertmanager->vpsmon webhook showed client errors at snapshot time (AlertmanagerNotificationsFailing pending), so alert delivery was degraded then. (8) vps3 disk 68% used; mongo logs grew to 18-37MB before rotation. (9) Frontend rate limiter returns 429 outside metrics wrapper (429s and /healthz invisible in http_requests_total); no per-call gRPC deadlines anywhere. (10) hotel-traffic daemon threads are unguarded - a thread exception kills that share of load silently (script not in repo; patch not offered).

**Log-level caveat.** All hotel services read LOG_LEVEL from root-only /etc/hotel/<name>.env (values unverified): code default is "info", but an *empty* LOG_LEVEL maps to ErrorLevel (tune/setting.go:38), which would suppress the startup/seed/info lines that several diagnostics rely on.

**Log suggestion status.** 10 code-log suggestions (#1-#7, #9-#11) proposed, all unapplied (read-only mode). No config-log suggestions were needed: prometheus/alertmanager/jaeger/consul/node-exporter/blackbox logging verified at default with no gap; nginx and mongodb already have non-default (good) logging.

### alertmanager

# alertmanager

Third-party Prometheus Alertmanager 0.26.0+ds (Debian package) on mon (10.97.0.215), unit `prometheus-alertmanager.service`, HTTP API/UI on `*:9093`, user `prometheus`, Restart=on-failure. The unit starts the binary with `$ARGS` from `/etc/default/prometheus-alertmanager`, which is empty — so every flag (config path, data dir, log level) is the Debian built-in default. Verified via `strings` on the binary: default config path is `/etc/prometheus/alertmanager.yml`, default data dir `/var/lib/prometheus/alertmanager` (contains nflog + silences). The alerting file is a single flat config (no include mechanism, no templates referenced).

Effective config: one root route, no `group_by` (deliberate, per comment: all alerts form one group so related alerts reach the same investigation), `group_wait 30s`, `group_interval 5m`, `repeat_interval 4h`. The single receiver `vpsmon` is a webhook to `http://127.0.0.1:8080/api/alertmanager` with `send_resolved: true` and an authorization credentials file (masked). If that webhook fails, alerts go nowhere — there is no secondary receiver.

Flows in: Prometheus pushes alert groups from its rules (`/etc/prometheus/rules/alerts.yml`) to `localhost:9093`. Out: webhook POSTs to vpsmon (loopback :8080), which feeds investigations. Metrics: scraped by Prometheus job `alertmanager` (localhost:9093), 377 series including `alertmanager_notifications_total` and `alertmanager_http_request_duration_seconds`.

Logs: default stderr → journald via `journalctl -u prometheus-alertmanager`; no `--log.file`, log level default (info). No rotation concerns (journald). Known weak spot observed: the rule `AlertmanagerNotificationsFailing` (reason=clientError, integration=webhook) was present as a pending alert in Prometheus — evidence the vpsmon webhook was returning client errors at snapshot time, so alert delivery to vpsmon was degraded. Watch `alertmanager_notifications_total{integration="webhook"}` and that rule when investigating "alerts not arriving" problems.

### attractions

# attractions

Go gRPC service on vps2 (hotel@attractions, port 8089 gRPC, 9089 /metrics). It answers one kind of work: the frontend calls `NearbyRest`, `NearbyMus`, `NearbyCinema` (service `attractions.Attractions`, request `{hotelId}`) from services/frontend/server.go. Each handler looks up the hotel's lat/lon in `attractions-db.hotels` (mongodb-attractions:27024), then runs KNearest(5) within 10 km on an in-memory hailocab/go-geoindex clustering index. The four indices (hotels, restaurants, museums, cinemas) are loaded in full at startup and never refreshed - new or moved documents are invisible until the process restarts.

Storage is MongoDB only: db `attractions-db`, collections `hotels` (hotelId, lat, lon), `restaurants` (restaurantId, lat, lon, restaurantName, rating, type), `museums` (museumId, lat, lon, museumName, type), `cinemas` (cinemaId, lat, lon, cinemaName, type). The service seeds hotels/restaurants/museums with 6 test documents each only when empty (obs.SeedOnce) and creates an index on the id field; **cinemas is never seeded by code**, so NearbyCinema likely always returns an empty list. No cache is used (the memcached client in cmd/attractions/main.go is commented out). The only per-request DB access is the hotels Find; nearby search itself is in-process.

Outgoing calls: registers/deregisters `srv-attractions` in consul (agent API :8500, gRPC health check 5s) and reports Jaeger spans (UDP :6831, 1% sampling by default, env JAEGER_SAMPLE_RATIO). No other services or external APIs are called. Settings: `/etc/hotel/config.json` (AttractionsPort, AttractionsMongoAddress, AttractionsIP, consulAddress, jaegerAddress; AttractionsIP is absent from the repo snapshot so registration falls back to the first non-loopback IP) plus `/etc/hotel/attractions.env` (root-only; LOG_LEVEL default info, METRICS_PORT, GC, JAEGER_SAMPLE_RATIO, TLS - values unverified).

Logs: zerolog to stdout captured by journald - `journalctl -u hotel@attractions` (info level by default; the per-request TRACE lines are off unless LOG_LEVEL=trace). Metrics: Prometheus job `hotel` (vps2:9089, health=up) - grpc_server_requests_total/duration, mongo_op_duration_seconds, requests_in_flight, app_panics_total, app_log_messages_total, build_info; traces in Jaeger (UI on mon:16686).

Weak spots (verified in code): (1) in all three handlers the mongo Find error is logged via `log.Error().Msgf("Failed get hotels: ", err)` - err has no format verb, so the real error text never appears in the journal and the handler continues with lat=0/lon=0, returning 0 attractions silently (code-log suggestion #1 saved); `curr.All` errors are also ignored. (2) hotels lookup uses context.TODO() (no client deadline); the geo indices go stale until restart. (3) `NearbyRest`'s `mongoSpan` is started but never finished (missing Finish) - spans may not be reported.

### blackbox-exporter

blackbox-exporter (third-party, Prometheus black-box prober, v0.24.0, on `mon`, HTTP :9115, unit `prometheus-blackbox-exporter.service`, user prometheus).

Role: it does not expose application data — Prometheus pulls it. Job `blackbox` (prometheus.yml line 74, metrics_path `/probe`, file_sd `/etc/prometheus/file_sd/probes.yml`) rewrites `__address__` to `localhost:9115` and passes `module` and `target` as query params. The prober then dials the external target itself and reports success/timing.

Effective config: single file `/etc/prometheus/blackbox.yml`, no includes, no log overrides (defaults: log.level=info, log.format=logfmt). Two modules — `http_2xx` (http prober, 5s timeout, valid_status_codes=[200], body must match regexp `.+`) and `tcp_connect` (tcp prober, 3s timeout).

Probe targets (all on vps1, 5 total, from probes.yml): 4 HTTP 2xx via nginx :80 — `http://vps1/` (home), `/hotels?...` (search), `/recommendations?...` (recommendations), `/partner/availability` (partner-availability) — plus 1 TCP connect to `vps1:8500` (consul). So the /partner/availability probe exists but its nginx upstream is a dead route (no listener on 127.0.0.1:9300), so that probe is expected to fail/502; that is a known, already-noted weakness, not something to fix in the prober.

Metrics: `probe_success`, `probe_duration_seconds`, `probe_http_status_code`, `probe_http_content_length`, `probe_http_redirects`, `probe_http_ssl`, `probe_failed_due_to_regex`, etc. (job=blackbox). These are the actual probe outcome records — probe results are metrics, not file logs, by design.

Logs: journald only (`journalctl -u prometheus-blackbox-exporter`), default level. No log gap to suggest: probe failures are visible in metrics; a config-log change is not warranted.

Surprising/notes: the earlier Level 1 node named the unit `blackbox-exporter.service` but the real unit is `prometheus-blackbox-exporter.service` (corrected). No data dir, no external DB, no queue.

### consul

Consul v1.21.5 — single-node service registry on vps1 (datacenter `hotel`). Mapped from its config on the server (third-party, `code_folder: none (third-party)`).

Config: exactly one file, `/etc/consul.d/consul.hcl` (config-dir `/etc/consul.d`); no `include`/`include_dir` directives; `consul.env` is 0 bytes (loaded via `EnvironmentFile=-` in the unit). Effective settings, all non-default vs. v1.21.5 docs: `datacenter=hotel` (default dc1); `server=true` + `bootstrap_expect=1` (default is a client; this is a single-node raft bootstrap, so a single point of failure for the whole registry); `client_addr=0.0.0.0` (default 127.0.0.1) so the HTTP/gRPC/DNS listeners are open on all interfaces; `ui_config.enabled=true` (default false) — web UI on :8500, unauthenticated; `data_dir=/opt/consul` (default /var/lib/consul); `bind_addr` = private-IPv4 template (i.e. 10.97.0.126, not 0.0.0.0) for the server ports; `log_level=INFO` (same as default); telemetry block `prometheus_retention_time=60s` (default 0s = off; 60s ≈ 12× the 5s scrape) and `disable_hostname=true` (default false).

Listeners (all verified with `ss -tlnp`): 8500 HTTP API + UI, 8503 gRPC, 8600 DNS on 0.0.0.0; 8300/8301/8302 serf/rpc on the private address. All 9 registered backend services (search, geo, profile, rate, recommendation, user, reservation, review, attractions) plus the `consul` self-check are in the catalog; `frontend` is deliberately absent (reached by IP via nginx). `consul members` shows exactly one alive server (vps1, protocol 2).

Logs: no log file is configured — the agent writes to stdout/stderr at INFO, captured by journald; use `journalctl -u consul`. journald has no size override in effect (default retention; /var/log/journal ~25M at check time).

Metrics: Prometheus job `consul` scrapes `vps1:8500/v1/agent/metrics` (health=up, 40 active targets overall), enabled by the 60s retention setting. Blackbox also tcp-connects `vps1:8500` (job blackbox, probe consul).

No config or code log suggestions: the agent already logs to journald at the default level with no file rotation needed, and the only log-relevant setting (log_level) is at its default.

### frontend

# frontend

Go HTTP front-end on **vps1** (`hotel@frontend`, user `hotel`, `/opt/hotel/current`, port **5000** HTTP, metrics **9080**). It sits behind nginx (:80) and is the only service browsers hit. It stores nothing (no DB, no memcache, no queue — verified by full read of `services/frontend` + greps); its only state is the embedded `static/` assets (served at `/` with 1h browser cache) and an in-memory per-client rate limiter. It is **not** registered in consul (verified live); it uses consul only to resolve backend names (`consul://<addr>/srv-*?healthy=true`, round_robin).

**Entry points** (all any-method; params in query string): `/` static map page; `/hotels` (inDate,outDate,lat,lon,locale) — calls search.Nearby, then reservation.CheckAvailability and profile.GetProfiles **in parallel**, filters to available hotels (degrades to all-nearby on availability error, warn-logged); `/recommendations` (require=dis|rate|price) — recommendation.GetRecommendations then profile.GetProfiles; `/user` (login check); `/review`, `/restaurants`, `/museums`, `/cinema` (auth check then review/attractions); `/reservation` (auth check then reservation.MakeReservation — **booking/checkout path**); `/healthz` (plain "ok", uninstrumented).

**Passes through**: limiter (token bucket 20 req/s per client, burst 40, 429 above — outside the metrics wrapper) → TracedServeMux (jaeger span per request, 1% default sampling) → obs.HTTP (per-route http_requests_total/duration/response bytes, panic recovery, 5xx error log) → handler. Handlers hold 6 eager gRPC clients (dialed at startup, fatal on failure) plus the **user client dialed lazily** on first use so the frontend can start before the user service comes up.

**Calls** (all blocking, no per-call gRPC deadlines; ctx = request context only): search→Nearby; reservation→CheckAvailability & MakeReservation; profile→GetProfiles; recommendation→GetRecommendations; user→CheckUser (6 handlers); review→GetReviews; attractions→NearbyRest/Mus/Cinema; consul :8500 (name resolution); jaeger agent 6831 (spans).

**Quirks / weak spots**: (1) auth is username+password in the URL query string and, on the 5 attractions/review/reservation handlers, a failed auth check does **not** stop the downstream call — only the message changes; (2) `/reservation` MakeReservation errors are sent to the client as a bare 500 with **no server-side log** (code-log suggestion #11 saved: log hotelId/dates/rooms + gRPC error); (3) 429s and `/healthz` are invisible in `http_requests_total`; (4) lat/lon float-parse errors are ignored (0,0 sent downstream); (5) `number` omitted → RoomNumber=0 on booking.

**Settings**: `/etc/hotel/config.json` (HOTEL_CONFIG; repo snapshot FrontendPort=5000, KnativeDomainName empty → consul resolver branch; live file root-only, values unverified); `/etc/hotel/frontend.env` (secret; METRICS_PORT=9080 proven by live Prometheus target); env tunables LOG_LEVEL (default info), GC (100), JAEGER_SAMPLE_RATIO (0.01), TLS (off by default; when set, HTTPS from `x509/server_cert.pem`); CLI flags `-jaegeraddr`/`-consuladdr` override config.

**Logs & metrics**: app log = zerolog console to stdout → journald (`journalctl -u hotel@frontend`), level via LOG_LEVEL. Metrics: Prometheus job `hotel`, instance `vps1:9080`, `service=frontend`, role `edge`; verified series include http_requests_total (routes /, /hotels, /recommendations, /user, /review, /restaurants, /reservation with 200/400/404/500), http_request_duration_seconds, grpc_client_requests_total, build_info. Traces in Jaeger (1% sampling).

### geo

# geo (vps2)

Go gRPC service (systemd `hotel@geo`, user hotel, binary `/opt/hotel/current/bin/geo`) answering one method: `geo.Geo/Nearby(lat,lon)` -> up to 5 hotelIds within 10 km. It is the location provider for hotel search: the **search** service (vps1) holds a geoClient and calls it (frontend `/hotels?lat=&lon=` -> search -> geo, then search asks rate for availability). Nothing else in the repo dials it.

## Flow
Startup: reads `/etc/hotel/config.json` (HOTEL_CONFIG) -> connects to `GeoMongoAddress` (mongodb-geo :27017 on vps3) -> seeds `geo-db.geo` with 80 SF-bay points (hotelId 1-80) via `obs.SeedOnce` **only if empty** -> loads ALL documents into an in-memory `go-geoindex` ClusteringIndex (`newGeoIndex`) -> registers `srv-geo` in Consul (gRPC health check 5s) -> listens :8083. Each `Nearby` call is answered entirely from memory via `KNearest` (no per-request DB hit); the index is **never refreshed while running** - a running process only sees data from its own start time.

## Stores / calls
- Reads/writes: single MongoDB collection `geo-db.geo` (hotelId, lat, lon) at vps3 mongod@geo :27017 - startup seed (write if empty) + full load (read) only. No memcache, no queues, no external APIs.
- Outbound: Consul agent :8500 (register/deregister), Jaeger agent UDP 6831 on mon (1% probabilistic sampling, env `JAEGER_SAMPLE_RATIO`), MongoDB. gRPC is insecure unless env `TLS` is set (x509 certs in working dir).

## Settings
`/etc/hotel/config.json` (root-only, mode 640; geo uses GeoPort=8083, GeoMongoAddress, GeoIP, consulAddress, jaegerAddress) + `/etc/hotel/geo.env` (root-only; env vars read by shared code: METRICS_PORT=9083, LOG_LEVEL default info, GC, JAEGER_SAMPLE_RATIO, DSB_GRPC_NETWORK, TLS). Live values unverified by monitor user (root-only files); repo snapshot of config.json matches the L1 notes.

## Logs / metrics
- Logs: zerolog console to stdout -> journald, `journalctl -u hotel@geo`, default level **info** (code has trace-level per-request logs + a debug "geo nearby" line with found count and farthest_km, visible at DEBUG/TRACE).
- Metrics: `:9083/metrics`, scraped by Prometheus job `hotel` target `vps2:9083` (labels service=geo, role=services; `up`=1 verified). Standard shared set: `grpc_server_requests_total`, `grpc_server_request_duration_seconds`, `requests_in_flight`, `mongo_op_duration_seconds`, `app_log_messages_total`, `build_info`.
- Log gap fixed by **code suggestion #2** (saved, not applied): the startup mongo error is logged without `%v` (error text dropped) and there was no record of how many points loaded, so an empty/stale geo index after a mongo outage is invisible in logs while the service stays registered-healthy and returns 0 hotels.

## Weak spots
- In-memory index is loaded once and never invalidated; data changes require a restart to take effect (by design, but a source of stale results).
- Startup failure path is nearly silent (dropped error text, no point count) - until suggestion #2 is applied.
- No TLS by default; index holds all hotels in RAM (tiny today: 80 seed points).
- `GeoIP` absent from the repo config snapshot -> registration uses the first non-loopback IP (`registry.getLocalIP`); live config unverified.

### hotel-traffic

# hotel-traffic (load generator, mon)

Synthetic load generator for the live hotel site: a single 192-line stdlib-only Python script at `/opt/hotel-traffic/hotel-traffic.py` (user `traffic`, systemd unit `hotel-traffic.service`, Restart=on-failure). It is **not in the repository** — it exists only on the server; treat it as third-party, config-mapped.

What it does: 8 worker threads keep a steady 15 RPS (`TRAFFIC_RPS`) against `HOTEL_URL=http://vps1` (nginx :80 -> frontend :5000) with the DeathStarBench mix — 60% `GET /hotels`, 39% `GET /recommendations`, 0.5% `POST /user`, 0.5% `POST /reservation`, plus ~3% "abandoned" requests (30 ms timeout, counted separately, never a failure) and ~2% scanner/broken-link noise on paths like `/.env`, `/wp-login.php`, `/xmlrpc.php`. A separate journey thread runs login -> search -> book every 10 s (`JOURNEY_EVERY_S` default). Random 2015-04 dates, Stanford-area coordinates, `Cornell_<0-500>` users, hotelId 1-80.

Observers: the only listener is the metrics endpoint `GET /metrics` on `0.0.0.0:9300` (HTTP access logging explicitly suppressed in the code). Prometheus job `traffic` (static config, target `localhost:9300`, labels service=hotel-traffic host=mon role=control) scrapes `sim_actions_total{action}`, `sim_action_latency_seconds_sum{action}`, `sim_action_failures_total{action,reason}`. **All counters are in memory and reset on process restart** — a counter reset is normal, not a bug.

Logs: only journald (`journalctl -u hotel-traffic`); the script prints nothing on the happy path. Known weak spots (evidence: script lines 143-158, 184): (1) worker/journey daemon threads are unguarded — an unexpected exception kills the thread silently and permanently (main process stays up, `Restart=on-failure` never fires); the symptom is RPS dropping by ~1/8 or journeys stopping, visible only via `sim_actions_total` rate; (2) the effective config is never logged at startup. A code-log patch cannot be offered here because the file is absent from the repo copy — developer to add thread guards + a startup log line if they adopt the script into the repo.

State verified 2026-12-03: active, NRestarts=0, 0.0.0.0:9300 listening.

### jaeger

# jaeger

Jaeger v2.23.0 all-in-one (OpenTelemetry Collector-based binary) on `mon` (10.97.0.215), unit `jaeger.service`, user `jaeger`, MemoryMax=400M. Config: single file `/etc/jaeger/config.yaml` (no includes), OTel Collector format.

**How it works.** Trace pipeline: receivers `otlp` (gRPC :4317, HTTP :4318) and `jaeger` (thrift_compact UDP :6831) -> `batch` (all defaults) -> `jaeger_storage_exporter` into an in-memory store (`max_traces=20000`, 10x below the 200000 default — likely set to fit the 400M memory cap). `jaeger_query` extension reads the same memory store: HTTP :16686 (UI + search API, 0.0.0.0, no auth) and gRPC :16685 (default, not in config). `healthcheckv2` on :13133. Prometheus metrics exposed at :8888 (level basic: otelcol_receiver/exporter spans, process CPU/mem).

**Trace flow.** All hotel Go services (frontend, search, 8 gRPC services) use jaeger-client-go v2.30.0 (`tracing/tracer.go`): UDP thrift to the `jaegerAddress` from `HOTEL_CONFIG` (repo config.json says `jaeger:6831`; live server configs unreadable to monitor — unverified), probabilistic sampler at `JAEGER_SAMPLE_RATIO=0.1` per-service env (README default 0.01). Confirmed live: `otelcol_receiver_accepted_spans{receiver="jaeger",transport="udp_thrift_compact"}` present in Prometheus; scrape job `jaeger` target localhost:8888 health=up.

**Logs.** stderr -> journald (`journalctl -u jaeger`), level `info` (= default). No log file configured, no custom format. No config-level gaps found; no suggestions made this stage.

**Port correction (Level 1 fixed).** Earlier Level-1 data wrongly assigned 8888 and 13133 to `proc:vpsmon`; `ss -tlnp` shows both (and 16685/16686) owned by the jaeger process (pid 738). vpsmon binds only 127.0.0.1:8080.

**Weak spots.** In-memory storage only: all traces are lost on restart, and beyond 20000 traces the oldest are dropped FIFO (at 10% sampling over 10+ services, 20k traces is a short window). Query UI and all listeners on 0.0.0.0 with no auth. OTLP :4317/:4318 also open on 0.0.0.0 (unused by hotel services).

**Unverified.** Live `jaegerAddress` in server-side `/etc/hotel/config.json` (permission denied); default `max_traces` of 200000 (contrib docs 404 on fetch attempt); :16685 default port origin.

### memcached (4 instances)

# memcached (4 instances) — vps2

Four in-memory cache instances of memcached 1.6.24 (deb 1.6.24-1ubuntu0.3) on vps2, one per data-domain service: rate :11211 (128 MB), profile :11212 (128 MB), reservation/reserve :11213 (128 MB), review :11214 (64 MB). Each runs as its own systemd instance of the custom template `memcached@.service` (unit at /etc/systemd/system/memcached@.service, foreground run, Restart=on-failure/2s, user memcache via -u). Config is one flat flag file per instance (/etc/memcached-<name>.conf), no includes: -l 0.0.0.0, -U 0 (UDP disabled — the 1.6 default is UDP on, this is the one real hardening change), -m 128/64 (default 64), -c 1024 (default), -t 2 (default 0), -u memcache.

Usage: hotel services read/write their own cache (profile, rate, reservation, review all reference memcached in code — gets/sets, multi-gets for rate and capacity numbers in reservation). Live `ss` on vps2 showed established loopback connections to all four cache ports, consistent with each service using its named cache; the repo's config.json snapshot has all MemcAddresses at port 11211, but the live /etc/hotel/config.json is root-only, so the exact live host/port per service is unverified. Cache is used as a read-through layer in front of the per-service MongoDB on vps3: miss -> mongo -> set.

Metrics: Prometheus job `memcached` scrapes memcached_exporter (vps2:9150) once per cache at /scrape?target=localhost:<port> with labels cache=rate|profile|reservation|review — all 4 targets up, so each cache is independently observable (hit ratio, items, evictions, connections, memory). Job `exporters` also scrapes vps2:9150 up. The exporter itself was started with an empty --memcached.address (its own /metrics shows build info only; per-cache data comes via the /scrape?target= calls). The hotel services also emit obs `cache_requests_total{result=hit|miss|error}` on their own 908x metrics, so hit/miss behavior is visible from the service side too.

Logs: no log file, no logrotate — the template unit runs memcached in the foreground, so stderr (startup line, warnings like item-too-large) goes to journald: `journalctl -u memcached@<name>`. Verbosity is default (no -v); memcached does not log per-request by design, so hit/miss diagnostics come from Prometheus, not logs. No config gap worth suggesting was found (logging is standard for memcached 1.6; exporter covers the telemetry role).

Weak spots: all four listeners bind 0.0.0.0 with no auth, no TLS, UDP off — any host that can reach vps2 can read/evict cache entries; 11211 is also the conventional port. Review cache is half the size (64 MB) of the others; evictions there would show in the exporter metrics. Data is ephemeral — full loss on restart, by design.

Missing/unverified: live MemcAddress values per service (root-only config.json; repo snapshot says :11211 for all); exporter version (curl/man not permitted to run); journald size/retention overrides on vps2 not checked; exact caller->listener edges not saved (facts above stand in).

### mongodb (8 instances)

# mongodb (8 instances) — vps3 (10.97.0.164)

Eight single-node MongoDB 8.0.38 (package mongodb-org-server 8.0.38) instances, one per hotel data service:
geo:27017, profile:27018, rate:27019, recommendation:27020, reservation:27021, user:27022, review:27023,
attractions:27024 (ports verified via `ss`; 1:1 caller mapping verified via established conns from vps2, 3 per service).
Run as systemd `mongod@<name>` (User=mongodb, Restart=on-failure/3s, LimitNOFILE/NPROC=64000). Config: flat
`/etc/mongod-<name>.conf` (no includes), managed copies at `/etc/hotel-infra/mongod/<name>.conf` — identical to
repo `deploy/mongod/` (verified by diff); job `infra-sync` applies changes + restarts every 10 min.

Per-instance effective config (identical shape, checked against v8.0 official docs): WiredTiger with explicit
`cache_size=100M` (default ~50% RAM), dbPath `/var/lib/mongodb-<name>`, `bindIp 0.0.0.0` (default loopback-only),
`authorization: enabled` (default off), file logging to `/var/log/mongodb/<name>.log` (default systemd stdout),
`logRotate: reopen` + `logAppend: true`, profiling off with slowOpThresholdMs=100 (both = defaults; slow ops
>100ms are still logged at info level). Data dirs are tiny (reservation 24M largest, rest ~0.5M each).

Logs: one file per instance (18–37MB each at 2026-12-03, geo.log largest) — non-default destination. Rotation is
non-default via `/etc/logrotate.d/mongodb-instances`: daily, rotate 7, compress, delaycompress, notifempty,
postrotate `pkill -USR1 -x mongod` (matches `logRotate: reopen`). Content format is the default single-line JSON.
No log gap found: default logLevel=info already logs errors and slow ops; profiler is deliberately off (would be
noisy). No config or code suggestions this stage.

Metrics: Prometheus job `mongodb` scrapes all 8 ports (labels db=geo|profile|rate|recommendation|reservation|
user|review|attractions, all up) and job `exporters` covers mongodb_exporter vps3:9216 (--collect-all,
--compatible-mode, exporter user). Job/backup logs: `journalctl -u infra-sync -u db-maintenance -u hotel-backup`
(see vps1/vps3 job nodes: hourly reservation index upkeep, daily mongodump to /mnt/backup/mongo, 7-day retention).

Weak spots: all 8 ports bound 0.0.0.0 — protection is per-user auth only, no network restriction or TLS;
no replication/backup redundancy beyond the daily dump; disk on vps3 at 68% (~4.3G free) — the 100M caches keep
memory headroom on this 1.65GB box, but log growth (geo.log 37M before rotation) is the main disk pressure;
`infra-sync` restarts an instance on every config change (brief outage by design).

### nginx

nginx (1.24.0-2ubuntu7.21, Ubuntu 24.04) on vps1 is the system's only public edge. Effective config = /etc/nginx/nginx.conf + sites-enabled/hotel (the only enabled site; conf.d/ is empty, sites-available/default not enabled, modules-enabled/ empty — no extra dynamic modules, only compiled-in ones like gzip/ssl/stub_status). Listeners: 0.0.0.0:80 default_server (hotel vhost) and loopback 127.0.0.1:8080 serving stub_status at /nginx_status with access_log off (feeds nginx-prometheus-exporter on :9113).

Routing is two lines. `location /` proxies everything to upstream hotel_frontend = 127.0.0.1:5000 (frontend; keepalive 32, http/1.1, proxy_read_timeout 30s, X-Forwarded-For set) — nginx does no path filtering, so all ten frontend routes arrive here. `location /partner/` proxies to 127.0.0.1:9300 with proxy_connect_timeout 2s, but no :9300 listener exists on vps1 (verified with ss on 2026-12-03), so that route is dead and should return 502; the intended target is likely the hotel-traffic service, which runs on mon, not vps1. A blackbox probe (http://vps1/partner/availability, mon /etc/prometheus/file_sd/probes.yml) exists for it.

Logs are already non-default and good: the vhost writes /var/log/nginx/hotel_access.log with a CUSTOM `hotel` format adding rt=$request_time, urt=$upstream_response_time, us=$upstream_status (default combined lacks all three), and /var/log/nginx/hotel_error.log at warn level (built-in default is error). The global /var/log/nginx/access.log and error.log stay 0 bytes because the vhost overrides them. Rotation: /etc/logrotate.d/nginx (daily, keep 14, compress, create 0640 www-data:adm, postrotate reloads). No high-value config log suggestion: the one gap (custom format omits $upstream_addr) is low-value with a single upstream, and the access log records full query strings — frontend sends credentials in URLs on 6 routes, so they appear unmasked in hotel_access.log (flagged in the frontend stage; masking would be a bigger config/code change, not a simple log toggle).

Metrics: Prometheus job=nginx scrapes vps1:9113 (nginx-prometheus-exporter over the stub_status endpoint); job=blackbox probes http://vps1/ (home), /hotels (search), /recommendations, /partner/availability and vps1:8500 tcp — the latter four plus home all hit this vhost. Weak spots: the dead /partner/ route (502s would show in hotel_error.log warn and in the partner-availability probe), and TLSv1/1.1 are still allowed in nginx.conf although no vhost uses TLS today.

### node-exporter

# node-exporter

**What it is.** prometheus-node-exporter v1.7.0-1ubuntu0.3 (Ubuntu 24.04 package), one process per host on all four servers (vps1, vps2, vps3, mon), exposing node (CPU, memory, disk, filesystem, network, etc.) metrics at `:9100/metrics`. It is the only way host-level health is observed in this system.

**Config.** Entirely default except three collector flags in `/etc/default/prometheus-node-exporter` (identical on all 4 hosts): `--collector.systemd`, `--collector.systemd.enable-restarts-metrics`, `--collector.processes`. The systemd collector is off by default in node_exporter 1.7, so this deliberately enables unit state/limits/restart-count metrics — useful for spotting flapping hotel@*, mongod@*, memcached@* units. No other config file, include, drop-in or override exists (verified: unit is the stock `/usr/lib/systemd/system/prometheus-node-exporter.service`, no `*.d` drop-ins, no other config paths on the box). Runs as user `prometheus`, `Restart=on-failure`.

**How it is consumed.** Prometheus (mon) job `node`, static targets `vps1:9100`, `vps2:9100`, `vps3:9100`, `localhost:9100` with `host`/`role` labels. All 4 targets verified `health=up`.

**Logs.** Default: Go stdlib log to stderr → journald (`journalctl -u prometheus-node-exporter`), info level, no file logs, no rotation config. Collector failures additionally appear as `collector_fail{...} 0/1` / `collector_failures` metrics on scrape. Nothing is non-default, so no log_source deviation to record and no config-log gap: like blackbox-exporter, its purpose is metrics, and the one thing that can go wrong here (a collector breaking) is visible both in the journal and as a metric.

**Quirks.** Listens on all interfaces (`*:9100`, verified via ss) — standard for a scrape target, no auth on the endpoint. The prometheus→listener `calls` edge is not expressible in the graph's type constraints (service→entry_point); the relationship is recorded on the listener node and on the L1 `svc:prometheus talks_to svc:node-exporter` edge instead.

### profile

profile is a Go gRPC service on vps2 (systemd hotel@profile, port 8081, metrics 9081). It has exactly one entry point: `GetProfiles(hotelIds, locale)`, called only by frontend (search and recommendation handlers in services/frontend/server.go). It returns hotel profiles (id, name, phone, description, address) — the `locale` field and the proto `Image` field are accepted but never used.

Flow: on each call it dedupes the hotel ids, does one memcached `GetMulti` against memcached@profile (vps2 :11212, key = hotel id, value = JSON Hotel). Every miss runs a goroutine that does a Mongo `FindOne` on profile-db.hotels (mongod@profile, vps3 :27018), appends the result and `Set`s it into memcached. At startup it seeds profile-db.hotels with 80 hotels (insert-if-empty, index on id) via obs.SeedOnce. It registers in Consul as srv-profile with a 5s gRPC check, and reports Jaeger spans (1% sampling) to the mon agent.

Storage is two-tier and both are static data: the hotels collection (only profile's table) and the cache. The cache `Set` has no TTL, is fire-and-forget, and on a Mongo failure the handler logs an error whose text is dropped (Msgf without %v), appends a nil hotel, and caches "null" — a permanent poisoned entry, and the gRPC call itself never returns an error. This is the main weak spot; a code-log suggestion (proposal #3) restores the error text and hotel id in the log.

Logs: stdout zerolog to journald (`journalctl -u hotel@profile`); level comes from LOG_LEVEL in /etc/hotel/profile.env (root-only, contents unverified). Note: tune.setLogLevel maps an *unset* LOG_LEVEL to ErrorLevel, so if the env file does not set it, info-level startup lines are suppressed. Metrics: Prometheus job `hotel` scrapes vps2:9081 (up=1 verified); useful series include grpc_server_requests_total (method=GetProfiles), grpc_server_request_duration_seconds, cache_requests_total (hit/miss/error), mongo_op_duration_seconds, requests_in_flight, app_panics_total.

Unverified: live /etc/hotel/config.json and profile.env values (root-only). The repo config.json lacks `ProfileIP`, so the Consul-registered address is unknown (flag `-consuladdr`/`-jaegeraddr` exist as overrides). Live addresses verified this stage: 3 established conns vps2→vps3:27018, frontend conn vps1→vps2:8081, listeners on :8081/:9081.

### prometheus

Prometheus 2.45.3+ds (Ubuntu package) on mon, systemd unit `prometheus.service` (user prometheus, Restart=on-abnormal, no journal overrides). It is the central time-series DB for the whole system: scrapes every service and writes ~25 alert rules to alertmanager (localhost:9093).

**Config (fully read, no hidden includes)**: `/etc/prometheus/prometheus.yml` (main), `/etc/prometheus/rules/alerts.yml` (only rule file), `/etc/prometheus/file_sd/probes.yml` (blackbox targets), `/etc/default/prometheus` (ARGS), unit file. No consoles/templates in use (README stubs only).

**Key settings (non-default)**: `scrape_interval 5s` and `evaluation_interval 5s` (default 15s); CLI flags `--storage.tsdb.retention.time=7d` (default 15d) and `--web.enable-lifecycle` (default off → unauthenticated POST /-/reload and /-/shutdown on *:9090, which listens on all interfaces with no auth — noted as a weak spot, not a log issue).

**Scrape topology (11 jobs, 40 targets, all health=up verified via /api/v1/targets)**: `node` (4 node-exporters), `hotel` (10 Go app /metrics on :908x), `consul` (vps1:8500 /v1/agent/metrics), `nginx` (vps1:9113), `memcached` (4 pseudo-targets relabeled through vps2:9150 /scrape?target=), `mongodb` (8 pseudo-targets through vps3:9216 /scrape?target=mongodb://localhost:PORT — credentials held by the exporter, none in this config), `blackbox` (5 file_sd probes on vps1 → localhost:9115 /probe), `traffic` (hotel-traffic :9300), `jaeger` (:8888), `exporters` (the three exporters' own metrics), `prometheus` (self :9090), `alertmanager` (:9093).

**Alerts**: 7 groups in rules/alerts.yml — hosts (TargetDown, memory, OOM, disk, CPU, clock skew), units (ServiceDown, ServiceRestarting — via node-exporter systemd collector), app (gRPC/HTTP error rates, p95 latency, error-log bursts, panics, in-flight, response size, leak/FD alerts), users (ProbeFailed incl. partner-availability, action failures), web (nginx connections vs 1536), datastores (mongo connections/scan rate/load, memcached evictions + hit ratio), monitoring (Alertmanager notifications failing).

**Logs**: only journald at info level — the default for 2.45 (`runtime.log_level` default info, docs verified); no file logs, no level override, nothing non-default. Scrape up/down transitions and scrape errors land there. No log suggestion: default level already covers the useful diagnostics; the only "gap" (lifecycle endpoint auth) is security, out of log scope.

**Data**: TSDB in `/var/lib/prometheus/metrics2` (blocks + WAL, 7d). Sibling dirs: `/var/lib/prometheus/alertmanager` (nflog/silences) and `/var/lib/prometheus/node-exporter` (apt/nvme/smartmon .prom files consumed by node-exporter on mon).

**Coverage of prometheus itself**: job=prometheus self-scrape (localhost:9090), plus `TargetDown` would fire if it died (it's its own target).

### rate

## rate (Go gRPC, vps2)

**What it does.** The rate service returns hotel room rate plans for a set of hotel ids and a date range. It exposes a single gRPC method, `Rate.GetRates` on port 8084 (metrics on 9084). Its only caller in the codebase is the **search** service, which calls `rateClient.GetRates` inside its `Nearby` handler (services/search/server.go:148) and returns the resulting hotel ids.

**Main flow (GetRates).** For each requested hotel id the handler first does a memcached **GetMulti** on key `rate:<hotelId>` (services/rate/server.go:111). Hotels already in the cache are decoded and returned. For each miss, a goroutine reads the **MongoDB** collection `rate-db.inventory` (a full-collection `Find` with `bson.D{}` — it does not filter by hotel id), appends the plans to the response, and asynchronously **Sets** the per-hotel JSON (newline-joined RatePlans) back into memcached with a 45-day TTL (cacheTTL, server.go:206). Results are sorted by `TotalRate` descending. So the cache is a per-hotel read-through in front of a small seeded Mongo collection (~27 seeded rate plans, see cmd/rate/db.go).

**What it stores / calls.**
- Store: MongoDB collection `rate-db.inventory` on **mongodb-rate** (live `10.97.0.164:27019`, vps3). Seeded at startup via `obs.SeedOnce` (index on `hotelId`).
- Cache: **memcached-rate** (live `10.97.0.232:11211`, vps2), key pattern `rate:<hotelId>`, TTL 45 days.
- External: Consul agent (`10.97.0.126:8500`, vps1) for registration + 5s gRPC health check; Jaeger agent (`10.97.0.215:6831/udp`, mon) for spans at 1% sampling.

**Settings & deps.** Config from `config.json` (HOTEL_CONFIG; keys RatePort, RateMongoAddress, RateMemcAddress, RateIP, consulAddress, jaegerAddress) and `rate.env` (LOG_LEVEL default info, GC 100, MEMC_TIMEOUT 2s, JAEGER_SAMPLE_RATIO 0.01, METRICS_PORT 9084). Libraries: gRPC v1.56.3, mongo-driver v1.12.2, gomemcache, consul/api v1.26.1, jaeger-client-go v2.30.0, zerolog v1.31.0, prometheus client_golang v1.17.0 (all declared in go.mod; running binary version unverified).

**Logs & metrics.** Logs go to stdout → journald: `journalctl -u hotel@rate`. Metrics: Prometheus job **`hotel`**, target `vps2:9084`, label `service=rate`. Key metrics: `grpc_server_requests_total{method="/rate.Rate/GetRates",code=OK|Internal}`, `grpc_server_request_duration_seconds`, `cache_requests_total{result=hit|miss|error}`, `mongo_op_duration_seconds`, `app_panics_total`.

**Weak spots.** (1) On a cache miss it reads the **entire** inventory collection per hotel (no hotelId filter) — fine while the seed set is small, but it grows with the data. (2) Both Mongo error branches in GetRates use `Msgf("Failed get rate data: ", err)` with no `%v`, so the actual error text is dropped from journald while the handler returns a partial/empty list — code-log suggestion #4 submitted to fix. (3) 45-day cache TTL means rate changes in Mongo are invisible for up to 45 days.

**Live-verified conns (vps2 `ss -tnp`):** vps2→vps3:27019 (mongo), 127.0.1.1:11211 (memcached-rate), `10.97.0.126(vps1)→vps2:8084` (search client), `vps2:9084` scraped by mon.

### recommendation

# recommendation

Go gRPC service on vps2 (systemd `hotel@recommendation`, port 8085 gRPC, 9085 metrics). One RPC: `Recommendation.GetRecommendations(Request{require, lat, lon}) -> Result{HotelIds}`. The only caller is the frontend: its `/recommendations` HTTP route calls it via a gRPC client resolved through consul (`srv-recommendation`); a live vps1→vps2:8085 connection and an up blackbox probe (`http://vps1/recommendations?require=rate...`) were verified.

Flow: `Server.Run` loads the whole hotel set once from MongoDB (`recommendation-db.recommendation`, 80 seeded hotels, `hotelId` index) into an in-memory map, registers itself in consul, and serves. Each request is answered purely from memory: `require=dis` → best by haversine distance (closer better, via go-geoindex), `rate` → highest `rate`, `price` → highest `price`; ties return all winners. An unknown `require` logs a warn and returns empty. There is no per-request database access, no cache, no queue — so a bad startup load makes the service return empty results forever while staying consul-healthy (this is the main weak spot; code-log suggestion #5 fixes the dropped error text in `loadRecommendations`).

Outgoing: MongoDB mongod@recommendation (vps3:27020, startup only — 3 established connections verified), consul agent (vps1:8500, register/deregister), Jaeger agent (mon:6831 UDP, per-request spans). No memcached use despite the shared `tune` memcache helpers.

Logs: zerolog to stdout → journald (`journalctl -u hotel@recommendation`), level set by `LOG_LEVEL` env (empty → ERROR in tune, default string info; live env file root-only, unverified). Metrics: Prometheus job `hotel` instance `vps2:9085` (up); `grpc_server_requests_total`/duration for `GetRecommendations` plus `mongo_op_duration_seconds`, `build_info`, `app_log_messages_total` from the shared `obs` package.

Unverified: live `/etc/hotel/config.json` + `recommendation.env` values (root-only); `RecommendIP` is absent from the repo config snapshot so the consul-registered IP is unknown; running binary version vs go.mod.

### reservation

# reservation

Go gRPC service on vps2 (hotel@reservation, port 8087, metrics 9087), binary /opt/hotel/current/bin/reservation. Two RPCs, both called only by the frontend (consul name srv-reservation): `MakeReservation` (checkout: book one hotel for a date range) and `CheckAvailability` (search: which of several hotels have enough rooms). No queues, scheduled jobs or commands of its own (the separate cmd/report job reads reservation data but is not part of this service).

## Main flows
- **MakeReservation** (server.go:93): walks the stay night by night. Per night it reads a reserved-rooms count from memcached (key `<hotelId>_<in>_<out>`); on miss it sums the `reservation` collection. Hotel capacity from memcached `<hotelId>_cap`, on miss from the `number` collection. If any night would exceed capacity it returns an empty hotel list (business counter `no_rooms`) without inserting. Otherwise it writes the per-night counts back to memcached (only after all nights pass) and inserts one `reservation` doc per night (counter `booked`).
- **CheckAvailability** (server.go:224): GetMulti of `<hotelId>_cap` keys, fills misses from `number`; then per hotel×night a memcached GetMulti of counts and, for misses, concurrent goroutines reading `reservation`. Returns hotels with enough rooms.
- **Startup** (cmd/reservation/db.go): connects to mongo, idempotently seeds `reservation` (1 doc) and `number` (80 docs, hotels 1-80, 200/250/300 rooms), creates indexes `{hotelId,inDate,outDate}` and `{hotelId}` via obs.SeedOnce. Indexes are also re-ensured by the vps3 db-maintenance job.

## Storage & external calls
- **MongoDB** reservation-db on vps3:27021 — `reservation` (per-night reserved rooms: hotelId, customerName, inDate, outDate, number) and `number` (per-hotel total rooms).
- **Memcached** memcached@reserve on vps2:11213 — per-night counts and capacities. **No TTL on any key**, so they go stale if the DB or number collection changes.
- **Consul** vps1:8500 (register/deregister), **Jaeger** mon:6831/udp (spans; CheckAvailability has explicit spans, MakeReservation only the otgrpc interceptor).

## Logs & metrics
- Logs: zerolog to stdout → `journalctl -u hotel@reservation`; level from LOG_LEVEL in /etc/hotel/reservation.env (root-only, unverified).
- Metrics: Prometheus job `hotel`, target vps2:9087 (verified up); `grpc_server_requests_total/duration`, `cache_requests_total`, `mongo_op_duration_seconds`, `hotel_business_events_total{make_reservation,booked|no_rooms}`, `app_panics_total`, `requests_in_flight`, `build_info`.

## Weak spots (evidence in code)
1. **Panics are the error path, and root cause is dropped.** Handlers `log.Panic()` on memc/mongo failures; obs.ServerInterceptor recovers and returns `codes.Internal` (Internal codes are visible in Prometheus), but several sites log `Msgf("Failed get reservation data: ", err)` with **no %v**, so a dead DB looks like unexplained Internal errors with no root cause in journald. Code suggestion #6 (add %v at 3 sites) is saved.
2. **Shadowed error vars**: after `curr, err := ...Find(...)`, `curr.All(context.TODO(), ...)` returns a new unchecked error; the `if err != nil` after `All` re-tests the stale Find error (server.go:136-143, 271-282, 369-376). A failed `All` is skipped; a successful empty Find can be treated as an error.
3. **Stale memcached**: no TTL; CheckAvailability's miss branch only rewrites keys that hit (loop-var shadowing, server.go:357-399), so some nights may serve stale counts.
4. **Config addresses unverified live**: config.json and reservation.env are root-only, so ReserveMongoAddress/ReserveMemcAddress/ReserveIP live values are unverified; targets verified via established connections and local config files instead.

### review

# review (vps2, gRPC :8088, metrics :9088)

Go gRPC service exposing exactly one RPC, `GetReviews` (hotelId -> list of ReviewComm). It serves hotel
reviews with a memcached cache in front of MongoDB: on each call it does memc `Get(hotelId)`; on miss it
runs `Find({hotelId})` on `review-db.reviews` (mongod@review, vps3:27023), marshals the result to JSON and
caches it under key `<hotelId>` **with no TTL**, so a value cached once stays forever. There is no
write path for reviews in code; the only writes are the startup seed of 6 sample docs (when the
collection is empty) plus the `hotelId` index, both in `cmd/review/db.go` via `obs.SeedOnce`.

The single flow: frontend's `/review` HTTP handler (requires username/password query params checked via
the user service, then hotelId) calls `GetReviews` over gRPC using the consul-resolved name
`srv-review`. All requests pass the shared `obs.ServerInterceptor` (metrics, panic recovery ->
`codes.Internal`, failure logging). The service registers in consul at startup (gRPC check 5s/2s) and
deregisters on exit; tracing goes to the jaeger agent (1% sampling by default, env `JAEGER_SAMPLE_RATIO`
overridable); the memcached client gets its timeout from env `MEMC_TIMEOUT` (default 2s) via the shared
`tune` package.

Config: `/etc/hotel/config.json` keys `ReviewPort`, `ReviewMongoAddress`, `ReviewMemcAddress`, `ReviewIP`,
`consulAddress`, `jaegerAddress` plus `/etc/hotel/review.env` (LOG_LEVEL, GC, MEMC_TIMEOUT). The live
config files are root-only; repo-snapshot values are docker-style (`mongodb-review:27017`,
`memcached-review:11211`) while the live, `ss`-verified endpoints are vps3:27023 and 127.0.0.1:11214
(memcached@review, -m 64). `ReviewIP` presence in the live file is unverified.

Logs/metrics: all app logs go to journald (`journalctl -u hotel@review`, zerolog JSON, default info
level). Metrics on `:9088/metrics`, Prometheus job `hotel`, instance vps2:9088, label service=review:
`grpc_server_requests_total`/`grpc_server_request_duration_seconds` (method `/review.Review/GetReviews`),
`cache_requests_total{result=hit|miss}`, `app_log_messages_total`, `app_panics_total`,
`build_info` (commit 5f94344).

Weak spots (verified in code): (1) both Mongo error logs in GetReviews use `Msgf` without `%v`, so the
error text is dropped (code-log suggestion #7 saved); (2) after a Mongo failure the empty list is still
marshalled and cached under the hotel key with no TTL, so the service can silently serve "No Reviews"
permanently with no useful log line and no error metric; (3) a corrupted cached value makes the handler
`log.Panic()` (recovered to `codes.Internal` by the interceptor).

### search

# search

Go gRPC service on **vps1** (unit `hotel@search`, binary `/opt/hotel/current/bin/search`, gRPC **:8082**, metrics **:9082**). It is a thin pass-through aggregator on the hotel-search path: it holds no data of its own (no Mongo, no memcache, no queue — verified by reading the whole service). It exposes a single RPC `Nearby` (`/search.Search/Nearby`; the `City` RPC is still a commented-out TODO in `services/search/proto/search.proto`).

**Main flow.** The only caller is the frontend `/hotels` handler (`services/frontend/server.go:238`), which sends lat/lon + inDate/outDate. `Server.Nearby` (`services/search/server.go:128`) first calls **geo** `Nearby` (consul name `srv-geo`, vps2:8083) to get nearby hotel IDs, then calls **rate** `GetRates` (consul name `srv-rate`, vps2:8084) with those IDs and the dates, and returns the hotel IDs that have rate plans. A ranking algorithm (distance/price/reviews) is a TODO — hotels are currently returned in rate-plan order. Both downstream calls are blocking and on the request path; if either fails the RPC returns the error to the frontend (surfacing as HTTP 500 on `/hotels`). Live-verified: ESTAB vps1→vps2:8083/8084, and Prometheus shows OK + Unavailable + Canceled codes on the Nearby and its client calls.

**Cross-cutting.** Standard shared plumbing: `obs` interceptor (panic recovery → Internal, per-method gRPC metrics, "request failed" error log), consul registration as `srv-search` (5 s gRPC check) which also resolves srv-geo/srv-rate, jaeger tracing at 1% default sampling (`JAEGER_SAMPLE_RATIO`), and `/metrics` on :9082 via `obs.Init("search")`.

**Logs & metrics.** Logs go to stdout → journald, unit `hotel@search` (zerolog; level via `LOG_LEVEL` env, default info — so per-request Trace lines are hidden unless LOG_LEVEL=trace). Metrics: Prometheus **job `hotel`, instance vps1:9082**, service=search — `grpc_server_requests_total`/duration (Nearby + Health/Check), `grpc_client_requests_total`/duration (`/geo.Geo/Nearby`, `/rate.Rate/GetRates`), `requests_in_flight`, `app_log_messages_total`, `build_info`.

**Weak spot.** On a Nearby failure the only log line is the interceptor's bare "request failed" (method + code) — it cannot say whether geo or rate failed. Code-log suggestion #9 adds two lines naming the failed downstream plus its gRPC status code.

**Unverified:** live values of `/etc/hotel/config.json` and `/etc/hotel/search.env` (root-only) — repo snapshot used (`SearchPort=8082`, `SearchIP` absent, `KnativeDomainName` empty, `consulAddress=consul:8500`, `jaegerAddress=jaeger:6831`); running binary commit seen in metrics as 5f94344 / 7165fb8.

### user

# user

**What it does.** The user service (vps2, gRPC :8086, metrics :9086, registered in consul as `srv-user`) is the system's login/auth provider. It exposes exactly one RPC, `CheckUser` (`/user.User/CheckUser`): it sha256-hashes the supplied password and compares it to a stored hash, returning `Result{correct bool}`. Passwords are stored only as sha256 hex (never logged; the password itself is masked at the call site).

**Main flow.** Work arrives only via the frontend: its `userCli()` dials `srv-user` lazily over consul (services/frontend/server.go:175), and six HTTP handlers call `CheckUser` first — `/user` (login, :591), `/review` (:363), `/restaurants` (:420), `/museums` (:477), `/cinema` (near :540), and the reservation-adjacent handler at :671. The request passes through the obs interceptor chain (tracing via otgrpc first, then metrics/panic→Internal) into `Server.CheckUser` (services/user/server.go:90).

**Storage (the key quirk).** The service keeps users in an **in-memory** `map[username]hash` loaded **once at startup** by `loadUsers` (server.go:109) from `user-db.user` (mongod@user, vps3 :27022; 501 seeded docs `Cornell_0..500`, username index). There is **no memcached, no queue, no runtime Mongo query** on the CheckUser path — every login is a pure map lookup. Consequence: a Mongo read failure at startup leaves a partial/empty user map and silently breaks logins until restart, and any change to user-db requires a restart to take effect.

**Calls.** Outgoing: MongoDB user-db at startup only (seed + load, live ESTAB vps2→vps3:27022 verified); consul :8500 (Register/Deregister srv-user, gRPC health check 5s); jaeger agent UDP 6831 (spans, 1% default sampling). No payment/mail/data-feed/login-provider calls — auth is fully internal.

**Settings.** `/etc/hotel/config.json` (UserPort, UserIP, UserMongoAddress, consulAddress, jaegerAddress; live values root-only, unverified) + `/etc/hotel/user.env` (HOTEL_CONFIG, METRICS_PORT=9086 observed, LOG_LEVEL, GC) + CLI flags `-jaegeraddr`/`-consuladdr` (defaults from config). Repo snapshot: UserPort=8086, UserMongoAddress=mongodb-user:27017 (line 24-25).

**Dependencies (go.mod):** grpc v1.56.3, mongo-driver v1.12.2, consul/api v1.26.1, jaeger-client v2.30.0+incompatible, grpc-opentracing, zerolog v1.31.0, prometheus/client_golang v1.17.0, google/uuid v1.4.0.

**Logs & metrics.** zerolog→stdout→journald (`journalctl -u hotel@user`); startup + Trace-level CheckUser lines. **Known gap (code-log suggestion #10 saved, Jev 0.11/0.1):** `loadUsers` logs both error branches with `Msgf("Failed get users data: ", err)` — no `%v` — so the Mongo error text is discarded; the second branch re-checks the stale `Find` error while `curr.All`'s own return value is dropped entirely. Given the in-memory design, this hides the exact failure that would break all logins. Metrics: Prometheus `job=hotel service=user instance=vps2:9086`; `grpc_server_request_duration_seconds{method=/user.User/CheckUser}` and `Health/Check`, `app_log_messages_total`, go_* runtime; ALERTS rules `TargetDown` and `LeakSuspected` attach to this instance.

### vpsmon

# vpsmon

VPS Monitor's memory agent + dashboard + MCP server (vpsmon 0.1.0, Python 3.12, FastAPI/uvicorn, litellm 1.108.4, mcp 2.3.0), running as `vpsmon.service` (user vpsmon) on **mon**, loopback-only port 127.0.0.1:8080. It is the system that maps this deployment into the knowledge graph and runs the Monitoring Agent investigations.

**What it does.** Single process with three faces on :8080: `/api/*` (dashboard API: setup, auth, graph, summaries, log-suggestions, change runs, investigations, MCP tokens), `/mcp` (MCP server, bearer-token auth, 409 until setup done), and the React SPA at `/`. Internally: a memory agent (staged builds, code-copy watcher on new commits, stage tools), an investigation runner (intake → playbooks/log analysis, max_parallel=1), and a writeflow that gates config/code change suggestions through the Jev safety API (api.typesafe.ai, thresholds in config) before they can be applied.

**Config.** One file, no includes: `/etc/vpsmon/config.yaml` (1644 B, edited via dashboard). access_mode=read_only; 4 VPSes (vps1/vps2/vps3/mon, ssh user monitor); codebase_path /srv/hotel; prometheus_url http://10.97.0.215:9090; LLM via LiteLLM to OpenRouter (openai/qwen/qwen3.8-27b, no fallbacks); Jev enabled; server 127.0.0.1:8080. Secrets are NOT in the yaml — encrypted in `/var/lib/vpsmon/secrets.enc` with `/etc/vpsmon/master.key`.

**Data.** `/var/lib/vpsmon`: `vpsmon.db` (SQLite: graph, runs, investigations, users, suggestions, changes), `memory/` (summaries + system.md), `patches/` (suggested code-log patches), `repo/` (private git copy of the mapped codebase, commit snapshots), `known_hosts`. Unit hardening: ProtectSystem=strict, only /etc/vpsmon and /var/lib/vpsmon writable, UMask=0077; bubblewrap sandbox for run_script (self-tested at startup).

**Inbound.** Alertmanager's default receiver posts every alert to `POST /api/alertmanager` (token file /etc/prometheus/vpsmon-alert-token) — vpsmon is the alert intake for the whole system.

**Outbound.** Read-only SSH to all 4 VPSes, Prometheus API, LLM (OpenRouter), Jev (typesafe.ai). The bubblewrap sandbox needs namespaces; ProtectKernelTunables is deliberately off.

**Logs.** All default: uvicorn log_level=info (its default), `logging.basicConfig(level=INFO)` in cli.py, no unit output override, no file logs → journald, `journalctl -u vpsmon`. App-level logs: unhandled API errors (log.exception), sandbox self-test failure, interrupted-change warnings. No non-default log settings, so no config-log suggestion.

**Metrics.** None: no `/metrics` route in the app and no Prometheus job targets vpsmon (checked all 40 active targets) — its health is only visible via `systemctl is-active vpsmon` (node-exporter systemd collector).

**Weak spots.** (1) No self-metrics/scrape target. (2) SPA catch-all serves index.html for any non-`/api` path, so an accidental scrape of e.g. `/metrics` would return HTML 200, not a 404. (3) All LLM traffic goes to a single OpenRouter model with allow_fallbacks=false — a provider outage stalls memory builds and investigations (only visible in journald). (4) secrets.enc + master.key are vpsmon-owned 0600 files; the unit runs as vpsmon, so no cross-user risk observed.


## Level 1 system map

# System map (Level 1)

## Hosts
### mon `host:mon`
- apps_run_as: systemd (prometheus, alertmanager, jaeger, blackbox, node exporter, hotel-traffic, vpsmon); disk: 11G (40% used); ip: 10.97.0.215; os: Ubuntu 24.04.5 LTS; ram: ~1.9 GB; cpu: 4; role: monitoring (Prometheus/Alertmanager), tracing (Jaeger), traffic generator, vpsmon; timezone: UTC
- process **alertmanager** `proc:alertmanager` (process) → part of alertmanager: command: prometheus-alertmanager; ports: 9093; unit: alertmanager.service
- process **blackbox-exporter** `proc:blackbox` (process) → part of blackbox-exporter: command: /usr/bin/prometheus-blackbox-exporter --config.file /etc/prometheus/blackbox.yml (pid 744, user prometheus; unit prometheus-blackbox-exporter.service, NOT blackbox-exporter.service as L1 earlier said); ports: 9115; stderr: journal (StandardError=inherit); stdout: journal (StandardOutput=jou…
- process **hotel-traffic** `proc:hotel-traffic` (process) → part of hotel-traffic: command: python3 /opt/hotel-traffic/hotel-traffic.py (HOTEL_URL=http://vps1, TRAFFIC_RPS=15, METRICS_PORT=9300); ports: 9300; unit: hotel-traffic.service; user: traffic
- process **jaeger** `proc:jaeger` (process) → part of jaeger: command: jaeger --config /etc/jaeger/config.yaml; config: /etc/jaeger/config.yaml (single file, no includes); logs: journalctl -u jaeger; memory_limit: MemoryMax=400M; ports: 4317 (OTLP gRPC), 4318 (OTLP HTTP), 6831/udp (jaeger thrift compact), 16685 (query gRPC default), 16686 (query HTTP/UI), 1313…
- process **node-exporter @ mon** `proc:node-exporter-mon` (process) → part of node-exporter: command: prometheus-node-exporter --collector.systemd ...; port: 9100
- process **prometheus** `proc:prometheus` (process) → part of prometheus: command: prometheus --storage.tsdb.retention.time=7d --web.enable-lifecycle; ports: 9090; unit: prometheus.service
- process **vpsmon** `proc:vpsmon` (process) → part of vpsmon: command: /opt/vpsmon/venv/bin/vpsmon serve (VPSMON_ETC=/etc/vpsmon, VPSMON_DATA=/var/lib/vpsmon); corrected: 2026-12-03: only binds 127.0.0.1:8080 (ss -tlnp). 8888/13133 belong to jaeger pid 738, per /etc/jaeger/config.yaml. Earlier claim of 8888+13133 for vpsmon was wrong.; ports: 8080 (loopback); …

### vps1 `host:vps1`
- apps_run_as: systemd units (hotel@%i, nginx, consul); no docker (sudo needs password; docker not used); disk: 4.8G (55% used); ip: 10.97.0.126; os: Ubuntu 24.04.5 LTS; ram: ~0.9 GB; cpu: 2; role: edge: nginx + consul + frontend + search; timezone: UTC
- process **consul** `proc:consul` (process) → part of consul: command: consul agent -config-dir=/etc/consul.d; ports: 8500, 8503, 8300-8302, 8600; unit: consul.service
- process **frontend (hotel@frontend)** `proc:frontend` (process) → part of frontend: command: /opt/hotel/current/bin/frontend; env: HOTEL_CONFIG=/etc/hotel/config.json; /etc/hotel/frontend.env; port: 5000 HTTP, 9080 metrics; restart: on-failure RestartSec=3; user: hotel; workdir: /opt/hotel/current
- process **nginx** `proc:nginx` (process) → part of nginx: command: nginx (sites-enabled/hotel + 127.0.0.1:8080 stub_status); ports: 80, 8080 (loopback); unit: nginx.service
- process **nginx-prometheus-exporter** `proc:nginx-exporter` (process) → part of nginx: command: nginx-prometheus-exporter --nginx.scrape-uri=http://127.0.0.1:8080/nginx_status --web.listen-address=:9113; port: 9113
- process **node-exporter @ vps1** `proc:node-exporter-vps1` (process) → part of node-exporter: command: prometheus-node-exporter --collector.systemd --collector.systemd.enable-restarts-metrics --collector.processes; port: 9100
- process **search (hotel@search)** `proc:search` (process) → part of search: command: /opt/hotel/current/bin/search; env: HOTEL_CONFIG=/etc/hotel/config.json; /etc/hotel/search.env; port: 8082 gRPC, 9082 metrics; restart: on-failure RestartSec=3; user: hotel; workdir: /opt/hotel/current

### vps2 `host:vps2`
- apps_run_as: systemd units (hotel@%i, memcached@%i, exporters); disk: 4.8G (50% used); ip: 10.97.0.232; os: Ubuntu 24.04.5 LTS; ram: ~1.4 GB; cpu: 2; role: Go gRPC data services (geo, profile, rate, review, attractions, recommendation, reservation, user) + memcached; timezone: UTC
- process **attractions (hotel@attractions)** `proc:attractions` (process) → part of attractions: command: /opt/hotel/current/bin/attractions; env: HOTEL_CONFIG=/etc/hotel/config.json; /etc/hotel/attractions.env; port: 8089 gRPC, 9089 metrics; restart: on-failure RestartSec=3; user: hotel; workdir: /opt/hotel/current
- process **geo (hotel@geo)** `proc:geo` (process) → part of geo: command: /opt/hotel/current/bin/geo; env: HOTEL_CONFIG=/etc/hotel/config.json; /etc/hotel/geo.env; port: 8083 gRPC, 9083 metrics; restart: on-failure RestartSec=3; user: hotel; workdir: /opt/hotel/current
- process **memcached_exporter** `proc:memcached-exporter` (process) → part of memcached (4 instances): command: memcached_exporter --memcached.address= --web.listen-address=:9150 (empty address - scrape target instance, unverified); port: 9150
- process **memcached@profile** `proc:memcached-profile` (process) → part of memcached (4 instances): command: memcached -p 11212 ... (from /etc/memcached-profile.conf); port: 11212; unit: memcached@profile
- process **memcached@rate** `proc:memcached-rate` (process) → part of memcached (4 instances): command: memcached -p 11211 ... (from /etc/memcached-rate.conf); port: 11211; unit: memcached@rate
- process **memcached@reserve** `proc:memcached-reserve` (process) → part of memcached (4 instances): command: memcached -p 11213 ... (from /etc/memcached-reserve.conf); port: 11213; unit: memcached@reserve
- process **memcached@review** `proc:memcached-review` (process) → part of memcached (4 instances): command: memcached -p 11214 ... (from /etc/memcached-review.conf, -m 64); port: 11214; unit: memcached@review
- process **node-exporter @ vps2** `proc:node-exporter-vps2` (process) → part of node-exporter: command: prometheus-node-exporter --collector.systemd ...; port: 9100
- process **profile (hotel@profile)** `proc:profile` (process) → part of profile: command: /opt/hotel/current/bin/profile; env: HOTEL_CONFIG=/etc/hotel/config.json; /etc/hotel/profile.env; port: 8081 gRPC, 9081 metrics; restart: on-failure RestartSec=3; user: hotel; workdir: /opt/hotel/current
- process **rate (hotel@rate)** `proc:rate` (process) → part of rate: command: /opt/hotel/current/bin/rate; env: HOTEL_CONFIG=/etc/hotel/config.json; /etc/hotel/rate.env; port: 8084 gRPC, 9084 metrics; restart: on-failure RestartSec=3; user: hotel; workdir: /opt/hotel/current
- process **recommendation (hotel@recommendation)** `proc:recommendation` (process) → part of recommendation: command: /opt/hotel/current/bin/recommendation; env: HOTEL_CONFIG=/etc/hotel/config.json; /etc/hotel/recommendation.env; port: 8085 gRPC, 9085 metrics; restart: on-failure RestartSec=3; user: hotel; workdir: /opt/hotel/current
- process **reservation (hotel@reservation)** `proc:reservation` (process) → part of reservation: command: /opt/hotel/current/bin/reservation; env: HOTEL_CONFIG=/etc/hotel/config.json; /etc/hotel/reservation.env; port: 8087 gRPC, 9087 metrics; restart: on-failure RestartSec=3; user: hotel; workdir: /opt/hotel/current
- process **review (hotel@review)** `proc:review` (process) → part of review: command: /opt/hotel/current/bin/review; env: HOTEL_CONFIG=/etc/hotel/config.json; /etc/hotel/review.env; port: 8088 gRPC, 9088 metrics; restart: on-failure RestartSec=3; user: hotel; workdir: /opt/hotel/current
- process **user (hotel@user)** `proc:user` (process) → part of user: command: /opt/hotel/current/bin/user; env: HOTEL_CONFIG=/etc/hotel/config.json; /etc/hotel/user.env; port: 8086 gRPC, 9086 metrics; restart: on-failure RestartSec=3; user: hotel; workdir: /opt/hotel/current
- job **hotel-report (occupancy report)** `job:hotel-report`: code_folder: cmd/report; command: /opt/hotel/current/bin/report; config: /etc/hotel/report.json (root/hotel only - contents unreadable to monitor user); env: REPORT_DIR=/var/lib/hotel-report, REPORT_BATCH_SIZE=10000, HOTEL_CONFIG=/etc/hotel/report.json; handler: reads reservations from reservation-d…

### vps3 `host:vps3`
- apps_run_as: systemd (mongod@%i template, exporters, timers); disk: 6.8G (68% used); ip: 10.97.0.164; os: Ubuntu 24.04.5 LTS; ram: ~1.65 GB; cpu: 2; role: data host: 8 MongoDB instances + backup/maintenance jobs; timezone: UTC
- process **mongod@attractions** `proc:mongod-attractions` (process) → part of mongodb (8 instances): command: mongod --config /etc/mongod-attractions.conf; port: 27024; unit: mongod@attractions
- process **mongod@geo** `proc:mongod-geo` (process) → part of mongodb (8 instances): command: mongod --config /etc/mongod-geo.conf; port: 27017; unit: mongod@geo
- process **mongod@profile** `proc:mongod-profile` (process) → part of mongodb (8 instances): command: mongod --config /etc/mongod-profile.conf; port: 27018; unit: mongod@profile
- process **mongod@rate** `proc:mongod-rate` (process) → part of mongodb (8 instances): command: mongod --config /etc/mongod-rate.conf; port: 27019; unit: mongod@rate
- process **mongod@recommendation** `proc:mongod-recommendation` (process) → part of mongodb (8 instances): command: mongod --config /etc/mongod-recommendation.conf; port: 27020; unit: mongod@recommendation
- process **mongod@reservation** `proc:mongod-reservation` (process) → part of mongodb (8 instances): command: mongod --config /etc/mongod-reservation.conf; port: 27021; unit: mongod@reservation
- process **mongod@review** `proc:mongod-review` (process) → part of mongodb (8 instances): command: mongod --config /etc/mongod-review.conf; port: 27023; unit: mongod@review
- process **mongod@user** `proc:mongod-user` (process) → part of mongodb (8 instances): command: mongod --config /etc/mongod-user.conf; port: 27022; unit: mongod@user
- process **mongodb_exporter** `proc:mongodb-exporter` (process) → part of mongodb (8 instances): command: mongodb_exporter --mongodb.uri=mongodb://exporter:***@localhost:27017..27024/admin --web.listen-address=:9216 --collect-all --compatible-mode; port: 9216
- process **node-exporter @ vps3** `proc:node-exporter-vps3` (process) → part of node-exporter: command: prometheus-node-exporter --collector.systemd ...; port: 9100
- job **db-maintenance (reservation-db upkeep)** `job:db-maintenance`: code_folder: deploy/db (db-maintenance.sh + maintenance.js); command: bash /usr/local/sbin path - sources /etc/hotel-infra/maint.env then mongosh $MAINT_URI --file /etc/hotel-infra/db/maintenance.js; handler: ensures indexes on reservation-db (reservation{hotelId,inDate,outDate}, number{hotelId}) an…
- job **hotel-backup (mongodump)** `job:hotel-backup`: code_folder: none (script /usr/local/sbin/hotel-backup); command: /usr/local/sbin/hotel-backup (mongodump all 8 instances ports 27017-27024 as user 'backup' to /mnt/backup/mongo/<ts>, keeps 7 days; fails fast if /mnt/backup not mounted); log: journalctl -u hotel-backup; schedule: OnCalendar=*-*-* *:…
- job **infra-sync (config apply)** `job:infra-sync`: code_folder: deploy (infra-sync.sh + mongod/*.conf); command: /bin/bash /etc/hotel-infra/infra-sync.sh; handler: copies changed /etc/hotel-infra/mongod/*.conf to /etc/mongod-<name>.conf and restarts mongod@<name>; applies other managed config; log: journalctl -u infra-sync; schedule: OnCalendar=*:0/…

## Services
### attractions `svc:attractions` (backend)
Go gRPC attractions service (port 8089): NearbyRest/NearbyMus/NearbyCinema - nearest 5 within 10 km via in-memory geo indices built from mongodb-attractions:27024 (db attractions-db)
- code_folder: cmd/attractions, services/attractions, obs, registry, tracing, tune, tls; config: /etc/hotel/config.json (repo snapshot: AttractionsPort=8089, AttractionsMongoAddress=mongodb-attractions:27017), /etc/hotel/attractions.env (root-only, unverified); deploy_path /opt/hotel/current/bin/attra…
- runs as: attractions (hotel@attractions)
- talks to **consul** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-attractions)
- talks to **mongodb (8 instances)** (action: read; how: mongodb; port: 27024; waits_for_answer: true; evidence: established conn vps2:42630->vps3:27024; AttractionsMongoAddress; attractions-db.hotels)
- called by **frontend** (action: call; how: grpc; port: 8089; waits_for_answer: true; evidence: services/frontend/server.go initAttractionsClient("srv-attractions"))
- called by **prometheus** (how: http scrape /metrics; port: 9089; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9089 label service=attractions)

### frontend `svc:frontend` (backend)
Go HTTP front-end (vps1, port 5000) behind nginx: the only service users hit; fans out gRPC to all backends via consul name resolution; no DB/cache of its own.
- code_folder: cmd/frontend, services/frontend; config: /etc/hotel/config.json (repo snapshot: FrontendPort=5000, consulAddress, jaegerAddress, KnativeDomainName empty, no FrontendIP key; live file root-only - values unverified), /etc/hotel/frontend.env (secret, unverified); deploy_path: /opt/hotel/cu…
- runs as: frontend (hotel@frontend)
- talks to **attractions** (action: call; how: grpc; port: 8089; waits_for_answer: true; evidence: services/frontend/server.go initAttractionsClient("srv-attractions"))
- talks to **consul** (how: gRPC name resolution via consul (frontend is NOT in the catalog; it resolves backends but is reached by IP via nginx); waits_for_answer: true; evidence: frontend/server.go dials srv-search etc. (consul names); frontend absent from consul catalog)
- talks to **profile** (action: call; how: grpc; port: 8081; waits_for_answer: true; evidence: services/frontend/server.go initProfileClient("srv-profile"))
- talks to **recommendation** (action: call; how: grpc; port: 8085; waits_for_answer: true; evidence: services/frontend/server.go initRecommendationClient("srv-recommendation"))
- talks to **reservation** (action: call; how: grpc; port: 8087; waits_for_answer: true; evidence: services/frontend/server.go initReservation("srv-reservation"))
- talks to **review** (action: call; how: grpc; port: 8088; waits_for_answer: true; evidence: services/frontend/server.go initReviewClient("srv-review"))
- talks to **search** (action: call; how: grpc; port: 8082; waits_for_answer: true; evidence: services/frontend/server.go initSearchClient("srv-search"))
- talks to **user** (action: call; how: grpc; port: 8086; waits_for_answer: true; evidence: services/frontend/server.go:175 getGprcConn("srv-user") (dialed lazily))
- called by **nginx** (action: call; how: http; port: 5000; waits_for_answer: true; evidence: nginx sites-enabled/hotel: upstream hotel_frontend server 127.0.0.1:5000)
- called by **prometheus** (how: http scrape /metrics; port: 9080; waits_for_answer: true; evidence: prometheus.yml job hotel target vps1:9080 label service=frontend)

### geo `svc:geo` (backend)
Go gRPC geo service (vps2, :8083): serves hotel IDs near a lat/lon from an in-memory clustering index built at startup from mongodb-geo (geo-db.geo). Called by the search service.
- code_folder: cmd/geo, services/geo; language: Go (go.mod 1.18; binary /opt/hotel/current/bin/geo); grpc_port: 8083; metrics: 9083 /metrics (obs.Init, METRICS_PORT=9083); registers_in_consul: srv-geo (gRPC health check 5s, deregister 30m); traces_to: jaeger UDP 6831 (probabilistic 1%, env JAEGER_SAMP…
- runs as: geo (hotel@geo)
- talks to **consul** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-geo)
- talks to **jaeger** (evidence: tracing.Init('geo', jaeger:6831); UDP conns vps2 -> 10.97.0.215:6831 observed; how: UDP 6831 (jaeger agent thrift); waits_for_answer: false)
- talks to **mongodb (8 instances)** (action: read; how: mongodb; port: 27017; waits_for_answer: true; evidence: established conn vps2:34098->vps3:27017; config GeoMongoAddress; geo reads geo db)
- called by **prometheus** (how: http scrape /metrics; port: 9083; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9083 label service=geo)
- called by **search** (action: call; how: grpc; port: 8083; waits_for_answer: true; evidence: services/search/server.go:69 initGeoClient("srv-geo"))

### profile `svc:profile` (backend)
Go gRPC profile service (port 8081); hotel profiles cached in memcached, backed by mongodb-profile.
- code_folder: cmd/profile, services/profile; config: /etc/hotel/config.json (ProfilePort=8081, ProfileMongoAddress, ProfileMemcAddress; live values root-only), /etc/hotel/profile.env (LOG_LEVEL, METRICS_PORT, MEMC_TIMEOUT, GC, JAEGER_SAMPLE_RATIO; contents unverified); consul_registration: srv-profil…
- runs as: profile (hotel@profile)
- talks to **consul** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-profile)
- talks to **memcached (4 instances)** (action: read; how: memcached; port: 11212; waits_for_answer: true; evidence: established conns to 127.0.0.1:11212 on vps2; ProfileMemcAddress)
- talks to **mongodb (8 instances)** (action: read; how: mongodb; port: 27018; waits_for_answer: true; evidence: established conn vps2:47120->vps3:27018; ProfileMongoAddress; profile-db.hotels)
- called by **frontend** (action: call; how: grpc; port: 8081; waits_for_answer: true; evidence: services/frontend/server.go initProfileClient("srv-profile"))
- called by **prometheus** (how: http scrape /metrics; port: 9081; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9081 label service=profile)

### rate `svc:rate` (backend)
Go gRPC rate service (:8084, metrics :9084): GetRates returns per-hotel rate plans; memcached-rate (rate:<hotelId>, TTL 45d) caches results in front of mongodb-rate (rate-db.inventory). Called only by search.
- code_folder: cmd/rate, services/rate; config: /etc/hotel/config.json (RatePort=8084, RateMongoAddress=mongodb-rate:27017 docker name, RateMemcAddress=memcached-rate:11211), /etc/hotel/rate.env (LOG_LEVEL, METRICS_PORT, GC, MEMC_TIMEOUT, JAEGER_SAMPLE_RATIO - live values root-only unverified); deploy…
- runs as: rate (hotel@rate)
- talks to **consul** (how: http (agent API :8500); port: 8500; waits_for_answer: true)
- talks to **jaeger** (how: udp (jaeger thrift compact); port: 6831; waits_for_answer: false)
- talks to **memcached (4 instances)** (how: memcached; port: 11211; waits_for_answer: true)
- talks to **mongodb (8 instances)** (how: database; port: 27019; waits_for_answer: true)
- called by **prometheus** (how: http scrape /metrics; port: 9084; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9084 label service=rate)
- called by **search** (action: call; how: grpc; port: 8084; waits_for_answer: true; evidence: services/search/server.go:72 initRateClient("srv-rate"))

### recommendation `svc:recommendation` (backend)
Go gRPC recommendation service (port 8085); ranks hotels by distance/rating/price from an in-memory map loaded once from mongodb-recommendation (vps3:27020).
- code_folder: cmd/recommendation, services/recommendation; config: /etc/hotel/config.json (RecommendPort=8085, RecommendMongoAddress=mongodb-recommendation:27017 per repo snapshot; RecommendIP absent from repo snapshot - unverified), /etc/hotel/recommendation.env (root-only); deploy_path: /opt/hotel/…
- runs as: recommendation (hotel@recommendation)
- talks to **consul** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-recommendation)
- talks to **mongodb (8 instances)** (action: read; how: mongodb; port: 27020; waits_for_answer: true; evidence: established conn vps2:34046->vps3:27020; RecommendMongoAddress; loaded at startup)
- called by **frontend** (action: call; how: grpc; port: 8085; waits_for_answer: true; evidence: services/frontend/server.go initRecommendationClient("srv-recommendation"))
- called by **prometheus** (how: http scrape /metrics; port: 9085; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9085 label service=recommendation)

### reservation `svc:reservation` (backend)
Go gRPC reservation service (vps2, :8087): MakeReservation + CheckAvailability via memcached@reserve (11213) + reservation-db on mongodb-reservation (27021)
- code_folder: cmd/reservation, services/reservation; config: /etc/hotel/config.json (root-only: ReservePort=8087, ReserveMongoAddress, ReserveMemcAddress, ReserveIP, consulAddress, jaegerAddress; live values unverified) + /etc/hotel/reservation.env (root-only: LOG_LEVEL/GC/MEMC_TIMEOUT); consul_name:…
- runs as: reservation (hotel@reservation)
- talks to **consul** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-reservation)
- talks to **memcached (4 instances)** (action: read; how: memcached; port: 11213; waits_for_answer: true; evidence: established conns to 127.0.0.1:11213 on vps2; ReserveMemcAddress)
- talks to **mongodb (8 instances)** (action: write; how: mongodb; port: 27021; waits_for_answer: true; evidence: established conn vps2:51558->vps3:27021; ReserveMongoAddress; reservation-db reservation+number collections)
- called by **frontend** (action: call; how: grpc; port: 8087; waits_for_answer: true; evidence: services/frontend/server.go initReservation("srv-reservation"))
- called by **prometheus** (how: http scrape /metrics; port: 9087; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9087 label service=reservation)

### review `svc:review` (backend)
Go gRPC review service (port 8088): GetReviews returns per-hotel reviews from memcached (no TTL) backed by mongodb-review:27023 (db review-db, collection reviews).
- code_folder: cmd/review, services/review; config: /etc/hotel/config.json (ReviewPort=8088, ReviewMongoAddress, ReviewMemcAddress, ReviewIP, consulAddress, jaegerAddress; repo snapshot, live root-only), /etc/hotel/review.env; deploy_path: /opt/hotel/current/bin/review; systemd hotel@review.service; e…
- runs as: review (hotel@review)
- talks to **consul** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-review)
- talks to **memcached (4 instances)** (action: read; how: memcached; port: 11214; waits_for_answer: true; evidence: established conn to 127.0.0.1:11214 on vps2; ReviewMemcAddress)
- talks to **mongodb (8 instances)** (action: read; how: mongodb; port: 27023; waits_for_answer: true; evidence: established conn vps2:58048->vps3:27023; ReviewMongoAddress)
- called by **frontend** (action: call; how: grpc; port: 8088; waits_for_answer: true; evidence: services/frontend/server.go initReviewClient("srv-review"))
- called by **prometheus** (how: http scrape /metrics; port: 9088; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9088 label service=review)

### search `svc:search` (backend)
Go gRPC search service (port 8082); coordinates geo + rate to return nearby hotels with rates.
- code_folder: cmd/search, services/search, obs, registry, tracing, dialer, tune, tls; deploy_path: /opt/hotel/current/bin/search (vps1); entry_point: yes; language: Go 1.18; last_change: dc01209 2026-12-03 (whole search service added: server.go, proto); logs: ["journald: journalctl -u hotel@search (z…
- runs as: search (hotel@search)
- talks to **consul** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-search registered; dialer dials by consul service name)
- talks to **geo** (action: call; how: grpc; port: 8083; waits_for_answer: true; evidence: services/search/server.go:69 initGeoClient("srv-geo"))
- talks to **rate** (action: call; how: grpc; port: 8084; waits_for_answer: true; evidence: services/search/server.go:72 initRateClient("srv-rate"))
- called by **frontend** (action: call; how: grpc; port: 8082; waits_for_answer: true; evidence: services/frontend/server.go initSearchClient("srv-search"))
- called by **prometheus** (how: http scrape /metrics; port: 9082; waits_for_answer: true; evidence: prometheus.yml job hotel target vps1:9082 label service=search)

### user `svc:user` (backend)
Go gRPC user/auth service (port 8086): single CheckUser RPC verifying username+sha256(password) against an in-memory user map loaded from user-db.user at startup
- code_folder: cmd/user, services/user; config: /etc/hotel/config.json (UserPort=8086, UserMongoAddress; live values root-only), /etc/hotel/user.env; deploy_path: /opt/hotel/current/bin/user; systemd hotel@user.service; entry_point: no (gRPC only); grants_metrics: 9086 /metrics; grpc_port: 8086; langu…
- runs as: user (hotel@user)
- talks to **consul** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-user)
- talks to **mongodb (8 instances)** (action: read; how: mongodb; port: 27022; waits_for_answer: true; evidence: established conn vps2:42642->vps3:27022; UserMongoAddress)
- called by **frontend** (action: call; how: grpc; port: 8086; waits_for_answer: true; evidence: services/frontend/server.go:175 getGprcConn("srv-user") (dialed lazily))
- called by **prometheus** (how: http scrape /metrics; port: 9086; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9086 label service=user)

### memcached (4 instances) `svc:memcached` (cache)
4 memcached@<name> instances on vps2 (rate 11211, profile 11212, reserve 11213, review 11214) caching the corresponding Go services.
- code_folder: none (third-party); config: one file per instance /etc/memcached-<name>.conf (no includes); custom template unit /etc/systemd/system/memcached@.service (ExecStart runs memcached in foreground with flags from conf, Restart=on-failure RestartSec=2); deploy_path: /usr/bin/memcached (deb 1.…
- runs as: memcached_exporter, memcached@profile, memcached@rate, memcached@reserve, memcached@review
- called by **profile** (action: read; how: memcached; port: 11212; waits_for_answer: true; evidence: established conns to 127.0.0.1:11212 on vps2; ProfileMemcAddress)
- called by **prometheus** (how: http scrape; port: 9150; waits_for_answer: true; evidence: prometheus.yml job memcached (relabel to vps2:9150 /scrape?target=localhost:11211-11214))
- called by **rate** (how: memcached; port: 11211; waits_for_answer: true)
- called by **reservation** (action: read; how: memcached; port: 11213; waits_for_answer: true; evidence: established conns to 127.0.0.1:11213 on vps2; ReserveMemcAddress)
- called by **review** (action: read; how: memcached; port: 11214; waits_for_answer: true; evidence: established conn to 127.0.0.1:11214 on vps2; ReviewMemcAddress)

### mongodb (8 instances) `svc:mongodb` (database)
8 single-node MongoDB 8.0.38 instances on vps3 (one per hotel service, ports 27017-27024), auth on, 100M WT cache each, file logs rotated daily (7 kept).
- bind: 0.0.0.0 (all interfaces; default for this version is loopback-only); code_folder: none (third-party); config: /etc/mongod-<name>.conf (8 per-instance files, no includes); canonical managed copies at /etc/hotel-infra/mongod/<name>.conf (identical to repo deploy/mongod/<name>.conf, verified by d…
- runs as: mongod@attractions, mongod@geo, mongod@profile, mongod@rate, mongod@recommendation, mongod@reservation, mongod@review, mongod@user, mongodb_exporter
- called by **attractions** (action: read; how: mongodb; port: 27024; waits_for_answer: true; evidence: established conn vps2:42630->vps3:27024; AttractionsMongoAddress; attractions-db.hotels)
- called by **geo** (action: read; how: mongodb; port: 27017; waits_for_answer: true; evidence: established conn vps2:34098->vps3:27017; config GeoMongoAddress; geo reads geo db)
- called by **profile** (action: read; how: mongodb; port: 27018; waits_for_answer: true; evidence: established conn vps2:47120->vps3:27018; ProfileMongoAddress; profile-db.hotels)
- called by **prometheus** (how: http scrape; port: 9216; waits_for_answer: true; evidence: prometheus.yml job mongodb (relabel to vps3:9216 /scrape?target=mongodb://localhost:27017-27024))
- called by **rate** (how: database; port: 27019; waits_for_answer: true)
- called by **recommendation** (action: read; how: mongodb; port: 27020; waits_for_answer: true; evidence: established conn vps2:34046->vps3:27020; RecommendMongoAddress; loaded at startup)
- called by **reservation** (action: write; how: mongodb; port: 27021; waits_for_answer: true; evidence: established conn vps2:51558->vps3:27021; ReserveMongoAddress; reservation-db reservation+number collections)
- called by **review** (action: read; how: mongodb; port: 27023; waits_for_answer: true; evidence: established conn vps2:58048->vps3:27023; ReviewMongoAddress)
- called by **user** (action: read; how: mongodb; port: 27022; waits_for_answer: true; evidence: established conn vps2:42642->vps3:27022; UserMongoAddress)

### hotel-traffic `svc:hotel-traffic` (loadgen)
Continuous synthetic load generator on mon (python3, /opt/hotel-traffic/hotel-traffic.py) hitting http://vps1 at 15 RPS; sim_* metrics on :9300 scraped by Prometheus job 'traffic'
- code_folder: none (third-party); config: systemd hotel-traffic.service: HOTEL_URL=http://vps1, TRAFFIC_RPS=15, METRICS_PORT=9300; TRAFFIC_WORKERS=8 and JOURNEY_EVERY_S=10 left at script defaults; deploy_path: /opt/hotel-traffic/hotel-traffic.py (python3, 192-line stdlib-only script, not in repo, mti…
- runs as: hotel-traffic
- talks to **nginx** (action: call; how: http; port: 80; waits_for_answer: true; evidence: hotel-traffic.service HOTEL_URL=http://vps1)
- called by **prometheus** (how: http scrape; port: 9300; waits_for_answer: true; evidence: prometheus.yml job traffic target localhost:9300 (sim_* metrics))

### alertmanager `svc:alertmanager` (monitoring)
Alertmanager on mon (:9093), alerting target of prometheus.
- config: /etc/prometheus/alertmanager.yml (Debian default path compiled into binary, verified via strings; no --config.file flag; single flat file, no includes); data_dir: /var/lib/prometheus/alertmanager (nflog, silences); known_weak_spot: AlertmanagerNotificationsFailing alert (reason=clientError, …
- runs as: alertmanager
- talks to **vpsmon** (how: http; note: webhook POST /api/alertmanager on 127.0.0.1:8080, token auth via /etc/prometheus/vpsmon-alert-token; alertmanager.yml default receiver 'vpsmon'; port: 8080; waits_for_answer: true)
- called by **prometheus** (how: http (am API); port: 9093; waits_for_answer: true; evidence: prometheus.yml alerting.alertmanagers targets localhost:9093)

### blackbox-exporter `svc:blackbox` (monitoring)
Prometheus black-box prober v0.24.0 (mon :9115, unit prometheus-blackbox-exporter.service); Prometheus job=blackbox pulls /probe (file_sd probes.yml) -> prober dials vps1: 4 HTTP-2xx probes via nginx :80 + consul 8500 tcp
- code_folder: none (third-party); config: /etc/prometheus/blackbox.yml (single file, no includes, no log.level/log.format overrides -> defaults); deploy_path: /usr/bin/prometheus-blackbox-exporter; entry_point: yes; logs: ["journalctl -u prometheus-blackbox-exporter (journald, default level)"]; metri…
- runs as: blackbox-exporter
- talks to **nginx** (action: call; how: http; port: 80; waits_for_answer: true; evidence: file_sd/probes.yml: http://vps1/ (home), /hotels (search), /recommendations, vps1:8500 tcp (consul), http://vps1/partner/availability)
- called by **prometheus** (how: http scrape; port: 9115; waits_for_answer: true; evidence: prometheus.yml job blackbox /probe + job exporters target localhost:9115)

### node-exporter `svc:node-exporter` (monitoring)
prometheus-node-exporter 1.7.0 on all four hosts (:9100), identical config, systemd+processes collectors on
- code_folder: none (third-party); logs: ["journalctl -u prometheus-node-exporter (journald, info level, no file logs)"]; metrics: prometheus job=node, all 4 targets up (vps1/vps2/vps3:9100, localhost:9100 on mon); ports: 9100 on vps1, vps2, vps3, mon; role: node metrics scraped by prometheus; --colle…
- runs as: node-exporter @ mon, node-exporter @ vps1, node-exporter @ vps2, node-exporter @ vps3
- called by **prometheus** (how: http scrape; port: 9100; waits_for_answer: true; evidence: prometheus.yml job node targets vps1/vps2/vps3/localhost:9100)

### prometheus `svc:prometheus` (monitoring)
Prometheus on mon (:9090, 5s scrape, 7d retention) with alerts, blackbox probes and all hotel exporters as targets.
- code_folder: none (third-party); language: Go (Prometheus 2.45.3+ds, Ubuntu package, systemd unit prometheus.service, user prometheus); version: 2.45.3+ds-2ubuntu0.3 (verified live); deploy_path: /etc/prometheus (config), /var/lib/prometheus (TSDB metrics2 + alertmanager state + node-exporter text f…
- runs as: prometheus
- talks to **alertmanager** (how: http (am API); port: 9093; waits_for_answer: true; evidence: prometheus.yml alerting.alertmanagers targets localhost:9093)
- talks to **attractions** (how: http scrape /metrics; port: 9089; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9089 label service=attractions)
- talks to **blackbox-exporter** (how: http scrape; port: 9115; waits_for_answer: true; evidence: prometheus.yml job blackbox /probe + job exporters target localhost:9115)
- talks to **consul** (how: http scrape /v1/agent/metrics; port: 8500; waits_for_answer: true; evidence: prometheus.yml job consul target vps1:8500)
- talks to **frontend** (how: http scrape /metrics; port: 9080; waits_for_answer: true; evidence: prometheus.yml job hotel target vps1:9080 label service=frontend)
- talks to **geo** (how: http scrape /metrics; port: 9083; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9083 label service=geo)
- talks to **hotel-traffic** (how: http scrape; port: 9300; waits_for_answer: true; evidence: prometheus.yml job traffic target localhost:9300 (sim_* metrics))
- talks to **jaeger** (how: http scrape; port: 8888; waits_for_answer: true; evidence: prometheus.yml job jaeger target localhost:8888; also scrapes app metrics vps1/vps2:908x (job hotel))
- talks to **memcached (4 instances)** (how: http scrape; port: 9150; waits_for_answer: true; evidence: prometheus.yml job memcached (relabel to vps2:9150 /scrape?target=localhost:11211-11214))
- talks to **mongodb (8 instances)** (how: http scrape; port: 9216; waits_for_answer: true; evidence: prometheus.yml job mongodb (relabel to vps3:9216 /scrape?target=mongodb://localhost:27017-27024))
- talks to **nginx** (how: http scrape; port: 9113; waits_for_answer: true; evidence: prometheus.yml job nginx target vps1:9113)
- talks to **node-exporter** (how: http scrape; port: 9100; waits_for_answer: true; evidence: prometheus.yml job node targets vps1/vps2/vps3/localhost:9100)
- talks to **profile** (how: http scrape /metrics; port: 9081; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9081 label service=profile)
- talks to **rate** (how: http scrape /metrics; port: 9084; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9084 label service=rate)
- talks to **recommendation** (how: http scrape /metrics; port: 9085; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9085 label service=recommendation)
- talks to **reservation** (how: http scrape /metrics; port: 9087; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9087 label service=reservation)
- talks to **review** (how: http scrape /metrics; port: 9088; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9088 label service=review)
- talks to **search** (how: http scrape /metrics; port: 9082; waits_for_answer: true; evidence: prometheus.yml job hotel target vps1:9082 label service=search)
- talks to **user** (how: http scrape /metrics; port: 9086; waits_for_answer: true; evidence: prometheus.yml job hotel target vps2:9086 label service=user)

### vpsmon `svc:vpsmon` (monitoring)
VPS Monitor agent daemon on mon (python, /opt/vpsmon); this is the monitoring system itself, not part of the hotel app.
- code_folder: none (third-party); config: /etc/vpsmon/config.yaml (single file, no includes); /etc/vpsmon/master.key (encryption key, secrets live in /var/lib/vpsmon/secrets.enc); data_dir: /var/lib/vpsmon (vpsmon.db sqlite, memory/, patches/, repo/ code copy, known_hosts, secrets.enc); deploy_path: …
- runs as: vpsmon
- called by **alertmanager** (how: http; note: webhook POST /api/alertmanager on 127.0.0.1:8080, token auth via /etc/prometheus/vpsmon-alert-token; alertmanager.yml default receiver 'vpsmon'; port: 8080; waits_for_answer: true)

### nginx `svc:nginx` (proxy)
nginx 1.24.0 reverse proxy on vps1 :80, sole public entry; proxies / to frontend :5000 (keepalive 32), /partner/ to 127.0.0.1:9300 (no listener on vps1 — dead); loopback :8080 stub_status; custom hotel access format with rt/urt/us.
- code_folder: none (third-party); config: /etc/nginx/nginx.conf + /etc/nginx/sites-enabled/hotel (conf.d empty; sites-available/default not enabled; modules-enabled empty); deploy_path: /etc/nginx, /var/log/nginx; logs: ["/var/log/nginx/hotel_access.log (CUSTOM hotel format: rt/urt/us — request_time,…
- runs as: nginx, nginx-prometheus-exporter
- talks to **frontend** (action: call; how: http; port: 5000; waits_for_answer: true; evidence: nginx sites-enabled/hotel: upstream hotel_frontend server 127.0.0.1:5000)
- called by **blackbox-exporter** (action: call; how: http; port: 80; waits_for_answer: true; evidence: file_sd/probes.yml: http://vps1/ (home), /hotels (search), /recommendations, vps1:8500 tcp (consul), http://vps1/partner/availability)
- called by **hotel-traffic** (action: call; how: http; port: 80; waits_for_answer: true; evidence: hotel-traffic.service HOTEL_URL=http://vps1)
- called by **prometheus** (how: http scrape; port: 9113; waits_for_answer: true; evidence: prometheus.yml job nginx target vps1:9113)

### consul `svc:consul` (registry)
Consul v1.21.5 single-node registry on vps1 (datacenter 'hotel'); hotel services register/dial through it.
- code_folder: none (third-party); config: /etc/consul.d/*.hcl (datacenter=hotel, server bootstrap_expect=1, UI enabled, prometheus telemetry); deploy_path: /etc/consul.d, /opt/consul; logs: ["journalctl -u consul"]; metrics: exposes metrics on 8500 (telemetry prometheus_retention_time 60s); ports: 85…
- runs as: consul
- called by **attractions** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-attractions)
- called by **frontend** (how: gRPC name resolution via consul (frontend is NOT in the catalog; it resolves backends but is reached by IP via nginx); waits_for_answer: true; evidence: frontend/server.go dials srv-search etc. (consul names); frontend absent from consul catalog)
- called by **geo** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-geo)
- called by **profile** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-profile)
- called by **prometheus** (how: http scrape /v1/agent/metrics; port: 8500; waits_for_answer: true; evidence: prometheus.yml job consul target vps1:8500)
- called by **rate** (how: http (agent API :8500); port: 8500; waits_for_answer: true)
- called by **recommendation** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-recommendation)
- called by **reservation** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-reservation)
- called by **review** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-review)
- called by **search** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-search registered; dialer dials by consul service name)
- called by **user** (how: http (agent API :8500) + gRPC name resolution; waits_for_answer: true; evidence: registry.go Register; consul catalog shows srv-user)

### jaeger `svc:jaeger` (tracing)
Jaeger v2.23.0 all-in-one (OTel Collector format) on mon; receives hotel service spans via jaeger-client-go thrift/UDP 6831, serves query UI on 16686, memory-only storage (20000 traces).
- code_folder: none (third-party); config: /etc/jaeger/config.yaml (single file, no includes; OTel-collector format); deploy_path: /usr/local/bin/jaeger; systemd jaeger.service (User=jaeger, MemoryMax=400M, Restart=on-failure); entry_point: yes (query HTTP 16686, OTLP 4317/4318, jaeger thrift 6831/udp…
- runs as: jaeger
- called by **geo** (evidence: tracing.Init('geo', jaeger:6831); UDP conns vps2 -> 10.97.0.215:6831 observed; how: UDP 6831 (jaeger agent thrift); waits_for_answer: false)
- called by **prometheus** (how: http scrape; port: 8888; waits_for_answer: true; evidence: prometheus.yml job jaeger target localhost:8888; also scrapes app metrics vps1/vps2:908x (job hotel))
- called by **rate** (how: udp (jaeger thrift compact); port: 6831; waits_for_answer: false)

## Level 2 service maps available
- attractions: 22 nodes
- frontend: 31 nodes
- geo: 21 nodes
- profile: 24 nodes
- rate: 22 nodes
- recommendation: 21 nodes
- reservation: 27 nodes
- review: 23 nodes
- search: 18 nodes
- user: 23 nodes
- memcached (4 instances): 7 nodes
- mongodb (8 instances): 12 nodes
- hotel-traffic: 9 nodes
- alertmanager: 3 nodes
- blackbox-exporter: 7 nodes
- node-exporter: 6 nodes
- prometheus: 10 nodes
- vpsmon: 18 nodes
- nginx: 15 nodes
- consul: 8 nodes
- jaeger: 13 nodes


## Level 2 service maps

# Service attractions (Level 2)

Go gRPC attractions service (port 8089): NearbyRest/NearbyMus/NearbyCinema - nearest 5 within 10 km via in-memory geo indices built from mongodb-attractions:27024 (db attractions-db)

- code_folder: cmd/attractions, services/attractions, obs, registry, tracing, tune, tls; config: /etc/hotel/config.json (repo snapshot: AttractionsPort=8089, AttractionsMongoAddress=mongodb-attractions:27017), /etc/hotel/attractions.env (root-only, unverified); deploy_path /opt/hotel/current/bin/attra…

## Entry points
### backend_route
- **NearbyCinema (gRPC)** `attractions:route:NearbyCinema` [services/attractions/server.go:184]: gRPC: return up to 5 cinema ids within 10 km of a hotel
  - answers: starts; handler: Server.NearbyCinema (services/attractions/server.go:184); method: gRPC unary; path: /attractions.Attractions/NearbyCinema; request: Request{hotelId string}; response: Result{attractionIds []string}; flow: look up hotel lat/lon in attractions-db.hotels, then KNearest(5) with…
  - passes through: Server (attractions gRPC server), obs (shared logging/metrics/lifecycle)
  - uses: hotels (attractions-db) (read)
- **NearbyMus (gRPC)** `attractions:route:NearbyMus` [services/attractions/server.go:147]: gRPC: return up to 5 museum ids within 10 km of a hotel
  - answers: starts; handler: Server.NearbyMus (services/attractions/server.go:147); method: gRPC unary; path: /attractions.Attractions/NearbyMus; request: Request{hotelId string}; response: Result{attractionIds []string}; flow: look up hotel lat/lon in attractions-db.hotels, then KNearest(5) within 10 …
  - passes through: Server (attractions gRPC server), obs (shared logging/metrics/lifecycle)
  - uses: hotels (attractions-db) (read)
- **NearbyRest (gRPC)** `attractions:route:NearbyRest` [services/attractions/server.go:110]: gRPC: return up to 5 restaurant ids within 10 km of a hotel
  - answers: starts; handler: Server.NearbyRest (services/attractions/server.go:110); method: gRPC unary; path: /attractions.Attractions/NearbyRest; request: Request{hotelId string}; response: Result{attractionIds []string}; flow: look up hotel lat/lon in attractions-db.hotels, then KNearest(5) within 1…
  - passes through: Server (attractions gRPC server), obs (shared logging/metrics/lifecycle)
  - uses: hotels (attractions-db) (read)

## Components
### client
- **Consul registry client** `attractions:comp:consul-registry` [registry/registry.go:77]: Registers/deregisters srv-attractions in consul with gRPC health check
  - answers: calls; behavior: Register('srv-attractions', uuid, ip, port) with gRPC health check interval 5s timeout 2s, DeregisterCriticalServiceAfter 30m; Deregister on shutdown. IP from config AttractionsIP else first non-loopback (or one in DSB_GRPC_NETWORK CIDR).; file: registry/registry.go:77,102;…
- **Jaeger tracer client** `attractions:comp:jaeger-tracer` [tracing/tracer.go:18]: OpenTracing/Jaeger client, 1% sampling by default, reports to jaegerAddress
  - answers: calls; behavior: jaeger-client-go: probabilistic sampler, default ratio 0.01, env JAEGER_SAMPLE_RATIO overrides (capped at 1); reporter -> LocalAgentHostPort from config.json jaegerAddress (thrift/UDP 6831 per repo snapshot), BufferFlushInterval 1s, LogSpans false. Spans per request via otg…

### module
- **Geo index loaders (in-memory)** `attractions:comp:geoindex-loader` [services/attractions/server.go:293]: Loads hotels/restaurants/museums/cinemas collections fully into 4 in-memory clustering geo indices at startup
  - answers: passes; functions: newGeoIndex (server.go:293, hotels), newGeoIndexRest (318, restaurants), newGeoIndexMus (343, museums), newGeoIndexCinema (368, cinemas); behavior: At startup each loads the ENTIRE collection (Find bson.D{}, All) into a hailocab/go-geoindex ClusteringIndex; data is never …
  - uses: cinemas (attractions-db) (read), hotels (attractions-db) (read), museums (attractions-db) (read), restaurants (attractions-db) (read)
- **obs (shared logging/metrics/lifecycle)** `attractions:comp:obs` [obs/metrics.go:86]: Shared package: zerolog stdout logging, /metrics listener, gRPC interceptors, mongo command timing, graceful shutdown
  - answers: passes; file: obs/ (shared by all hotel services); behavior: Init(name): zerolog ConsoleWriter to stdout (RFC3339, NoColor, svc tag, per-level hook -> app_log_messages_total), /metrics HTTP listener on $METRICS_PORT. ServerInterceptor (obs/interceptors.go:40): panic recovery, grpc_server_re…
  - writes to: journald: hotel@attractions

### service_class
- **Server (attractions gRPC server)** `attractions:comp:Server` [services/attractions/server.go:31]: gRPC server: 3 nearby-attraction handlers, in-memory geo indices, consul registration
  - answers: passes; class: Server; file: services/attractions/server.go:31; behavior: Run(): builds 4 in-memory geo indices from mongo, registers name srv-attractions in consul, serves gRPC on :Port (0.0.0.0) with keepalive 120s and optional TLS (tls.GetServerOpt); graceful stop on SIGTERM deregisters …

## Resources
### config_file
- **config.json (shared hotel config)** `attractions:setting:config.json` [config.json:13]: Shared JSON config: mongo address, gRPC port, consul and jaeger addresses
  - answers: settings; behavior: JSON map[string]string; every service reads the whole file. Attractions-relevant keys read by cmd/attractions/main.go: AttractionsPort (gRPC listen port), AttractionsMongoAddress (mongo host:port, prefixed mongodb://), AttractionsIP (consul registration address), consulA…

### log_source
- **journald: hotel@attractions** `attractions:log:journald` [obs/metrics.go:88]: Service logs to stdout captured by journald (zerolog, info level by default)
  - answers: logs; command: journalctl -u hotel@attractions; format: zerolog console format: <RFC3339 timestamp> LVL <message> svc=attractions caller=... (NoColor), stdout of /opt/hotel/current/bin/attractions; hotel@.service has no StandardOutput override so stdout/stderr go to journald; records: start…

### setting
- **attractions.env (systemd env file)** `attractions:setting:attractions.env` [tune/setting.go:32]: Per-service env: log level, metrics port, GC, trace sampling, TLS toggle (values unverified)
  - answers: settings; env_vars: ["LOG_LEVEL (tune/setting.go:32, default info; controls zerolog global level - Trace logs in handlers are OFF by default)", "METRICS_PORT (obs/metrics.go:92; metrics HTTP listener, /metrics; unset = no listener)", "GC (tune/setting.go:22, default 100)", "JAEGER_SAMPLE_RA…

### table
- **cinemas (attractions-db)** `attractions:table:cinemas` [services/attractions/server.go:368]: Mongo collection of cinemas; read for the cinema geo index but never seeded by code (likely empty)
  - answers: stores; columns: ["cinemaId", "lat", "lon", "cinemaName", "type"]; database: attractions-db; seeding: NONE - initializeDatabase does not seed this collection (cmd/attractions/db.go only seeds hotels, restaurants, museums); if the db is fresh the collection is empty and NearbyCinema always r…
- **hotels (attractions-db)** `attractions:table:hotels` [cmd/attractions/db.go:73]: Mongo collection with hotel ids and coordinates; queried per request and indexed in memory at startup
  - answers: stores; columns: ["hotelId", "lat", "lon"]; database: attractions-db; indexes: ["hotelId:1 (created by obs.SeedOnce at startup)"]; seeding: obs.SeedOnce inserts 6 hotels (hotelId 1-6, San Francisco coords) only if empty (cmd/attractions/db.go:73-77); usage: read on EVERY gRPC request: Find …
- **museums (attractions-db)** `attractions:table:museums` [cmd/attractions/db.go:87]: Mongo collection of museums with coordinates and type; loaded into in-memory geo index at startup only
  - answers: stores; columns: ["museumId", "lat", "lon", "museumName", "type"]; database: attractions-db; indexes: ["museumId:1 (created by obs.SeedOnce at startup)"]; seeding: obs.SeedOnce inserts 6 museums (M1-M6) only if empty (cmd/attractions/db.go:87-91); usage: full-collection Find at startup to b…
- **restaurants (attractions-db)** `attractions:table:restaurants` [cmd/attractions/db.go:80]: Mongo collection of restaurants with coordinates and rating; loaded into in-memory geo index at startup only
  - answers: stores; columns: ["restaurantId", "lat", "lon", "restaurantName", "rating", "type"]; database: attractions-db; indexes: ["restaurantId:1 (created by obs.SeedOnce at startup)"]; seeding: obs.SeedOnce inserts 6 restaurants (R1-R6) only if empty (cmd/attractions/db.go:80-84); usage: full-colle…

## Dependencies
### framework
- **google.golang.org/grpc** `attractions:dep:grpc` [go.mod:19]: gRPC v1.56.3 - RPC framework and health service
  - answers: depends; declared: v1.56.3 (go.mod:19); note: gRPC server (keepalive 120s), health service, keepalive enforcement

### library
- **github.com/hailocab/go-geoindex** `attractions:dep:go-geoindex` [go.mod:9]: In-memory geospatial clustering index used for all nearby queries
  - answers: depends; declared: v0.0.0-20160127134810-64631bfe9711 (go.mod:9); note: geoindex.NewClusteringIndex + KNearest(5, Km(10)); all nearby search runs in this in-process index, no external call
- **github.com/hashicorp/consul/api** `attractions:dep:consul-api` [go.mod:10]: Consul API client v1.26.1 - service registration
  - answers: depends; declared: v1.26.1, with replace hashicorp/consul => v1.15.7 (go.mod:10,68); note: registry.NewClient/Register/Deregister via consul agent HTTP API
- **github.com/prometheus/client_golang** `attractions:dep:prometheus-client-golang` [go.mod:14]: Prometheus client v1.17.0 - metrics exported on 9089/metrics
  - answers: depends; declared: v1.17.0 (go.mod:14); note: promauto metrics: grpc_server_requests_total, grpc_server_request_duration_seconds, mongo_op_duration_seconds, requests_in_flight, app_panics_total, app_log_messages_total, build_info; served at $METRICS_PORT/metrics (9089 per process node)
- **github.com/rs/zerolog** `attractions:dep:zerolog` [go.mod:15]: zerolog v1.31.0 - structured logging to stdout/journald
  - answers: depends; declared: v1.31.0 (go.mod:15); note: zerolog global logger -> stdout via obs.Init (ConsoleWriter, RFC3339, NoColor); per-level hook increments app_log_messages_total; tune.Init sets global level from LOG_LEVEL (default info)
- **github.com/uber/jaeger-client-go** `attractions:dep:jaeger-client-go` [go.mod:16]: Jaeger client v2.30.0 - distributed tracing
  - answers: depends; declared: v2.30.0+incompatible (go.mod:16); tracer config in tracing/tracer.go, otgrpc v0.0.0-20180507213350 interceptor for spans; note: reports to jaeger agent via UDP thrift (thrift compact)
- **go.mongodb.org/mongo-driver** `attractions:dep:mongo-driver` [go.mod:17]: MongoDB driver v1.12.2 - the storage client
  - answers: depends; declared: v1.12.2 (go.mod:17); note: drives all storage: mongo.Connect, Find, InsertMany, EstimatedDocumentCount, Indexes().CreateOne, event.CommandMonitor for mongo_op_duration_seconds

# Service frontend (Level 2)

Go HTTP front-end (vps1, port 5000) behind nginx: the only service users hit; fans out gRPC to all backends via consul name resolution; no DB/cache of its own.

- code_folder: cmd/frontend, services/frontend; config: /etc/hotel/config.json (repo snapshot: FrontendPort=5000, consulAddress, jaegerAddress, KnativeDomainName empty, no FrontendIP key; live file root-only - values unverified), /etc/hotel/frontend.env (secret, unverified); deploy_path: /opt/hotel/cu…

## Entry points
### backend_route
- **GET /cinema** `frontend:route:GET /cinema` [services/frontend/server.go:534]: Auth check then nearest cinemas for a hotel
  - flow: userCli().CheckUser -> attractionsClient.NearbyCinema(hotelId) -> JSON message with cinema count; same auth-no-return quirk; handler: cinemaHandler; method: any; params: username,password (required, query string), hotelId (required); path: /cinema
  - passes through: Server (gRPC client holders + HTTP handlers), obs.HTTP per-route metrics wrapper
- **GET /healthz** `frontend:route:GET /healthz` [services/frontend/server.go:106]: Liveness endpoint, returns 'ok'
  - handler: inline closure, no obs.HTTP wrapper (not in the 15 live http_requests series; no trace middleware either - only limiter); method: any; path: /healthz; response: plain 'ok', always 200
- **GET /hotels** `frontend:route:GET /hotels` [services/frontend/server.go:209]: Hotel search: fans out to search, then reservation (availability) + profile in parallel, returns GeoJSON
  - method: any (handler ignores r.Method; blackbox probe uses GET); path: /hotels; handler: searchHandler; params: inDate,outDate (required), lat,lon (required, parsed float32, parse errors ignored), locale (default en); flow: 1) searchClient.Nearby (blocking, 500 on err); 2) wg.Add(2): reservationClie…
  - passes through: Server (gRPC client holders + HTTP handlers), obs.HTTP per-route metrics wrapper, rate limiter (per-client token bucket), TracedServeMux (per-request tracing)
- **GET /museums** `frontend:route:GET /museums` [services/frontend/server.go:477]: Auth check then nearest museums for a hotel
  - flow: userCli().CheckUser -> attractionsClient.NearbyMus(hotelId) -> JSON message with museum count; same auth-no-return quirk; handler: museumHandler; method: any; params: username,password (required, query string), hotelId (required); path: /museums
  - passes through: Server (gRPC client holders + HTTP handlers), obs.HTTP per-route metrics wrapper
- **GET /recommendations** `frontend:route:GET /recommendations` [services/frontend/server.go:313]: Hotel recommendations by require=dis|rate|price, then profiles; returns GeoJSON
  - method: any (probe uses GET); path: /recommendations; handler: recommendHandler; params: lat,lon (required, float64), require in {dis,rate,price} (required, else 400), locale (default en); flow: recommendationClient.GetRecommendations (500 on err) -> profileClient.GetProfiles (500 on err) -> geoJSON…
- **GET /reservation** `frontend:route:GET /reservation` [services/frontend/server.go:628]: Reservation (booking) path: auth check + MakeReservation via reservation service
  - flow: validate params (checkDataFormat YYYY-MM-DD) -> userCli().CheckUser (auth check, result only affects message, does NOT block) -> reservationClient.MakeReservation (CustomerName, HotelId[1], InDate, OutDate, RoomNumber) -> empty HotelId in response means Already reserved; 500 on gRPC error; han…
  - passes through: Server (gRPC client holders + HTTP handlers), obs.HTTP per-route metrics wrapper, rate limiter (per-client token bucket), TracedServeMux (per-request tracing)
- **GET /restaurants** `frontend:route:GET /restaurants` [services/frontend/server.go:420]: Auth check then nearest restaurants for a hotel; auth failure does not stop the fetch
  - flow: userCli().CheckUser -> attractionsClient.NearbyRest(hotelId) -> JSON message with restaurant count; same auth-no-return quirk; handler: restaurantHandler; method: any; params: username,password (required, query string), hotelId (required); path: /restaurants
  - passes through: Server (gRPC client holders + HTTP handlers), obs.HTTP per-route metrics wrapper
- **GET /review** `frontend:route:GET /review` [services/frontend/server.go:363]: Auth check then fetch hotel reviews; auth failure does NOT stop the review fetch (quirk)
  - flow: userCli().CheckUser -> message set on failure but NO return -> reviewClient.GetReviews(hotelId) -> JSON message with review count or Failed. No Reviews.; method: any; params: username,password (required, query string), hotelId (required); path: /review; quirk: wrong credentials still fetch and…
  - passes through: Server (gRPC client holders + HTTP handlers), obs.HTTP per-route metrics wrapper
- **GET /user** `frontend:route:GET /user` [services/frontend/server.go:591]: Login check: forwards username/password (query params) to user service; no session state
  - method: any; path: /user; handler: userHandler; params: username,password (required, sent in URL query string); flow: s.userCli() (lazy dial srv-user, 503 on dial error) -> userClient.CheckUser -> {"message": login success/fail}; security_note: password travels in query string -> visible in access l…
  - passes through: Server (gRPC client holders + HTTP handlers), obs.HTTP per-route metrics wrapper, rate limiter (per-client token bucket)

### frontend_page
- **GET / (static map page)** `frontend:route:GET /` [services/frontend/server.go:97]: Serves embedded static content: index.html hotel map page + stylesheets
  - handler: http.FileServer(embedded fs, go:embed static/*) wrapped by cacheStatic; method: GET; path: /; static_files: services/frontend/static/index.html (map page, loads Google Maps JS from http://maps.google.com/maps/api/js in the browser - third-party call from client, not server) + static/stylesh…
  - passes through: Server (gRPC client holders + HTTP handlers), obs.HTTP per-route metrics wrapper, rate limiter (per-client token bucket)
  - uses: Google Maps JS API (browser-side) (call)

## Components
### client
- **gRPC dialer (consul resolver + tracing/metrics interceptors)** `frontend:comp:dialer` [dialer/dialer.go:34]: Shared dialer: resolves srv-* via consul, adds tracing + client metrics interceptors, round_robin LB
  - file: dialer/dialer.go; how: dialer.Dial uses the consul:// resolver (github.com/mbobakov/grpc-consul-resolver registered via blank import in server.go:24) to resolve srv-* names through the consul agent, with otgrpc client interceptor for tracing + obs.ClientInterceptor (grpc_client_requests_total,…
  - uses: consul agent (service discovery) (call)

### middleware
- **TracedServeMux (per-request tracing)** `frontend:comp:tracedMux` [tracing/mux.go:25]: ServeMux wrapper opening an OpenTracing span per request (jaeger, 1% default sampling)
  - class: TracedServeMux; covers: all routes except /healthz (registered via plain mux.Handle); file: tracing/mux.go; how: each Handle() wraps the handler in opentracing-contrib go-stdlib nethttp.Middleware with operation name 'HTTP <METHOD> <pattern>'; opens one span per HTTP request; sampling: jaeger…
  - uses: jaeger agent (trace spans) (call)
- **obs.HTTP per-route metrics wrapper** `frontend:comp:obsHTTP` [obs/interceptors.go:86]: Per-route metrics/panic-recovery/failure-logging middleware (http_requests_total, durations, panics)
  - class: obs.HTTP(route) + cacheStatic for /; covers: all routes except /healthz; file: obs/interceptors.go:86; how: per-route middleware: counts http_requests_total{service,route,code}, observes http_request_duration_seconds and http_response_size_bytes, increments requests_in_flight{service,kind=htt…
- **rate limiter (per-client token bucket)** `frontend:comp:rateLimiter` [services/frontend/limit.go:22]: Per-client rate limit middleware: 20 req/s average, burst 40, 429 above; applied outside all routes
  - class: Server; covers: all 9 routes; field: wraps newLimiter().limit(mux) as the http.Server.Handler (server.go:113); file: services/frontend/limit.go; how: per-client token bucket keyed by r.RemoteAddr host; allow() refills at perClientRate and caps at perClientBurst; limit() returns 429 with Retry…

### service_class
- **Server (gRPC client holders + HTTP handlers)** `frontend:comp:Server` [services/frontend/server.go:36]: Main server struct holding 7 gRPC clients (6 eager + user lazy) and all route handlers
  - class: Server; clients: searchClient (dial srv-search at startup), profileClient (srv-profile), recommendationClient (srv-recommendation), reservationClient (srv-reservation), reviewClient (srv-review), attractionsClient (srv-attractions) - all dialed in Run() before serving, hard error on any dial …

## Resources
### config_file
- **/etc/hotel/config.json (shared hotel config)** `frontend:cfg:config.json` [config.json:1]: Shared JSON config read at startup: port, IP, consul + jaeger addresses, KnativeDomainName
  - keys_frontend_reads: FrontendPort, FrontendIP, KnativeDomainName, jaegerAddress, consulAddress (cmd/frontend/main.go:34-41); CLI flags -jaegeraddr and -consuladdr override config values (main.go:39-40); KnativeDomainName empty -> consul://name?healthy=true round_robin dial branch (server.go:200-206)…
- **/etc/hotel/frontend.env (per-service env)** `frontend:cfg:frontend.env` [deploy/systemd]: Per-service env file (METRICS_PORT, LOG_LEVEL, TLS etc); content secret - unverified
  - env_vars: HOTEL_CONFIG=/etc/hotel/config.json (systemd unit, verified), EnvironmentFile=/etc/hotel/frontend.env (unit, verified; contents UNVERIFIED - file refused as secret by vpsmon); known tunables read by code: METRICS_PORT (obs.Init - 9080 live per Prometheus target), LOG_LEVEL (tune, default i…

### external_api
- **Google Maps JS API (browser-side)** `frontend:ext:google-maps-js` [services/frontend/static/index.html:40]: External data feed loaded by the map page in the visitor's browser (not by the server process)
  - host: maps.google.com; url: http://maps.google.com/maps/api/js?sensor=false&callback=initMap (hardcoded in index.html:40); note: BROWSER-side call: the served index.html loads the Google Maps JS API from the visitor's browser; the frontend server itself makes no such request (may be off: only fires …
- **consul agent (service discovery)** `frontend:ext:consul-api` [dialer/dialer.go:34]: Outside call: consul agent used to resolve all 7 backend service names (frontend itself is not registered)
  - host: consul agent at config key consulAddress (repo snapshot value 'consul:8500'; on this host the consul agent runs on vps1:8500 - consul CLI verified live on vps1); protocol: HTTP agent API (consul/api client) consumed by the grpc-consul-resolver to translate srv-search/srv-profile/srv-recommenda…
- **jaeger agent (trace spans)** `frontend:ext:jaeger-agent` [tracing/tracer.go:28]: Outside call: one span per HTTP request + client spans per gRPC call, sent to the jaeger agent (1% default)
  - host: jaeger agent at config key jaegerAddress (repo snapshot 'jaeger:6831' -> on this deploy mon:6831; live value unverified, config.json root-only); protocol: UDP compact thrift to jaeger agent port 6831; spans flushed every 1s (tracing/tracer.go BufferFlushInterval); sampling: probabilistic 1% de…

### file_store
- **embedded static content (read-only)** `frontend:res:staticFiles` [services/frontend/server.go:31]: Embedded static web assets served on /; read-only, baked into binary
  - bucket: embedded static/ folder from repo, baked into binary via go:embed (server.go:31); index.html (Google Maps page) + static/stylesheets/main.css (referenced by index.html:6); how: read-only; served via http.FileServer with Cache-Control: public, max-age=3600; note: only storage the frontend tou…

### log_source
- **journalctl -u hotel@frontend** `frontend:log:journald` [obs/metrics.go:88]: App log: zerolog to stdout captured by journald; level LOG_LEVEL (default info)
  - command: journalctl -u hotel@frontend; format: zerolog ConsoleWriter -> stdout -> journald (RFC3339 timestamps, NoColor, fields svc=frontend + caller); level via LOG_LEVEL env (default info, tune/setting.go:32); records: startup (config/jaeger/consul/metrics), gRPC conn dials, per-route Trace lines …

### setting
- **LOG_LEVEL / GC / JAEGER_SAMPLE_RATIO env tunables** `frontend:setting:log-level` [tune/setting.go:32]: Env-driven tunables: log level, GC percent, tracer sample ratio
  - settings: LOG_LEVEL (default info; ERROR/DEBUG/TRACE/WARNING accepted), GC percent (default 100), MEMC_TIMEOUT (default 2s - frontend does not create memcache clients, inherited from shared tune pkg), JAEGER_SAMPLE_RATIO (default 0.01); where: read from process env in tune/setting.go, tracing/tracer…
- **systemd unit hotel@frontend** `frontend:setting:systemd` [deploy/systemd]: systemd template unit: env, working dir, restart policy, sandbox flags
  - live_check: systemctl cat hotel@frontend on vps1: Environment=HOTEL_CONFIG=/etc/hotel/config.json, EnvironmentFile=/etc/hotel/%i.env, WorkingDirectory=/opt/hotel/current, User=hotel, Restart=on-failure RestartSec=3, LimitNOFILE=4096, NoNewPrivileges, ProtectSystem=full, PrivateTmp; no ExecStartPre, …

## Dependencies
### library
- **google.golang.org/grpc** `frontend:dep:grpc` [go.mod:19]: gRPC client stack for all outbound backend calls
  - declared: v1.56.3 (go.mod, verified); running: built into /opt/hotel/current/bin/frontend; version not separately verified; use: gRPC client connections to all backends (dialer.Dial, grpc.WithKeepaliveParams, WithChainUnaryInterceptor)
- **hashicorp/consul/api** `frontend:dep:consul-api` [go.mod:10]: Consul HTTP agent client
  - declared: v1.26.1 (go.mod; module replace github.com/hashicorp/consul => v1.15.7); use: consul agent client in registry.NewClient (name resolution input, consul:// scheme base)
- **mbobakov/grpc-consul-resolver** `frontend:dep:grpc-consul-resolver` [go.mod:11]: grpc-consul-resolver: consul:// dialing scheme for srv-* lookups
  - declared: v1.5.3 (go.mod); use: blank import in services/frontend/server.go:24 registers the consul:// gRPC resolver used by every backend dial
- **opentracing (go + stdlib + otgrpc)** `frontend:dep:opentracing` [go.mod:13]: OpenTracing middleware/interceptor trio for request tracing
  - declared: opentracing-go v1.2.0, opentracing-contrib/go-stdlib v1.0.0, grpc-ecosystem/grpc-opentracing v0.0.0-20180507213350 (go.mod); use: HTTP span per request (nethttp.Middleware in tracing/mux.go), client interceptor otgrpc.OpenTracingClientInterceptor in dialer
- **prometheus/client_golang** `frontend:dep:prometheus-client` [go.mod:14]: Prometheus client metrics + /metrics endpoint
  - declared: v1.17.0 (go.mod); use: metrics: obs.Init registers counters/histograms and serves /metrics on METRICS_PORT (9080) via promhttp
- **rs/zerolog** `frontend:dep:zerolog` [go.mod:15]: Structured logging to stdout (journald)
  - declared: v1.31.0 (go.mod); use: all application logging (zerolog/log), global level set by tune via LOG_LEVEL, console writer to stdout in obs.Init
- **uber/jaeger-client-go** `frontend:dep:jaeger-client` [go.mod:16]: Jaeger tracing client
  - declared: v2.30.0+incompatible (go.mod); use: jaeger tracer init (tracing.Init), probabilistic sampler 1% default, agent reporter UDP

# Service geo (Level 2)

Go gRPC geo service (vps2, :8083): serves hotel IDs near a lat/lon from an in-memory clustering index built at startup from mongodb-geo (geo-db.geo). Called by the search service.

- code_folder: cmd/geo, services/geo; language: Go (go.mod 1.18; binary /opt/hotel/current/bin/geo); grpc_port: 8083; metrics: 9083 /metrics (obs.Init, METRICS_PORT=9083); registers_in_consul: srv-geo (gRPC health check 5s, deregister 30m); traces_to: jaeger UDP 6831 (probabilistic 1%, env JAEGER_SAMP…

## Entry points
### backend_route
- **Nearby (gRPC)** `geo:route:Nearby` [services/geo/server.go:95]: gRPC method geo.Geo/Nearby(lat,lon) -> hotelIds: nearest hotels within 10 km, capped at 5.
  - method: gRPC; path: /geo.Geo/Nearby; handler: Server.Nearby (server.go:95) -> getNearbyPoints -> index.KNearest(center, 5, 10km); request: Request{lat,lon float}; response: Result{hotelIds []string}; constants: maxSearchRadius=10 km, maxSearchResults=5 (server.go:26-27); called_by: search service ge…
  - passes through: GeoIndex (in-memory clustering index), Server (gRPC server)

## Components
### client
- **Registry (Consul client)** `geo:comp:Registry` [registry/registry.go:26]: Consul registration client (shared package): registers/deregisters srv-geo; also picks local gRPC IP.
  - what: wraps github.com/hashicorp/consul/api; Register(name,id,ip,port) creates srv-geo with a gRPC health check (5s/2s, deregister after 30m) on ip:8083; Deregister(uuid) on shutdown; file: registry/registry.go
- **Tracer (Jaeger client)** `geo:comp:Tracer` [tracing/tracer.go:18]: Jaeger tracer client (shared package): spans reported to Jaeger agent over UDP.
  - what: Jaeger tracer (uber/jaeger-client-go) service 'geo'; probabilistic sampler default 0.01 (env JAEGER_SAMPLE_RATIO); reporter UDP agent jaegerAddress (mon:6831); LogSpans false, flush 1s; file: tracing/tracer.go

### module
- **GeoIndex (in-memory clustering index)** `geo:comp:GeoIndex` [services/geo/server.go:139]: In-memory go-geoindex ClusteringIndex of all hotels, loaded once at startup from geo-db.geo; KNearest(radius 10km, top 5) answers Nearby.
  - type: geoindex.ClusteringIndex (github.com/hailocab/go-geoindex); built_by: newGeoIndex (server.go:139): Find all docs from geo-db.geo, decode into point{hotelId,lat,lon}, index.Add each; point_struct: point{Pid hotelId, Plat lat, Plon lon} implements Lat/Lon/Id (server.go:163-172); query: KNearest(…
  - uses: geo-db.geo (MongoDB collection) (read)
- **obs (shared metrics/logging)** `geo:comp:obs` [obs/metrics.go:84]: Shared observability package: zerolog logger, /metrics listener, gRPC interceptors, shutdown.
  - what: obs package shared by all hotel services: Init (zerolog to stdout + /metrics HTTP on METRICS_PORT), ServerInterceptor (count/timer/panic recovery/failure log), ServeGRPC (health + graceful stop), SeedOnce, ClientOptions (mongo command monitor -> mongo_op_duration_seconds). geo has no memcache …

### service_class
- **Server (gRPC server)** `geo:comp:Server` [services/geo/server.go:31]: gRPC Server: binds :8083, keeps the in-memory geo index, registers srv-geo in Consul, runs via obs.ServeGRPC.
  - class: geo.Server (embeds pb.UnimplementedGeoServer); listen: :8083 (Port from config GeoPort); keepalive: Timeout 120s, PermitWithoutStream true; startup: builds index if nil (newGeoIndex), registers srv-geo in consul, then obs.ServeGRPC (adds grpc_health_v1, graceful stop <=5s on SIGTERM/SIGINT); …

## Resources
### config_file
- **/etc/hotel/config.json** `geo:config:config.json` [cmd/geo/main.go:23]: Main config file (JSON, flat string map): port, mongo address, consul and jaeger addresses.
  - keys_used: ["GeoPort (8083)", "GeoMongoAddress (mongodb-geo:27017)", "GeoIP (absent in repo snapshot - registration falls back to getLocalIP first non-loopback)", "consulAddress (consul:8500)", "jaegerAddress (jaeger:6831)"]; keyfile: cmd/geo/main.go:33-46; live_value_status: root-only (mode 640) - …

### external_api
- **Consul agent (consulAddress)** `geo:res:consul` [registry/registry.go:13]: Consul agent used for service registration/deregistration of srv-geo.
  - answers: calls; config_key: consulAddress (config.json; repo value consul:8500, live value root-only unverified); host: 10.97.0.126:8500 (consul agent on vps1; catalog listing verified there); how: http (consul agent API); target_service: svc:consul; used_by: registry.Client Register/Deregister (reg…
- **Jaeger agent (jaegerAddress)** `geo:res:jaeger` [tracing/tracer.go:18]: Jaeger agent receiving geo's spans over UDP.
  - answers: calls; config_key: jaegerAddress (config.json; repo value jaeger:6831, live value root-only unverified) + env JAEGER_SAMPLE_RATIO (default 0.01); host: 10.97.0.215:6831/udp (jaeger agent on mon; live UDP conns from vps2 verified via ss); how: UDP (jaeger thrift compact); target_service: svc…
- **MongoDB geo-db (GeoMongoAddress)** `geo:res:mongo-geo` [cmd/geo/db.go:39]: MongoDB instance holding geo-db.geo; called at startup only (seed + index load).
  - answers: calls; config_key: GeoMongoAddress (config.json; repo value mongodb-geo:27017, live value root-only unverified); host: 10.97.0.164:27017 (vps3 mongod@geo; live established TCP conns from vps2 verified via ss); how: mongodb wire protocol; target_service: svc:mongodb; used_by: cmd/geo/db.go i…

### log_source
- **geo journald log** `geo:log:journald` [obs/lifecycle.go:89]: Service log via journald (stdout of the hotel@geo unit).
  - command: journalctl -u hotel@geo; default_or_custom: default (zerolog ConsoleWriter to stdout, NoColor, RFC3339; unit forwards to journald); format: human console format (zerolog), with svc=geo field and timestamp; level: default info (LOG_LEVEL env can raise to trace; trace-level Nearby logs exist …

### setting
- **/etc/hotel/geo.env (service env)** `geo:config:geo.env` [tune/setting.go:34]: Per-service environment file: metrics port, log level, GC, jaeger sample ratio.
  - env_vars: ["METRICS_PORT (9083 - /metrics listener; unset would disable metrics)", "LOG_LEVEL (default info; sets zerolog global level)", "GC (GC percent, default 100)", "JAEGER_SAMPLE_RATIO (default 0.01)", "DSB_GRPC_NETWORK (optional CIDR to pick gRPC IP)", "TLS (off by default; true/cipher to ena…

### table
- **geo-db.geo (MongoDB collection)** `geo:table:geo` [services/geo/server.go:142]: The single data source: hotelId/lat/lon points, loaded fully into the in-memory index at startup.
  - columns: ["hotelId (string)", "lat (float)", "lon (float)"]; db: geo-db; collection: geo; host: vps3 mongod@geo :27017 (config GeoMongoAddress=mongodb-geo:27017); seed: initializeDatabase (cmd/geo/db.go:19) seeds 80 points (hotelId 1-80, SF bay area) via obs.SeedOnce only if empty; ensures ascending…

## Dependencies
### framework
- **google.golang.org/grpc** `geo:dep:grpc` [go.mod:19]: gRPC framework.
  - declared_version: v1.56.3 (go.mod); role: gRPC server (keepalive 120s) and client for health; the whole service is gRPC-only

### library
- **github.com/grpc-ecosystem/grpc-opentracing** `geo:dep:grpc-opentracing` [go.mod:8]: gRPC OpenTracing interceptors.
  - declared_version: v0.0.0-20180507213350-8e809c8a8645 (go.mod); role: otgrpc OpenTracing server/client interceptors bridging gRPC to the Jaeger tracer
- **github.com/hailocab/go-geoindex** `geo:dep:go-geoindex` [go.mod:9]: Go geo clustering index library (the core data structure).
  - declared_version: v0.0.0-20160127134810-64631bfe9711 (go.mod); role: provides ClusteringIndex used for the in-memory geo index (Add/KNearest/Distance)
- **github.com/hashicorp/consul/api** `geo:dep:consul-api` [go.mod:10]: Consul Go API client.
  - declared_version: v1.26.1 (go.mod); role: Consul agent API: service registration/deregistration of srv-geo
- **github.com/prometheus/client_golang** `geo:dep:prometheus-client` [go.mod:14]: Prometheus Go client.
  - declared_version: v1.17.0 (go.mod); role: Prometheus client; promauto registers all hotel metrics; promhttp serves /metrics
- **github.com/rs/zerolog** `geo:dep:zerolog` [go.mod:15]: Zerolog structured logger.
  - declared_version: v1.31.0 (go.mod); role: structured logging; ConsoleWriter to stdout, level hook feeds app_log_messages_total
- **github.com/uber/jaeger-client-go** `geo:dep:jaeger-client` [go.mod:16]: Jaeger Go tracer client.
  - declared_version: v2.30.0+incompatible (go.mod); role: Jaeger tracer client; spans sampled probabilistically and reported over UDP
- **go.mongodb.org/mongo-driver** `geo:dep:mongo-driver` [go.mod:17]: MongoDB Go driver.
  - declared_version: v1.12.2 (go.mod); role: MongoDB driver; connects to GeoMongoAddress, client options from obs.ClientOptions (command monitor), Find/InsertMany/EstimatedDocumentCount

# Service profile (Level 2)

Go gRPC profile service (port 8081); hotel profiles cached in memcached, backed by mongodb-profile.

- code_folder: cmd/profile, services/profile; config: /etc/hotel/config.json (ProfilePort=8081, ProfileMongoAddress, ProfileMemcAddress; live values root-only), /etc/hotel/profile.env (LOG_LEVEL, METRICS_PORT, MEMC_TIMEOUT, GC, JAEGER_SAMPLE_RATIO; contents unverified); consul_registration: srv-profil…

## Entry points
### backend_route
- **gRPC GetProfiles** `profile:route:GetProfiles` [services/profile/server.go:92]: gRPC GetProfiles(Request{hotelIds,locale}) -> Result{hotels}: hotel profile lookup, memcached in front of mongodb-profile
  - caller: frontend (services/frontend/server.go:280 search handler, :351 recommendation handler), via consul-resolved srv-profile gRPC client; full_method: /profile.Profile/GetProfiles; handler: profile.Server.GetProfiles in services/profile/server.go:92; logic: dedupe hotelIds; memcached GetMulti for…
  - passes through: Server
  - uses: memcached profile cache (hotel profiles) (write), memcached-profile (call), mongodb-profile (profile-db) (call), profile-db.hotels (read)

## Components
### client
- **registry.Client** `profile:comp:registry` [registry/registry.go:87]: Consul registration client (hashicorp/consul/api): Register/Deregister with gRPC check 5s/2s
  - evidence: registry.go:87-95; registered at server.go:77 (name=srv-profile, uuid, IpAddr, Port), deregister on shutdown; target: consul agent :8500 (consulAddress in config.json, flag -consuladdr override)
  - uses: Consul agent API (call)
- **tracing.Init (Jaeger)** `profile:comp:tracing` [tracing/tracer.go:18]: Jaeger opentracing tracer, probabilistic sampling 1% default, reports to local agent
  - evidence: tracing/tracer.go:18; host from config.json jaegerAddress (flag -jaegeraddr override), probabilistic sampler default 0.01, env JAEGER_SAMPLE_RATIO override (clamped to 1.0), LogSpans=false, BufferFlushInterval 1s, UDP agent
  - uses: Jaeger agent (UDP) (publish)

### module
- **obs (shared observability)** `profile:comp:obs` [obs/metrics.go:86]: shared package: logging, Prometheus metrics, gRPC interceptors, SeedOnce, MongoMonitor, lifecycle
  - functions_used_by_profile: ["Init('profile'): zerolog console writer to stdout + levelHook counter + /metrics listener on METRICS_PORT (obs/metrics.go:86)", "ConfigPath(): $HOTEL_CONFIG or ./config.json (obs/lifecycle.go:65)", "ServeGRPC: health service + graceful shutdown (obs/lifecycle.go:19)", "S…
- **tune (env tuning + memcached client factory)** `profile:comp:tune` [tune/setting.go:96]: reads LOG_LEVEL/GC/MEMC_TIMEOUT env; NewMemCClient2 builds gomemcache client with 2s timeout, 512 idle conns
  - defaults: LOG_LEVEL unset->error / set to 'error'->error / 'info'->info (default info in code but unset env yields ErrorLevel); GC default 100; MEMC_TIMEOUT default 2s; MaxIdleConns 512; evidence: tune/setting.go:15-99; main.go:19 tune.Init(); main.go:41 NewMemCClient2(result['ProfileMemcAddress']);…

### service_class
- **Server** `profile:comp:Server` [services/profile/server.go:29]: profile.Server: gRPC server lifecycle, consul registration, GetProfiles handler
  - consul_registration: srv-profile, gRPC health check 5s/2s, deregister after 30m critical; grpc_options: keepalive timeout 120s, PermitWithoutStream, otgrpc OpenTracingServerInterceptor + obs.ServerInterceptor chain (tracing first); shutdown: obs.ServeGRPC: registers health service, SIGTERM/SIGINT ->…

## Resources
### cache
- **memcached profile cache (hotel profiles)** `profile:cache:memc-hotels` [services/profile/server.go:108]: memcached@profile vps2 :11212, key=hotelId, value=JSON Hotel, no TTL
  - functions: ["GetProfiles in services/profile/server.go:108 (read: GetMulti), server.go:155 (write: Set per miss)"]; key_pattern: hotel id string (e.g. "1".."80") -> JSON of pb.Hotel; notes: unbounded Set: no TTL, no explicit expiry; a failed FindOne (err) marshals a nil *pb.Hotel to "null" and still…

### external_api
- **Consul agent API** `profile:ext:consul-agent` [registry/registry.go:87]: Consul registration/health check endpoint
  - host: consul agent on vps1 :8500 (config key consulAddress; flag -consuladdr override); target_service: consul; usage: service registration srv-profile + gRPC check every 5s; also used by frontend to resolve profile via consul-resolver
- **Jaeger agent (UDP)** `profile:ext:jaeger-agent` [tracing/tracer.go:34]: Jaeger span reporting endpoint (thrift compact UDP)
  - host: jaeger agent on mon 10.97.0.215:6831/udp (config key jaegerAddress; flag -jaegeraddr override); target_service: jaeger; usage: span reporting: otgrpc server interceptor + client spans memcached_get_profile and mongo_profile in GetProfiles; sampling 1%
- **memcached-profile** `profile:ext:profile-memcached` [services/profile/server.go:108]: memcached cache server for hotel profiles, GetMulti on request, Set per miss
  - env_var: config.json key ProfileMemcAddress (repo snapshot memcached-profile:11211, live unverified - config root-only); host: 127.0.0.1:11212 on vps2 (live loopback conns verified in earlier stage); target_service: memcached (4 instances), unit memcached@profile; timeout: 2s (MEMC_TIMEOUT default i…
- **mongodb-profile (profile-db)** `profile:ext:profile-mongo` [cmd/profile/db.go:166]: MongoDB profile-db connection: startup seed+index, per-miss FindOne
  - env_var: config.json key ProfileMongoAddress (repo snapshot mongodb-profile:27017, live value unverified - config root-only); host: vps3 10.97.0.164:27018 (live established conns vps2 -> vps3:27018 verified); target_service: mongodb (8 instances), instance mongod@profile

### log_source
- **journald hotel@profile** `profile:log:journal` [obs/metrics.go:88]: stdout zerolog -> journald via systemd hotel@profile
  - command: journalctl -u hotel@profile --no-pager; format: zerolog console writer, RFC3339 timestamp, no color, fields svc/caller, stdout -> journald via systemd; log_source_type: default (systemd captures stdout of /opt/hotel/current/bin/profile); records: startup (config read, DB connect, seed, memc…

### setting
- **hotel config.json** `profile:setting:config.json` [config.json:7]: central JSON config read at startup: port, IP, mongo + memcached addresses, consul/jaeger addresses
  - keys: ["consulAddress", "jaegerAddress", "ProfilePort", "ProfileIP", "ProfileMongoAddress", "ProfileMemcAddress"]; live_file: /etc/hotel/config.json (root-only, 1269 bytes - contents unverified to monitor user); repo_snapshot: config.json (ProfilePort=8081, ProfileMongoAddress=mongodb-profile:27017,…
- **profile.env + flags** `profile:setting:profile.env` [tune/setting.go:34]: per-service env file + CLI flags tuning log level, metrics port, memcache timeout, GC, tracing sample ratio
  - env_file: /etc/hotel/profile.env (80 bytes, root-only - contents unverified; each sibling service's .env is also 80 bytes); vars_read_by_profile_code: ["HOTEL_CONFIG (obs.ConfigPath, obs/lifecycle.go:66)", "METRICS_PORT (obs.Init, obs/metrics.go:92; no listener when unset - 9081 observed live)", "LO…

### table
- **profile-db.hotels** `profile:table:hotels` [cmd/profile/db.go:172]: only collection profile uses: 80 hotel profile docs, seeded at startup, read per cache miss
  - columns: ["id (string)", "name", "phoneNumber", "description", "address{streetNumber, streetName, city, state, country, postalCode, lat, lon}"]; db: profile-db on mongod@profile vps3 :27018 (config key ProfileMongoAddress; repo snapshot mongodb-profile:27017 unverified-live); functions: ["initialize…

## Dependencies
### framework
- **google.golang.org/grpc** `profile:dep:grpc` [go.mod:19]: gRPC framework: server + keepalive
  - declared: v1.56.3 (go.mod); running: unverified (binary version not checked; obs.Commit build flag unknown)

### library
- **github.com/bradfitz/gomemcache** `profile:dep:gomemcache` [go.mod:6]: memcached client: GetMulti/Set in GetProfiles
  - declared: v0.0.0-20230905024940-24af94b03874 (go.mod); running: unverified
- **github.com/hashicorp/consul/api** `profile:dep:consul-api` [go.mod:10]: Consul agent API client used by registry
  - declared: v1.26.1 (go.mod; replace hashicorp/consul => v1.15.7); running: unverified
- **github.com/mbobakov/grpc-consul-resolver** `profile:dep:consul-resolver` [go.mod:11]: consul gRPC name resolver (repo-shared; used by callers like frontend)
  - declared: v1.5.3 (go.mod); running: unverified; note: used by frontend to resolve srv-profile; profile itself only registers (consul/api), does not dial the resolver
- **github.com/prometheus/client_golang** `profile:dep:prometheus-client` [go.mod:14]: Prometheus client exposing /metrics on METRICS_PORT
  - declared: v1.17.0 (go.mod); running: unverified; note: client library only; no outbound system call
- **github.com/rs/zerolog** `profile:dep:zerolog` [go.mod:15]: structured logging to stdout
  - declared: v1.31.0 (go.mod); running: unverified
- **github.com/uber/jaeger-client-go** `profile:dep:jaeger-client` [go.mod:16]: Jaeger opentracing client, probabilistic sampling
  - declared: v2.30.0+incompatible (go.mod); running: unverified
- **go.mongodb.org/mongo-driver** `profile:dep:mongo-driver` [go.mod:17]: MongoDB driver: startup seed + FindOne reads
  - declared: v1.12.2 (go.mod); running: unverified
- **google.golang.org/protobuf** `profile:dep:protobuf` [go.mod:20]: protobuf runtime for profile service messages
  - declared: v1.31.0 (go.mod); running: unverified

# Service rate (Level 2)

Go gRPC rate service (:8084, metrics :9084): GetRates returns per-hotel rate plans; memcached-rate (rate:<hotelId>, TTL 45d) caches results in front of mongodb-rate (rate-db.inventory). Called only by search.

- code_folder: cmd/rate, services/rate; config: /etc/hotel/config.json (RatePort=8084, RateMongoAddress=mongodb-rate:27017 docker name, RateMemcAddress=memcached-rate:11211), /etc/hotel/rate.env (LOG_LEVEL, METRICS_PORT, GC, MEMC_TIMEOUT, JAEGER_SAMPLE_RATIO - live values root-only unverified); deploy…

## Entry points
### backend_route
- **GetRates** `rate:route:GetRates` [services/rate/proto/rate.proto:9]: gRPC Rate.GetRates(Request{hotelIds,inDate,outDate}) -> Result{ratePlans}; returns rate plans per hotel sorted by totalRate desc
  - method: grpc; path: rate.Rate/GetRates; handler: (*Server).GetRates in services/rate/server.go:92; caller: search service: s.rateClient.GetRates in services/search/server.go:148 (only caller in repo); port: 8084 gRPC
  - passes through: Server, registry
  - uses: memcached-rate (read), memcached-rate (call), MongoDB rate-db (call), rate-db.inventory (read)

## Components
### client
- **registry** `rate:comp:registry` [registry/registry.go:26]: Consul API client: registers/deregisters srv-rate and does gRPC health checks
  - class: registry.Client; register: srv-rate (uuid, IpAddr, Port) with 5s gRPC health check, 30m deregister-critical, registry.go:77; deregister: on Shutdown and on SIGTERM/SIGINT via obs.ServeGRPC
  - uses: Consul agent (call)
- **tracing** `rate:comp:tracing` [tracing/tracer.go:18]: Jaeger (opentracing) tracer: probabilistic sampler, reports spans to Jaeger agent
  - sample_ratio_default: 0.01 (1%), override JAEGER_SAMPLE_RATIO env; reporter: UDP to jaeger agent (LocalAgentHostPort = jaegerAddress), BufferFlushInterval 1s, LogSpans false; service_name: rate
  - uses: Jaeger agent (call)

### module
- **obs** `rate:comp:obs` [obs/metrics.go:86]: Shared observability package: zerolog logger, Prometheus metrics, gRPC interceptors, health service, mongo seed/client options
  - file: obs/ (package obs, shared by all hotel services); provides: obs.Init (zerolog stdout logger + /metrics listener on METRICS_PORT), obs.ServerOptions (otgrpc tracing interceptor + ServerInterceptor metrics/panic recovery), obs.ServeGRPC (health service + graceful shutdown), obs.SeedOnce (idempot…
- **tune** `rate:comp:tune` [tune/setting.go:80]: Env tuning + memcached client factory: LOG_LEVEL, GC, MEMC_TIMEOUT, NewMemCClient2
  - NewMemCClient2: builds gomemcache.Client from comma-separated host list, Timeout=MEMC_TIMEOUT (default 2s), MaxIdleConns=512; tune.Init: sets LOG_LEVEL (default info) and GC percent (default 100)

### service_class
- **Server** `rate:comp:Server` [services/rate/server.go:31]: rate.Server: gRPC server implementing Rate; owns MongoClient, MemcClient, Registry, Tracer; runs on :8084
  - class: rate.Server; fields: ["Tracer", "Port", "IpAddr", "MongoClient", "Registry", "MemcClient", "uuid"]; runs: Run() sets up keepalive, otgrpc server interceptor, optional TLS, registers srv-rate in consul, serves via obs.ServeGRPC; consul_name: srv-rate

## Resources
### cache
- **memcached-rate** `rate:cache:memcached` [services/rate/server.go:104]: memcached-rate cache; per-hotel key rate:<hotelId>, value = newline-joined JSON RatePlans; TTL 45 days
  - key_pattern: rate:<hotelId>; value: concatenated JSON per RatePlan separated by \n; ttl: 45 days (cacheTTL=45*24h, server.go:206); instance: memcached-rate on vps2 (live port 11211); getmulti: true; set_on_miss: async goroutine Set after loading from mongo (server.go:175); config_key: RateMemcAddres…

### config_file
- **config.json** `rate:cfg:config` [cmd/rate/main.go:24]: Hotel config.json (HOTEL_CONFIG): RatePort, RateMongoAddress, RateMemcAddress, RateIP, consulAddress, jaegerAddress
  - keys_read_by_rate: ["RatePort=8084", "RateMongoAddress=mongodb-rate:27017 (docker name)", "RateMemcAddress=memcached-rate:11211 (docker name)", "RateIP (absent in repo snapshot; live value unverified, root-only)", "consulAddress=consul:8500", "jaegerAddress=jaeger:6831"]; live_path: /etc/hotel/confi…

### external_api
- **Consul agent** `rate:ext:consul` [registry/registry.go:13]: Consul agent: service registration/deregistration and health checks
  - host: live consul = 10.97.0.126:8500 (vps1); repo config.json consulAddress=consul:8500 (docker name); config_key: consulAddress; actions: ["Agent().ServiceRegister at startup", "Agent().ServiceDeregister on shutdown", "5s gRPC health check on :8084"]; target_service: consul
- **Jaeger agent** `rate:ext:jaeger` [tracing/tracer.go:37]: Jaeger agent: trace span reporting (probabilistic sampling)
  - host: live jaeger = 10.97.0.215:6831/udp (mon); repo config.json jaegerAddress=jaeger:6831 (docker name); config_key: jaegerAddress; transport: UDP thrift compact to Jaeger agent; sample_ratio: 0.01 default (JAEGER_SAMPLE_RATIO); target_service: jaeger
- **MongoDB rate-db** `rate:ext:mongodb` [cmd/rate/db.go:122]: MongoDB connection to rate-db (mongodb-rate); reads inventory collection
  - host: live mongodb-rate = 10.97.0.164:27019 (vps3); repo config.json RateMongoAddress=mongodb-rate:27017 (docker name, unverified live value); config_key: RateMongoAddress; db: rate-db; uses: ["Find full collection on cache miss"]; target_service: mongodb (8 instances)
- **memcached-rate** `rate:ext:memcached` [cmd/rate/main.go:42]: gomemcache client to memcached-rate; GetMulti + Set of cached rate plans
  - host: live memcached-rate = 10.97.0.232:11211 (vps2); repo config.json RateMemcAddress=memcached-rate:11211; config_key: RateMemcAddress; client: tune.NewMemCClient2 (github.com/bradfitz/gomemcache); target_service: memcached (4 instances)

### log_source
- **journald hotel@rate** `rate:log:journald` [obs/metrics.go:88]: zerolog stdout logs captured by journald (unit hotel@rate)
  - format: zerolog console JSON-ish (stdout -> journald), level, caller, svc=rate; records: startup (config/DB/memcached/jaeger/consul init), per-request trace lines (memc hit/miss per hotelId), request failures, panics, graceful shutdown; command: journalctl -u hotel@rate; level_default: info (LOG_LEV…

### setting
- **rate.env** `rate:cfg:env` [tune/setting.go:32]: Env vars read at runtime: LOG_LEVEL, GC, MEMC_TIMEOUT, JAEGER_SAMPLE_RATIO, METRICS_PORT, TLS, DSB_GRPC_NETWORK
  - live_path: /etc/hotel/rate.env (root-only, unverified); keys: ["LOG_LEVEL (default info)", "GC (default 100)", "MEMC_TIMEOUT (default 2s)", "JAEGER_SAMPLE_RATIO (default 0.01)", "METRICS_PORT (9084; no /metrics listener when unset)", "TLS (off unless true/1/cipher)", "DSB_GRPC_NETWORK (only if RateI…

### table
- **rate-db.inventory** `rate:table:inventory` [cmd/rate/db.go:132]: MongoDB collection rate-db.inventory: seeded rate plans (RatePlan with RoomType); read on every memcached miss
  - columns: ["hotelId", "code", "inDate", "outDate", "roomType.{bookableRate,code,roomDescription,totalRate,totalRateInclusive}"]; db: rate-db; collection: inventory; functions: ["initializeDatabase in cmd/rate/db.go:29 — creates mongo client and seeds the collection (write)", "obs.SeedOnce in obs/seed…

## Dependencies
### framework
- **grpc** `rate:dep:grpc` [go.mod:19]: google.golang.org/grpc v1.56.3: gRPC transport/server
  - declared_version: go.mod: google.golang.org/grpc v1.56.3; running_version: unverified (binary /opt/hotel/current/bin/rate); role: gRPC server on :8084 + client interceptors

### library
- **consul/api** `rate:dep:consul-api` [go.mod:10]: github.com/hashicorp/consul/api v1.26.1: Consul agent API client
  - declared_version: go.mod: github.com/hashicorp/consul/api v1.26.1; running_version: unverified; role: service registration + health check
- **gomemcache** `rate:dep:gomemcache` [go.mod:6]: github.com/bradfitz/gomemcache: memcached client
  - declared_version: go.mod: github.com/bradfitz/gomemcache v0.0.0-20230905024940-24af94b03874; running_version: unverified; role: GetMulti + Set against memcached-rate; timeout MEMC_TIMEOUT (default 2s)
- **jaeger-client-go** `rate:dep:jaeger-client` [go.mod:16]: github.com/uber/jaeger-client-go v2.30.0: Jaeger tracer
  - declared_version: go.mod: github.com/uber/jaeger-client-go v2.30.0+incompatible; running_version: unverified; role: opentracing tracer reporting spans to Jaeger agent
- **mongo-driver** `rate:dep:mongo-driver` [go.mod:17]: go.mongodb.org/mongo-driver v1.12.2: MongoDB client for rate-db
  - declared_version: go.mod: go.mongodb.org/mongo-driver v1.12.2; running_version: unverified; role: connects rate-db; Find on inventory; command monitor -> mongo_op_duration_seconds
- **prometheus client_golang** `rate:dep:prom-client` [go.mod:14]: github.com/prometheus/client_golang v1.17.0: /metrics endpoint
  - declared_version: go.mod: github.com/prometheus/client_golang v1.17.0; running_version: unverified; role: /metrics listener + grpc/cache/mongo/business metrics
- **zerolog** `rate:dep:zerolog` [go.mod:15]: github.com/rs/zerolog v1.31.0: logging to stdout
  - declared_version: go.mod: github.com/rs/zerolog v1.31.0; running_version: unverified; role: structured logging to stdout (journald)

# Service recommendation (Level 2)

Go gRPC recommendation service (port 8085); ranks hotels by distance/rating/price from an in-memory map loaded once from mongodb-recommendation (vps3:27020).

- code_folder: cmd/recommendation, services/recommendation; config: /etc/hotel/config.json (RecommendPort=8085, RecommendMongoAddress=mongodb-recommendation:27017 per repo snapshot; RecommendIP absent from repo snapshot - unverified), /etc/hotel/recommendation.env (root-only); deploy_path: /opt/hotel/…

## Entry points
### backend_route
- **GetRecommendations** `recommendation:route:GetRecommendations` [services/recommendation/server.go:91]: gRPC handler returning recommended hotel IDs by require=dis|rate|price
  - protocol: grpc; service_name: Recommendation; method: GetRecommendations; request: Request{require, lat, lon}; response: Result{HotelIds[]}; logic: switch require: dis -> best by -geoindex.Distance (closer=better), rate -> best by HRate, price -> best by HPrice; default -> warn log + empty result. R…
  - passes through: Server

## Components
### client
- **registry** `recommendation:comp:registry` [registry:1]: consul client: Register/Deregister srv-recommendation on start/stop
  - talks_to: consul agent; usage: registry.NewClient(consuladdr) then Register(name=srv-recommendation, uuid, IpAddr, Port) on Run; Deregister(uuid) on Shutdown/obs.ServeGRPC signal; registered_name: srv-recommendation
  - uses: consul agent (call)

### module
- **obs** `recommendation:comp:obs` [obs/metrics.go:86]: shared observability: zerolog logging, /metrics listener, gRPC interceptors, mongo/seed helpers
  - role: Init(name) sets zerolog console writer to stdout (RFC3339, NoColor, svc label) + levelHook counting app_log_messages_total; starts /metrics HTTP listener on METRICS_PORT; ServerOptions chains otgrpc tracing + ServerInterceptor (grpc_server_requests_total, duration histogram, panics); ServeGRPC…
  - uses: jaeger agent (call), recommendation-db.recommendation (write)

### service_class
- **Server** `recommendation:comp:Server` [services/recommendation/server.go:28]: gRPC server struct; holds in-memory hotels map, loads once at startup
  - class: recommendation.Server; fields: hotels map[string]Hotel, uuid, Tracer, Port, IpAddr, MongoClient, Registry; Run: loads recommendations once into memory via loadRecommendations, registers srv-recommendation in consul (with IpAddr+Port), serves gRPC on :Port with otgrpc OpenTracing + obs interce…
  - uses: mongodb-recommendation (call), recommendation-db.recommendation (read)

## Resources
### config_file
- **config.json** `recommendation:setting:config.json` [config.json:18]: Service config file read at startup (port, mongo address, consul/jaeger addresses)
  - keys_read: ["consulAddress", "jaegerAddress", "RecommendPort", "RecommendMongoAddress", "RecommendIP"]; location: config.json at repo root (repo snapshot); live at /etc/hotel/config.json (HOTEL_CONFIG env) — root-only, values unverified; note: RecommendPort=8085 (repo snapshot), RecommendMongoAddres…

### external_api
- **consul agent** `recommendation:api:consul` [config.json:2]: Consul agent for service registration (vps1:8500)
  - env_var: consulAddress; host: 10.97.0.126:8500 (consul agent, vps1); port: 8500; target_service: consul; transport: http (agent API); usage: register/deregister srv-recommendation on start/stop; gRPC name resolution for clients (frontend); note: no per-request calls
- **jaeger agent** `recommendation:api:jaeger` [config.json:3]: Jaeger agent for distributed tracing (mon:6831)
  - env_var: jaegerAddress; host: 10.97.0.215:6831 (jaeger agent, mon); port: 6831; protocol: UDP (jaeger thrift compact); target_service: jaeger; usage: otgrpc server interceptor emits spans for GetRecommendations; client-side sampling per tracing.Init defaults; note: no per-request HTTP calls
- **mongodb-recommendation** `recommendation:api:mongodb` [config.json:19]: MongoDB instance for recommendation-db (vps3:27020)
  - env_var: RecommendMongoAddress; host: 10.97.0.164:27020 (mongodb-recommendation container name in config.json resolves to vps3); port: 27020; target_service: mongodb (8 instances) - mongod@recommendation; transport: mongodb wire; usage: startup seed + single full-collection Find into memory; no per-…

### log_source
- **journald (hotel@recommendation)** `recommendation:log:journald` [obs/metrics.go:88]: Service logs via zerolog to stdout -> journald unit hotel@recommendation
  - format: zerolog ConsoleWriter to stdout -> journald; RFC3339 timestamps, NoColor, svc=recommendation label, caller info; levelHook counts app_log_messages_total; path: journalctl -u hotel@recommendation (docker: not used, systemd unit); records: startup lines (config read, mongo connect, seed, jaege…

### setting
- **recommendation.env** `recommendation:setting:recommendation.env` [deploy:1]: Env file for hotel@recommendation (METRICS_PORT, HOTEL_CONFIG, log level, GC)
  - env_file: /etc/hotel/recommendation.env (root-only to monitor; contents unread - values below are inferred/verified elsewhere); known_keys: ["HOTEL_CONFIG=/etc/hotel/config.json (per L1 unit info)", "METRICS_PORT (live listener :9085 verified -> value 9085)", "LOG_LEVEL, GC, MEMC_TIMEOUT (tune packa…

### table
- **recommendation-db.recommendation** `recommendation:table:recommendation` [cmd/recommendation/db.go:76]: MongoDB collection of 80 seeded hotels (id/lat/lon/rate/price); read once at startup into memory
  - columns: ["hotelId (string)", "lat (float64)", "lon (float64)", "rate (float64)", "price (float64)"]; db: recommendation-db; index: hotelId (created by obs.SeedOnce, ascending); seed: 80 hotels (ids 1-80) hardcoded in cmd/recommendation/db.go; inserted only when collection is empty; functions: ["ini…

## Dependencies
### library
- **github.com/google/uuid** `recommendation:dep:uuid` [go.mod:7]: UUID generation for consul registration
  - declared_version: v1.4.0; imported_by: services/recommendation/server.go (uuid.New for consul instance id); running_version: unverified; role: consul instance UUID
- **github.com/grpc-ecosystem/grpc-opentracing** `recommendation:dep:grpc-opentracing` [go.mod:8]: OpenTracing gRPC interceptor
  - declared_version: v0.0.0-20180507213350-8e809c8a8645; imported_by: services/recommendation/server.go (otgrpc.OpenTracingServerInterceptor); running_version: unverified; role: OpenTracing gRPC interceptor bridging to Jaeger
- **github.com/hailocab/go-geoindex** `recommendation:dep:go-geoindex` [go.mod:9]: Geo distance (haversine)
  - declared_version: v0.0.0-20160127134810-64631bfe9711; imported_by: services/recommendation/server.go (geoindex.Distance for require=dis); running_version: unverified; role: haversine distance for distance-based recommendation
- **github.com/hashicorp/consul/api** `recommendation:dep:consul-api` [go.mod:10]: Consul API client
  - declared_version: v1.26.1; imported_by: registry (consul client); running_version: unverified; role: Consul agent API client for registration + resolution
- **github.com/opentracing/opentracing-go** `recommendation:dep:opentracing-go` [go.mod:13]: OpenTracing interface
  - declared_version: v1.2.0; imported_by: services/recommendation/server.go (opentracing.Tracer field); running_version: unverified; role: OpenTracing interface used by otgrpc + jaeger-client
- **github.com/prometheus/client_golang** `recommendation:dep:prometheus-client` [go.mod:14]: Prometheus client
  - declared_version: v1.17.0; imported_by: obs/metrics.go (promauto, promhttp); running_version: unverified; role: Prometheus /metrics exposition
- **github.com/rs/zerolog** `recommendation:dep:zerolog` [go.mod:15]: Structured logging
  - declared_version: v1.31.0; imported_by: obs/metrics.go, obs/seed.go, cmd/recommendation/main.go, services/recommendation/server.go, tune/setting.go; running_version: unverified; role: structured logging to stdout
- **github.com/uber/jaeger-client-go** `recommendation:dep:jaeger-client-go` [go.mod:16]: Jaeger client
  - declared_version: v2.30.0+incompatible; imported_by: tracing.Init; running_version: unverified; role: Jaeger tracer (spans emitted via otgrpc)
- **go.mongodb.org/mongo-driver** `recommendation:dep:mongo-driver` [go.mod:17]: MongoDB driver
  - declared_version: v1.12.2; imported_by: obs/seed.go (ClientOptions/MongoMonitor), cmd/recommendation/db.go (mongo.Connect), services/recommendation/server.go (bson, mongo); running_version: unverified (no live binary introspection); role: MongoDB driver
- **google.golang.org/grpc** `recommendation:dep:grpc` [go.mod:19]: gRPC framework
  - declared_version: v1.56.3; imported_by: services/recommendation/server.go (grpc, keepalive), obs/lifecycle.go; running_version: unverified; role: gRPC server + keepalive

# Service reservation (Level 2)

Go gRPC reservation service (vps2, :8087): MakeReservation + CheckAvailability via memcached@reserve (11213) + reservation-db on mongodb-reservation (27021)

- code_folder: cmd/reservation, services/reservation; config: /etc/hotel/config.json (root-only: ReservePort=8087, ReserveMongoAddress, ReserveMemcAddress, ReserveIP, consulAddress, jaegerAddress; live values unverified) + /etc/hotel/reservation.env (root-only: LOG_LEVEL/GC/MEMC_TIMEOUT); consul_name:…

## Entry points
### backend_route
- **CheckAvailability** `reservation:route:CheckAvailability` [services/reservation/server.go:224]: gRPC RPC to check which of many hotels have enough rooms for a date range; concurrent memcached+mongo checks
  - method: POST /reservation.Reservation/CheckAvailability; handler: (*Server).CheckAvailability; caller: frontend search flow (services/frontend/server.go:270); request_fields: customerName(ignored), hotelId[N], inDate, outDate, roomNumber; returns: Result{hotelId} - only hotels with capacity; note: u…
  - passes through: Server
  - uses: memcached reserve (11213) (read), reservation-db.number (read), reservation-db.reservation (read)
- **MakeReservation** `reservation:route:MakeReservation` [services/reservation/server.go:93]: gRPC RPC to book rooms: checks per-night capacity for one hotel, inserts one reservation doc per night
  - method: POST /reservation.Reservation/MakeReservation; handler: (*Server).MakeReservation; caller: frontend (services/frontend/server.go:688) on checkout path; request_fields: customerName, hotelId[1], inDate, outDate, roomNumber; returns: Result{hotelId} - empty list if any night over capacity; bus…
  - passes through: Server
  - uses: memcached@reserve (call), mongodb-reservation (call), memcached reserve (11213) (read), reservation-db.number (read), reservation-db.reservation (write)

## Components
### client
- **registry (consul client)** `reservation:comp:registry` [services/reservation/server.go:78]: registers srv-reservation in consul at startup, deregisters on shutdown
  - package: hotel/registry; service_name: srv-reservation; register: Registry.Register(name, uuid, IpAddr, Port) at server.go:78; deregister: Shutdown() and obs.ServeGRPC shutdown hook call Deregister; ip: from ReserveIP in config.json (unverified live)
  - uses: consul agent (call)
- **tracing (jaeger client)** `reservation:comp:tracing` [services/reservation/server.go:238]: jaeger tracer for service 'reservation'; spans for memcached and mongo sub-operations
  - package: hotel/tracing; init: tracing.Init('reservation', jaegerAddr) in main.go:54; address: jaegerAddress from config.json (unverified live); mon:6831 udp in repo snapshot; spans: explicit StartSpanFromContext in CheckAvailability: memcached_capacity_get_multi_number, mongodb_capacity_get_multi_nu…
  - uses: jaeger agent (call)

### module
- **initializeDatabase (startup seed)** `reservation:comp:dbInit` [cmd/reservation/db.go:26]: startup: connects to mongo, seeds reservation+number collections once, creates indexes
  - function: initializeDatabase(url); seeds: reservation collection: 1 doc (hotelId 4, 2015-04-09); number collection: 80 docs (hotels 1-80, 200/250/300 rooms by i%3); indexes_created: reservation{hotelId,inDate,outDate}, number{hotelId} (via obs.SeedOnce); behavior: SeedOnce only inserts when collecti…
  - uses: reservation-db.number (write), reservation-db.reservation (write)
- **obs (shared)** `reservation:comp:obs` [obs/metrics.go:86]: shared metrics, zerolog setup, gRPC interceptors, mongo command monitor, cache counters
  - package: hotel/obs; role: obs.Init('reservation') sets console stdout logger + /metrics on METRICS_PORT (9087); obs.ServeGRPC wraps listen + health; obs.SeedOnce does idempotent seed+index; obs.CacheResult/CacheMulti count memcached hits/misses/errors; obs.MongoMonitor times mongo commands; note: sh…
- **tune (env-driven settings)** `reservation:comp:tune` [tune/setting.go:96]: reads LOG_LEVEL, GC, MEMC_TIMEOUT from env; builds memcache client with 512 idle conns
  - package: hotel/tune; env_vars: LOG_LEVEL (default info, but unset->ERROR per setLogLevel quirk), GC (default 100), MEMC_TIMEOUT seconds (default 2); memc_client: NewMemCClient2(servers) - splits comma list, Timeout=MEMC_TIMEOUT s, MaxIdleConns=512; panics if no valid server; note: shared by all hote…

### service_class
- **Server** `reservation:comp:Server` [services/reservation/server.go:30]: gRPC server: implements both RPCs, holds mongo+memc clients, registers in consul
  - class: Server; fields: MongoClient, MemcClient, Registry, Tracer, Port, IpAddr; grpc_options: keepalive 120s, otgrpc.OpenTracingServerInterceptor, obs.ServerOptions, optional TLS (tls.GetServerOpt); listen: :8087 (ReservePort)

## Resources
### cache
- **memcached reserve (11213)** `reservation:cache:memc` [services/reservation/server.go:121]: per-night reserved-room counts + hotel capacities in memcached@reserve
  - instance: memcached@reserve (vps2, -p 11213 -m 128 -c 1024 per /etc/memcached-reserve.conf); key_patterns: ["<hotelId>_<inDate>_<outDate> = sum of number across that night's reservation docs (per-night counts)", "<hotelId>_cap = total room capacity"]; note: NO TTL set on any key - capacity values ar…

### config_file
- **/etc/hotel/config.json** `reservation:setting:config` [cmd/reservation/main.go:23]: shared JSON config: ports, addresses for mongo/memc/consul/jaeger
  - keys_read: ["ReserveMongoAddress", "ReserveMemcAddress", "ReservePort", "ReserveIP", "jaegerAddress", "consulAddress"]; note: file is root:hotel 0640 - unreadable to monitor user; live values unverified; repo config.json used as snapshot (also unverified for this service)

### external_api
- **consul agent** `reservation:api:consul` [cmd/reservation/main.go:61]: Consul agent on vps1:8500 for service registration
  - answers: calls; host: vps1 (10.97.0.126):8500; note: verified: ESTAB conn vps1->vps2:8087 (consul-resolved call); config.json consulAddress (root-only, unverified live); registry.NewClient main.go:61; Register server.go:78; target_service: consul
- **jaeger agent** `reservation:api:jaeger` [cmd/reservation/main.go:54]: Jaeger agent on mon:6831 (UDP compact) for spans
  - answers: calls; host: mon (10.97.0.215):6831/udp; note: jaegerAddress from config.json (root-only, unverified live); tracing.Init main.go:54; repo snapshot mon:6831; target_service: jaeger
- **memcached@reserve** `reservation:api:memc` [cmd/reservation/main.go:41]: memcached@reserve on vps2:11213
  - answers: calls; host: vps2 (10.97.0.232):11213; note: verified live: /etc/memcached-reserve.conf -p 11213; address from config.json ReserveMemcAddress (root-only, unverified); target_service: memcached (4 instances)
- **mongodb-reservation** `reservation:api:mongo` [cmd/reservation/db.go:55]: MongoDB reservation-db on vps3:27021
  - answers: calls; host: vps3 (10.97.0.164):27021; note: verified live: 3 ESTAB conns vps2->vps3:27021; uri from config.json ReserveMongoAddress (root-only, unverified); target_service: mongodb (8 instances)

### log_source
- **journald (hotel@reservation)** `reservation:log:journald` [obs/metrics.go:88]: service stdout captured by systemd journal
  - format: zerolog console writer to stdout (obs.Init), RFC3339 timestamps, NoColor, svc tag; note: all log lines go through zerolog; level from LOG_LEVEL env (default info; unset->ERROR quirk in tune.setLogLevel); path_or_command: journalctl -u hotel@reservation

### setting
- **/etc/hotel/reservation.env** `reservation:setting:env` [tune/setting.go:96]: per-service env file (systemd EnvironmentFile)
  - keys: LOG_LEVEL, GC, MEMC_TIMEOUT (via tune.Init); note: file is root:root 0644 but 209 bytes; contents unreadable as secret file; likely sets these three env vars

### table
- **reservation-db.number** `reservation:table:number` [cmd/reservation/db.go:74]: per-hotel room capacity (total rooms)
  - action: read; columns: ["hotelId", "numberOfRoom"]; database: reservation-db on mongodb-reservation (vps3:27021); functions: ["obs.SeedOnce write-seed (cmd/reservation/db.go:74)", "(*Server).MakeReservation read (server.go:168)", "(*Server).CheckAvailability read (server.go:271)"]; indexes: {hotelId…
- **reservation-db.reservation** `reservation:table:reservation` [services/reservation/server.go:98]: one document per hotel/night with reserved room count
  - action: read; columns: ["hotelId", "customerName", "inDate", "outDate", "number"]; database: reservation-db on mongodb-reservation (vps3:27021); functions: ["obs.SeedOnce write-seed (cmd/reservation/db.go:69)", "(*Server).MakeReservation read (server.go:136)", "(*Server).MakeReservation write (serve…

## Dependencies
### framework
- **google.golang.org/grpc** `reservation:dep:grpc` [go.mod:19]: gRPC framework
  - declared_version: v1.56.3; mismatch: unverified (binary build unknown)

### library
- **github.com/bradfitz/gomemcache** `reservation:dep:gomemcache` [go.mod:6]: Memcached client
  - declared_version: v0.0.0-20230905024940-24af94b03874; mismatch: unverified
- **github.com/google/uuid** `reservation:dep:uuid` [go.mod:7]: UUID for consul registration id
  - declared_version: v1.4.0; mismatch: unverified
- **github.com/hashicorp/consul/api** `reservation:dep:consul-api` [go.mod:10]: Consul API client (registration)
  - declared_version: v1.26.1 (replace consul v1.15.7); mismatch: unverified
- **github.com/mbobakov/grpc-consul-resolver** `reservation:dep:consul-resolver` [go.mod:11]: gRPC consul name resolver (used by callers)
  - declared_version: v1.5.3; mismatch: unverified; note: used by frontend to resolve srv-reservation via consul; reservation itself only registers
- **github.com/rs/zerolog** `reservation:dep:zerolog` [go.mod:15]: structured logger
  - declared_version: v1.31.0; mismatch: unverified
- **go.mongodb.org/mongo-driver** `reservation:dep:mongo-driver` [go.mod:17]: MongoDB driver
  - declared_version: v1.12.2; mismatch: unverified
- **opentracing + jaeger-client-go + otgrpc** `reservation:dep:opentracing` [go.mod:8]: distributed tracing stack
  - declared_version: opentracing-go v1.2.0, jaeger-client-go v2.30.0+incompatible, grpc-opentracing v0.0.0-20180507213350; mismatch: unverified
- **prometheus/client_golang** `reservation:dep:prometheus` [go.mod:14]: Prometheus metrics client
  - declared_version: v1.17.0; mismatch: unverified; note: metrics: grpc_server_requests_total, grpc_server_request_duration_seconds, cache_requests_total, mongo_op_duration_seconds, hotel_business_events_total, build_info, app_panics_total

# Service review (Level 2)

Go gRPC review service (port 8088): GetReviews returns per-hotel reviews from memcached (no TTL) backed by mongodb-review:27023 (db review-db, collection reviews).

- code_folder: cmd/review, services/review; config: /etc/hotel/config.json (ReviewPort=8088, ReviewMongoAddress, ReviewMemcAddress, ReviewIP, consulAddress, jaegerAddress; repo snapshot, live root-only), /etc/hotel/review.env; deploy_path: /opt/hotel/current/bin/review; systemd hotel@review.service; e…

## Entry points
### backend_route
- **GetReviews (gRPC)** `review:route:GetReviews` [services/review/proto/review.proto:8]: Only RPC: hotelId -> reviews for that hotel; called by frontend /review after user check.
  - handler: (*Server).GetReviews in services/review/server.go:111; method: gRPC /review.Review/GetReviews; only_caller: frontend /review HTTP handler (services/frontend/server.go:363-401, via initReviewClient('srv-review') consul discovery, server.go:134); request: hotelId; response: repeated ReviewCom…
  - passes through: Server, obs (metrics/interceptor)
  - uses: memcached hotel review cache (read)

## Components
### client
- **registry (consul client)** `review:comp:registry` [registry/registry.go:77]: Registers/deregisters srv-review with consul on start/exit.
  - check: gRPC check every 5s timeout 2s, DeregisterCriticalServiceAfter 30m (registry/registry.go:85-95); client: registry.NewClient(consulAddress) from config.json; registers name srv-review, id uuid, address from config ReviewIP (falls back to getLocalIP first non-loopback IPv4)
  - uses: consul agent (call)
- **tracing (jaeger client)** `review:comp:tracing` [tracing/tracer.go:18]: Jaeger tracer init (probabilistic 1% default) + otgrpc server interceptor + per-step client spans.
  - client: uber/jaeger-client-go; spans 'memcached_get_review' and 'mongo_review' in GetReviews; tracer reports to jaeger agent at jaegerAddress from config.json (flag -jaegeraddr overrides); reporting: udp 6831 to agent (mon host); BufferFlushInterval 1s, LogSpans false; sampling: probabilistic defaul…
  - uses: jaeger agent (call)

### middleware
- **obs (metrics/interceptor)** `review:comp:obs` [obs/interceptors.go:40]: Shared middleware: gRPC interceptor recovers panics -> codes.Internal, counts/times requests, logs failures; exports metrics on :9088.
  - functions: obs.ServerInterceptor (obs/interceptors.go:40) + obs.ServeGRPC/obs.Init("review"); also registers gRPC health service (Health/Check series live in metrics); metrics: grpc_server_requests_total + grpc_server_request_duration_seconds (method=/review.Review/GetReviews, /grpc.health.v1.Health…

### module
- **Startup DB init/seed** `review:comp:startup` [cmd/review/db.go:25]: On start: connect to review-db, seed reviews collection with 6 sample docs if empty, ensure hotelId index.
  - class: initializeDatabase(url) in cmd/review/db.go:25; behavior: mongo.Connect via obs.ClientOptions (adds Mongo command monitor); seeds 6 docs into review-db.reviews when empty via obs.SeedOnce(collection, newReviews, "hotelId") (30s ctx timeout); log.Fatal on seed error; log_bug: db.go:99 hardcode…
  - uses: MongoDB review-db (mongodb-review) (call), review-db.reviews (write)
- **tune (runtime tuning)** `review:comp:tune` [tune/setting.go:96]: Env-driven GC percent, zerolog level, memcached client timeout (used for the review memc client).
  - env: GC (default 100), LOG_LEVEL (default info; note: case-sensitive 'INFO'/'ERROR' accepted, 'info' works), MEMC_TIMEOUT (default 2s), plus JAEGER_SAMPLE_RATIO (tracing pkg); memcache_client: tune.NewMemCClient2(ReviewMemcAddress): Timeout=MEMC_TIMEOUT seconds (default 2), MaxIdleConns=512; panics …

### service_class
- **Server** `review:comp:Server` [services/review/server.go:38]: gRPC server: wires Mongo client, memcached client, consul registry, jaeger tracer; Run() starts listener and registration.
  - class: review.Server; embeds: pb.UnimplementedReviewServer; startup: Run() at server.go:51: grpc server with keepalive (120s timeout, PermitWithoutStream), optional tls.GetServerOpt(), obs.ServerOptions(otgrpc interceptor); listens :Port; registers srv-review in consul (uuid id); serves via obs.Serv…
  - uses: memcached-review (call), MongoDB review-db (mongodb-review) (call), review-db.reviews (read)

## Resources
### cache
- **memcached hotel review cache** `review:cache:reviews` [services/review/server.go:120]: memcached-review:11214, key=<hotelId>, value=JSON of reviews, no TTL (stale forever after first miss).
  - host: memcached-review (memcached@review on vps2, port 11214 per /etc/memcached-review.conf -m 64; live ESTAB 127.0.0.1:11214 verified); key_pattern: <hotelId> (raw hotel id string, e.g. "1"); note: ReviewMemcAddress in repo snapshot config.json is memcached-review:11211 (docker-style); live unit us…

### external_api
- **MongoDB review-db (mongodb-review)** `review:ext:mongodb` [cmd/review/db.go:84]: read/write of review-db.reviews on mongod@review.
  - calls: Find({hotelId}) (read) + InsertMany at startup seed (write, only when empty) + index create; env_var: config.json key ReviewMongoAddress -> mongodb://<value> (cmd/review/db.go:84); host: mongodb-review = 10.97.0.164:27023 (vps3, mongod@review); live ESTAB 10.97.0.232:58048->10.97.0.164:27023 …
- **consul agent** `review:ext:consul` [cmd/review/main.go:73]: Registers srv-review at startup, deregisters at exit; frontend resolves the service through it.
  - calls: ServiceRegister/ServiceDeregister via agent API :8500; gRPC health check every 5s, timeout 2s; env_var: config.json key consulAddress (flag -consuladdr overrides); host: 10.97.0.126:8500 (consul agent on vps1; address value itself root-only, unverified); live_value: unverified (root-only conf…
- **jaeger agent** `review:ext:jaeger` [cmd/review/main.go:66]: Traces (service name 'review') to jaeger agent, 1% sampling by default.
  - calls: traces reported udp 6831 (jaeger thrift compact); env_var: config.json key jaegerAddress (flag -jaegeraddr overrides); host: jaeger on mon 10.97.0.215 (agent port 6831/udp; address value root-only, unverified - mon runs jaeger per L1 host:mon); host_live: 10.97.0.215:6831/udp
- **memcached-review** `review:ext:memcached` [cmd/review/main.go:49]: Cache in front of Mongo: per-hotelId JSON, 2s default client timeout.
  - calls: Get(hotelId) on each request, Set(hotelId, json) on miss; env_var: config.json key ReviewMemcAddress (tune.NewMemCClient2 parses comma list); host: memcached-review = 10.97.0.232:11214 (vps2 local, memcached@review); live ESTAB 127.0.0.1:11214 verified; repo_value: memcached-review:11211 (con…

### log_source
- **journald (hotel@review)** `review:log:journald` [obs/interceptors.go:57]: All app logs go to journald via stdout; no file logs.
  - command: journalctl -u hotel@review (zerolog JSON to stdout, default level info per tune default); custom: default (systemd journal) with structured JSON log lines; app_log_messages_total{level} counters confirm levels error/info/panic are produced; format: zerolog JSON on stdout, captured by journa…

### setting
- **config.json (hotel config)** `review:setting:config` [config.json:10]: Review* keys + consulAddress/jaegerAddress; live file at /etc/hotel/config.json.
  - keys_used: ReviewPort, ReviewMongoAddress, ReviewMemcAddress, ReviewIP, consulAddress, jaegerAddress; live_location: /etc/hotel/config.json (root-only 0640 - live values unverified); path: config.json (repo snapshot); repo_values: ReviewPort=8088, ReviewMongoAddress=mongodb-review:27017, ReviewMemcA…
- **review.env** `review:setting:env` [cmd/review/main.go:22]: Per-service env file: log level, GC, memc timeout, jaeger sampling ratio.
  - env: GC, LOG_LEVEL, MEMC_TIMEOUT (tune/setting.go), JAEGER_SAMPLE_RATIO (tracing/tracer.go); HOTEL_CONFIG=/etc/hotel/config.json per unit env; live_values: unverified (root-only file); path: /etc/hotel/review.env (loaded by hotel@review.service)

### table
- **review-db.reviews** `review:table:reviews` [cmd/review/db.go:11]: Only collection: one document per review, seeded at startup when empty, hotelId index.
  - columns: ["reviewId", "hotelId", "name", "rating", "description", "images{url,default}"]; db: review-db on mongodb-review (mongod@review, vps3:27023; live ESTAB vps2->vps3:27023 verified); functions: initializeDatabase seeds 6 docs + creates hotelId index when collection empty (cmd/review/db.go:94-9…

## Dependencies
### framework
- **google.golang.org/grpc** `review:dep:grpc` [go.mod:19]: gRPC framework.
  - declared: v1.56.3 (go.mod:19); role: gRPC server + keepalive

### library
- **github.com/bradfitz/gomemcache** `review:dep:gomemcache` [go.mod:6]: Memcached client.
  - declared: v0.0.0-20230905024940 (go.mod:6); role: memcached client via tune.NewMemCClient2
- **github.com/rs/zerolog** `review:dep:zerolog` [go.mod:15]: Logging.
  - declared: v1.31.0 (go.mod:15); role: structured logging to stdout -> journald
- **go.mongodb.org/mongo-driver** `review:dep:mongo-driver` [go.mod:17]: MongoDB driver.
  - declared: v1.12.2 (go.mod:17); role: mongo driver; obs.ClientOptions adds command monitor
- **hashicorp/consul/api** `review:dep:consul-api` [go.mod:10]: Consul API client.
  - declared: v1.26.1 (go.mod:10) with replace consul -> v1.15.7 (go.mod:68); role: service registration + frontend-side name resolution
- **jaeger-client-go + opentracing** `review:dep:jaeger-client` [go.mod:16]: Distributed tracing.
  - declared: jaeger-client-go v2.30.0 (go.mod:16) + opentracing-go v1.2.0 (go.mod:13) + grpc-opentracing v0.0.0-20180507 (go.mod:8); role: spans to jaeger agent
- **prometheus/client_golang** `review:dep:promclient` [go.mod:14]: Prometheus client (obs package).
  - declared: v1.17.0 (go.mod:14); role: obs metrics on :9088

# Service search (Level 2)

Go gRPC search service (port 8082); coordinates geo + rate to return nearby hotels with rates.

- code_folder: cmd/search, services/search, obs, registry, tracing, dialer, tune, tls; deploy_path: /opt/hotel/current/bin/search (vps1); entry_point: yes; language: Go 1.18; last_change: dc01209 2026-12-03 (whole search service added: server.go, proto); logs: ["journald: journalctl -u hotel@search (z…

## Entry points
### backend_route
- **Nearby** `search:route:Nearby` [services/search/server.go:128]: gRPC RPC: given lat/lon + inDate/outDate, returns nearby hotelIds (union of geo.Nearby and rate.GetRates).
  - method: POST (gRPC unary); path: /search.Search/Nearby; handler: (*Server).Nearby in services/search/server.go:128; request: {lat float, lon float, inDate, outDate}; response: {hotelIds []string}; only_caller: frontend /hotels searchHandler (services/frontend/server.go:238) via consul name srv-searc…
  - passes through: Server, obs (interceptors/lifecycle)

## Components
### client
- **dialer (gRPC client conn)** `search:comp:dialer` [dialer/dialer.go:34]: dialer.Dial: builds outbound gRPC client conns (keepalive 120s, insecure unless TLS) with round-robin consul load-balancing + tracing interceptor.
  - package: dialer (hotel/dialer); Dial: grpc.WithKeepaliveParams(120s PermitWithoutStream), chains obs.ClientInterceptor (counts grpc_client_requests_total + grpc_client_request_duration_seconds), insecure unless tls.GetDialOpt() set; load_balancing: WithBalancer sets default service config round_robi…
- **registry (consul client)** `search:comp:registry` [registry/registry.go:13]: registry.Client: registers search as srv-search in consul (gRPC health check 5s) and resolves srv-geo/srv-rate for outbound dials.
  - class: registry.Client (wraps *consul.Client); talks_to: consul agent (consulAddress, default consul:8500 / vps1:8500); Register: registers id=uuid, name=srv-search, Address=SearchIP, gRPC check every 5s timeout 2s, DeregisterCriticalServiceAfter 30m; used_for_resolution: getGprcConn uses consul://%…

### module
- **obs (interceptors/lifecycle)** `search:comp:obs` [obs/interceptors.go:40]: Shared obs package: gRPC server interceptor (panic recovery, per-method metrics, failure logging) + graceful shutdown + /metrics listener.
  - package: obs (hotel/obs); role: applies to the Nearby RPC via obs.ServerOptions (tracing otgrpc + ServerInterceptor); ServerInterceptor: recovers panics->Internal, counts grpc_server_requests_total, observes grpc_server_request_duration_seconds, logs 'request failed' (method+code) on error; lifecycl…
- **tracing (jaeger)** `search:comp:tracing` [tracing/tracer.go:18]: tracing.Init: jaeger tracer, probabilistic sampler (1% default, JAEGER_SAMPLE_RATIO env), reports to jaeger agent.
  - package: tracing (hotel/tracing); talks_to: jaeger agent (jaegerAddress, default jaeger:6831 / mon:6831); sampler: probabilistic, default 0.01, overridable via JAEGER_SAMPLE_RATIO env (capped at 1.0); reporter: BufferFlushInterval 1s, LogSpans false; wired_into: otgrpc.OpenTracingServerInterceptor o…

### service_class
- **Server** `search:comp:Server` [services/search/server.go:28]: search.Server: holds geo+rate gRPC clients, runs the gRPC server, registers/deregisters with consul.
  - class: Server; fields: ["geoClient (geo.GeoClient)", "rateClient (rate.RateClient)", "uuid", "Tracer", "Port", "IpAddr", "ConsulAddr", "KnativeDns", "Registry *registry.Client"]; lifecycle: Run() builds grpc.Server with keepalive(120s)+obs.ServerOptions(otgrpc tracing), inits geo/rate clients, liste…
  - uses: consul agent (register + name resolution) (call), config.json (HOTEL_CONFIG) (read)

## Resources
### external_api
- **consul agent (register + name resolution)** `search:api:consul` [registry/registry.go:77]: Consul agent API on vps1:8500: service registration (srv-search) and gRPC service discovery for srv-geo/srv-rate.
  - env_var: consulAddress (config.json, repo snapshot consul:8500; live value unverified); host: vps1:8500 (consul agent on the same host, 10.97.0.126); use: register/deregister srv-search (5s gRPC check) + resolve srv-geo/srv-rate via consul:// resolver for outbound gRPC
- **jaeger agent (tracing)** `search:api:jaeger` [tracing/tracer.go:28]: Jaeger agent on mon:6831: receives spans for the search service (1% default sampling).
  - env_var: jaegerAddress (config.json, repo snapshot jaeger:6831; live value unverified); host: mon:6831 (10.97.0.215, jaeger compact thrift agent port); use: span reporting only (probabilistic sampling, 1% default via JAEGER_SAMPLE_RATIO)

### log_source
- **journald (stdout)** `search:log:journald` [obs/metrics.go:88]: search logs go to stdout and are captured by journald as unit hotel@search (zerolog, level via LOG_LEVEL env).
  - command: journalctl -u hotel@search; format: zerolog ConsoleWriter to stdout: RFC3339 timestamp, caller file:line, svc=search field, NoColor; captured by journald (unit hotel@.service, no StandardOutput override); records: startup config/jaeger/consul init lines, 'request failed' (method+code) from …

### setting
- **config.json (HOTEL_CONFIG)** `search:setting:config` [cmd/search/main.go:24]: Shared JSON config; search reads SearchPort, SearchIP, KnativeDomainName, consulAddress, jaegerAddress.
  - file: /etc/hotel/config.json (HOTEL_CONFIG env, unit hotel@.service; live values root:hotel 0640, unreadable — repo snapshot used, unverified); keys_read_by_search: SearchPort (repo snapshot 8082), SearchIP (absent from repo snapshot), KnativeDomainName (repo snapshot empty string), consulAddress (r…
- **search.env (per-service env file)** `search:setting:search-env` [deploy/systemd:1]: Per-service systemd EnvironmentFile for hotel@search (metrics port evidenced as 9082; other values unverified).
  - file: /etc/hotel/search.env (EnvironmentFile in hotel@.service; root-only, contents unverified); evidenced_keys: METRICS_PORT=9082 (listener on :9082 live-verified, and prometheus scrapes vps1:9082); possible_keys_unverified: LOG_LEVEL, JAEGER_SAMPLE_RATIO, SearchIP (tune/setting.go + tracing/tracer…

## Dependencies
### dependency
- **github.com/google/uuid** `search:dep:uuid` [go.mod:7]: google/uuid: per-instance ID for consul registration.
  - declared: v1.4.0 (go.mod); role: generates the service instance uuid used as the consul registration ID
- **github.com/hashicorp/consul/api** `search:dep:consul-api` [go.mod:10]: Consul Go API client: register/deregister srv-search and resolve srv-geo/srv-rate.
  - declared: api v1.26.1 (go.mod; replace github.com/hashicorp/consul => v1.15.7); role: consul agent API client: service registration + DNS/service resolution
- **github.com/mbobakov/grpc-consul-resolver** `search:dep:grpc-consul-resolver` [go.mod:11]: Consul gRPC name resolver (blank import in server.go) enabling consul:// dials to srv-geo/srv-rate.
  - declared: v1.5.3 (go.mod); role: consul:// resolver + round-robin balancer for outbound gRPC to srv-geo/srv-rate
- **github.com/prometheus/client_golang** `search:dep:prometheus-client` [go.mod:14]: Prometheus client: metrics exposed on :9082/metrics (scraped by prometheus job hotel).
  - declared: v1.17.0 (go.mod); role: Prometheus client: registers grpc_server/client, http, in-flight, panics, log, business metrics; /metrics on METRICS_PORT
- **github.com/rs/zerolog** `search:dep:zerolog` [go.mod:15]: zerolog: logging backend for search (stdout -> journald).
  - declared: v1.31.0 (go.mod); role: structured logging to stdout (journald); level via LOG_LEVEL; levelHook increments app_log_messages_total
- **github.com/uber/jaeger-client-go** `search:dep:jaeger-client` [go.mod:16]: Jaeger client (with opentracing-go + grpc-opentracing): distributed tracing for Nearby and downstream calls.
  - declared: v2.30.0+incompatible (go.mod); role: jaeger tracer/sampler/reporter; opentracing-go v1.2.0 + grpc-opentracing v0.0.0-20180507213350 bridge spans into gRPC
- **google.golang.org/grpc** `search:dep:grpc` [go.mod:19]: gRPC: transport for the Nearby RPC and outbound geo/rate gRPC clients.
  - declared: v1.56.3 (go.mod); role: gRPC server + client (transport for the Nearby RPC and outbound geo/rate calls)

# Service user (Level 2)

Go gRPC user/auth service (port 8086): single CheckUser RPC verifying username+sha256(password) against an in-memory user map loaded from user-db.user at startup

- code_folder: cmd/user, services/user; config: /etc/hotel/config.json (UserPort=8086, UserMongoAddress; live values root-only), /etc/hotel/user.env; deploy_path: /opt/hotel/current/bin/user; systemd hotel@user.service; entry_point: no (gRPC only); grants_metrics: 9086 /metrics; grpc_port: 8086; langu…

## Entry points
### backend_route
- **CheckUser** `user:route:CheckUser` [services/user/server.go:90]: gRPC /user.User/CheckUser: verifies username+password (sha256) against in-memory user map; returns bool correct
  - method: POST (gRPC unary); path: /user.User/CheckUser; handler: Server.CheckUser in services/user/server.go:90; request: Request{username, password}; response: Result{correct bool}; auth_path: yes (login); note: password is sha256-hashed in the handler, then compared to stored hash; never logged
  - passes through: Server
  - uses: user-db.user (read)

## Components
### client
- **registry.Client** `user:comp:registry` [registry/registry.go:87]: Consul registration client (hashicorp/consul/api): Register/Deregister srv-user with gRPC check
  - evidence: registry.go:87-95; registered at server.go:75 (name=srv-user, uuid, IpAddr, Port), deregister on Shutdown/serve close; target: consul agent :8500 (config key consulAddress; flag -consuladdr override); consul_name: srv-user; health_check: gRPC check 5s/2s
  - uses: Consul agent API (call)
- **tracing.Init (Jaeger)** `user:comp:tracing` [tracing/tracer.go:18]: Jaeger opentracing tracer, probabilistic sampling 1% default, reports spans to local agent
  - evidence: tracing/tracer.go:18; host from config.json jaegerAddress (flag -jaegeraddr override); sampler: probabilistic default 0.01, env JAEGER_SAMPLE_RATIO override (clamped to 1.0); report: UDP agent (thrift compact 6831); service_name: user
  - uses: Jaeger agent (UDP) (publish)

### module
- **initializeDatabase (seed)** `user:comp:seed` [cmd/user/db.go:19]: Startup seed: generates 501 test users (Cornell_0..Cornell_500, sha256(password)), connects Mongo, SeedOnce(user-db.user) + username index
  - func: initializeDatabase(url) in cmd/user/db.go:19; collection: user-db.user; seed_docs: 501 (i=0..500), username=Cornell_<i>, password=sha256(<i> x10); index: username (via obs.SeedOnce indexFields=[username]); obs_seed: obs.SeedOnce inserts only when collection empty (30s ctx); CreateOne username …
  - uses: mongodb-user (user-db) (call), user-db.user (write)
- **loadUsers** `user:comp:loadUsers` [services/user/server.go:109]: Startup loader: reads all user-db.user docs into an in-memory map[username]hash; runs once before serving
  - func: loadUsers(client *mongo.Client) map[string]string in services/user/server.go:109; called: from Run() when s.users==nil; collection: user-db.user; note: in-memory snapshot; changes to Mongo require a restart to take effect
  - uses: mongodb-user (user-db) (call), user-db.user (read)
- **obs (shared observability)** `user:comp:obs` [obs/metrics.go:86]: Shared package: zerolog, Prometheus metrics, gRPC interceptor chain, SeedOnce, MongoMonitor, lifecycle
  - functions_used: ["Init('user'): zerolog console to stdout + levelHook counter + /metrics on METRICS_PORT (obs/metrics.go:86)", "ConfigPath(): $HOTEL_CONFIG or ./config.json (obs/lifecycle.go)", "ServerOptions(otgrpc...): interceptor chain otgrpc tracing first then ServerInterceptor (metrics/panic->I…
- **tune (env tuning)** `user:comp:tune` [tune/setting.go:15]: Reads LOG_LEVEL/GC env at startup; no memcache client used by this service
  - called: main.go:19 tune.Init(); env_vars_read: ["LOG_LEVEL (unset->ErrorLevel; 'info'->InfoLevel)", "GC"]; note: user service has no memcached dependency, so tune.NewMemCClient is not invoked here (unlike profile)

### service_class
- **Server** `user:comp:Server` [services/user/server.go:27]: gRPC Server struct (pb.UnimplementedUserServer); Run() builds grpc.Server with keepalive+interceptors, registers in consul, listens on :Port
  - class: user.Server; fields: users map[string]string, uuid, Tracer, Registry, Port, IpAddr, MongoClient; run: obs.Exit(srv.Run()); keepalive Timeout 120s PermitWithoutStream; TLS via tls.GetServerOpt if set; consul_name: srv-user

## Resources
### external_api
- **Consul agent API** `user:ext:consul-agent` [registry/registry.go:87]: Consul registration/health-check endpoint for srv-user
  - host: consul agent on vps1 :8500 (config key consulAddress; flag -consuladdr override); target_service: consul; usage: Register/Deregister srv-user + gRPC check every 5s
- **Jaeger agent (UDP)** `user:ext:jaeger-agent` [tracing/tracer.go:34]: Jaeger span reporting endpoint (thrift compact UDP)
  - host: jaeger agent on mon 10.97.0.215:6831/udp (config key jaegerAddress; flag -jaegeraddr override); target_service: jaeger; usage: span reporting via otgrpc interceptor; sampling 1% default
- **mongodb-user (user-db)** `user:ext:user-mongo` [cmd/user/db.go:39]: MongoDB user-db connection: startup seed+index, one-shot load into memory
  - env_var: config.json key UserMongoAddress (repo snapshot mongodb-user:27017, live value unverified - config root-only); host: vps3 10.97.0.164:27022 (live ESTAB conns vps2->vps3:27022 verified); target_service: mongodb (8 instances), instance mongod@user; note: only startup activity; no runtime quer…

### log_source
- **journald hotel@user** `user:log:journal` [obs/metrics.go:88]: stdout zerolog -> journald via systemd hotel@user
  - command: journalctl -u hotel@user --no-pager; format: zerolog console writer, RFC3339 timestamp, fields svc/caller; stdout -> journald via systemd; type: default (systemd captures stdout of /opt/hotel/current/bin/user); records: startup (config read, DB connect, seed count, consul register) + Trace-…

### setting
- **hotel config.json** `user:setting:config.json` [config.json:24]: Central JSON config read at startup: port, IP, mongo address, consul/jaeger addresses
  - keys: ["UserPort", "UserIP", "UserMongoAddress", "consulAddress", "jaegerAddress"]; live_file: /etc/hotel/config.json (root:hotel 0640 - values unverified to monitor user); repo_snapshot: UserPort=8086, UserMongoAddress=mongodb-user:27017 (line 24-25); UserIP present (value masked in live); read: os…
- **user.env + flags** `user:setting:user.env` [tune/setting.go:34]: Per-service env file + CLI flags tuning log level, metrics port, GC, tracing
  - env_file: /etc/hotel/user.env (root-only, ~80 bytes like siblings - contents unverified); env_vars_read: ["HOTEL_CONFIG (obs.ConfigPath)", "METRICS_PORT (obs.Init; 9086 observed live)", "LOG_LEVEL (tune.Init)", "GC (tune.Init)"]; cli_flags: ["-jaegeraddr (default from config.json)", "-consuladdr (de…

### table
- **user-db.user** `user:table:user` [cmd/user/db.go:49]: Only collection user uses: 501 seeded user docs {username, password=sha256}, read once at startup into memory
  - columns: ["username (string)", "password (string, sha256 hex)"]; db: user-db on mongod@user vps3 :27022 (config key UserMongoAddress; repo snapshot mongodb-user:27017, live conn verified vps2->vps3:27022); index: username (created by SeedOnce); seed_docs: 501 (Cornell_0..Cornell_500); functions: ["i…

## Dependencies
### framework
- **google.golang.org/grpc** `user:dep:grpc` [go.mod:19]: gRPC framework: server + keepalive
  - declared: v1.56.3 (go.mod); running: unverified; usage: gRPC server + keepalive

### library
- **github.com/google/uuid** `user:dep:uuid` [go.mod:7]: UUID for consul instance id
  - declared: v1.4.0 (go.mod); running: unverified; usage: uuid for consul registration instance id
- **github.com/grpc-ecosystem/grpc-opentracing** `user:dep:grpc-opentracing` [go.mod:8]: opentracing gRPC interceptor wrapping
  - declared: v0.0.0-20180507213350-8e809c8a8645 (go.mod); running: unverified; usage: otgrpc.OpenTracingServerInterceptor in Server.Run
- **github.com/hashicorp/consul/api** `user:dep:consul-api` [go.mod:10]: Consul agent API client used by registry
  - declared: v1.26.1 (go.mod; replace hashicorp/consul => v1.15.7); running: unverified; usage: registry Register/Deregister srv-user
- **github.com/prometheus/client_golang** `user:dep:prometheus-client` [go.mod:14]: Prometheus client exposing /metrics on METRICS_PORT
  - declared: v1.17.0 (go.mod); running: unverified; note: client library only; /metrics on 9086
- **github.com/rs/zerolog** `user:dep:zerolog` [go.mod:15]: Structured logging to stdout
  - declared: v1.31.0 (go.mod); running: unverified; usage: structured logging to stdout (zerolog/log)
- **github.com/uber/jaeger-client-go** `user:dep:jaeger-client` [go.mod:16]: Jaeger opentracing client, probabilistic sampling
  - declared: v2.30.0+incompatible (go.mod); running: unverified; usage: tracer Init in main.go:50
- **go.mongodb.org/mongo-driver** `user:dep:mongo-driver` [go.mod:17]: MongoDB driver: startup seed + one-shot load
  - declared: v1.12.2 (go.mod); running: unverified; usage: startup seed + loadUsers Find

# Service memcached (4 instances) (Level 2)

4 memcached@<name> instances on vps2 (rate 11211, profile 11212, reserve 11213, review 11214) caching the corresponding Go services.

- code_folder: none (third-party); config: one file per instance /etc/memcached-<name>.conf (no includes); custom template unit /etc/systemd/system/memcached@.service (ExecStart runs memcached in foreground with flags from conf, Restart=on-failure RestartSec=2); deploy_path: /usr/bin/memcached (deb 1.…

## Resources
### config_file
- **memcached configs + template unit (vps2)** `memcached:res:config` [/etc/systemd/system/memcached@.service:1]: 4 flat per-instance flag files, no includes, consumed by custom systemd template that runs memcached in foreground
  - files: /etc/memcached-{profile,rate,reserve,review}.conf - one per instance, NO includes; each holds the full flag set: -p <port>, -l 0.0.0.0, -U 0, -m <64|128>, -c 1024, -t 2, -u memcache; unit: custom template /etc/systemd/system/memcached@.service: ExecStart=/bin/sh -c 'exec /usr/bin/memcached $(…

### listener
- **profile cache listener :11212** `memcached:listener:11212` [/etc/memcached-profile.conf:1]: memcached@profile on vps2, 0.0.0.0:11212, TCP, no auth/TLS, 128MB
  - auth: none; bind: 0.0.0.0 (ss verified); instance: memcached@profile; no_tls: true; protocol: memcached binary/text over TCP
- **rate cache listener :11211** `memcached:listener:11211` [/etc/memcached-rate.conf:1]: memcached@rate on vps2, 0.0.0.0:11211, TCP, no auth/TLS, 128MB
  - auth: none; bind: 0.0.0.0 (ss verified); instance: memcached@rate; no_tls: true; protocol: memcached binary/text over TCP
- **reservation cache listener :11213** `memcached:listener:11213` [/etc/memcached-reserve.conf:1]: memcached@reserve on vps2, 0.0.0.0:11213, TCP, no auth/TLS, 128MB
  - auth: none; bind: 0.0.0.0 (ss verified); instance: memcached@reserve; no_tls: true; protocol: memcached binary/text over TCP
- **review cache listener :11214** `memcached:listener:11214` [/etc/memcached-review.conf:1]: memcached@review on vps2, 0.0.0.0:11214, TCP, no auth/TLS, 64MB (smallest instance)
  - auth: none; bind: 0.0.0.0 (ss verified); instance: memcached@review; no_tls: true; protocol: memcached binary/text over TCP

### log_source
- **memcached journald logs (4 units)** `memcached:log:journald` [/etc/systemd/system/memcached@.service:7]: stderr of the 4 foreground units -> journald; default verbosity; no dedicated log file
  - format: plain text lines: startup (version, listening addr), warnings (e.g. item too large, client errors); NO per-request logging by design in memcached 1.6; path: journalctl -u memcached@profile | -u memcached@rate | -u memcached@reserve | -u memcached@review; rotation: journald-managed (no logrot…

### setting
- **non-default memcached flags** `memcached:res:settings` [/etc/memcached-rate.conf:1]: -U 0 (UDP off), -m 128/64, -u memcache, -t 2; -l 0.0.0.0 and -c 1024 match upstream defaults
  - -l 0.0.0.0: explicit bind on all interfaces; man page 1.6 default is INADDR_ANY, so same effective behavior (NOT a hardening change); -m: 128 MB for rate/profile/reserve, 64 MB for review; default is 64 MB; -t 2: 2 worker threads; default 0 (all cores); -u memcache: runs as unprivileged user memcach…

# Service mongodb (8 instances) (Level 2)

8 single-node MongoDB 8.0.38 instances on vps3 (one per hotel service, ports 27017-27024), auth on, 100M WT cache each, file logs rotated daily (7 kept).

- bind: 0.0.0.0 (all interfaces; default for this version is loopback-only); code_folder: none (third-party); config: /etc/mongod-<name>.conf (8 per-instance files, no includes); canonical managed copies at /etc/hotel-infra/mongod/<name>.conf (identical to repo deploy/mongod/<name>.conf, verified by d…

## Entry points
### listener
- **mongod@attractions listener :27024** `mongodb:listener:27024` [deploy/mongod/attractions.conf:12]: MongoDB wire listener for attractions db (0.0.0.0:27024).
  - auth: enabled; bind: 0.0.0.0; caller: svc:attractions (vps2) - 3 established conns -> vps3:27024 observed 2026-12-03 (evidence also in svc:attractions talks_to edge); dbPath: /var/lib/mongodb-attractions; instance: attractions; log: /var/log/mongodb/attractions.log (18M at observation); port: 27024;…
- **mongod@geo listener :27017** `mongodb:listener:27017` [deploy/mongod/geo.conf:12]: MongoDB wire listener for geo db (0.0.0.0:27017).
  - auth: enabled; bind: 0.0.0.0; caller: svc:geo (vps2) - 3 established conns vps2:34098/34100/34110 -> vps3:27017 observed 2026-12-03; dbPath: /var/lib/mongodb-geo; instance: geo; log: /var/log/mongodb/geo.log (37M at observation); port: 27017; wt_cache: 100M
- **mongod@profile listener :27018** `mongodb:listener:27018` [deploy/mongod/profile.conf:12]: MongoDB wire listener for profile db (0.0.0.0:27018).
  - auth: enabled; bind: 0.0.0.0; caller: svc:profile (vps2) - 3 established conns -> vps3:27018 observed 2026-12-03; dbPath: /var/lib/mongodb-profile; instance: profile; log: /var/log/mongodb/profile.log (18M at observation); port: 27018; wt_cache: 100M
- **mongod@rate listener :27019** `mongodb:listener:27019` [deploy/mongod/rate.conf:12]: MongoDB wire listener for rate db (0.0.0.0:27019).
  - auth: enabled; bind: 0.0.0.0; caller: svc:rate (vps2) - 3 established conns -> vps3:27019 observed 2026-12-03; dbPath: /var/lib/mongodb-rate; instance: rate; log: /var/log/mongodb/rate.log (18M at observation); port: 27019; wt_cache: 100M
- **mongod@recommendation listener :27020** `mongodb:listener:27020` [deploy/mongod/recommendation.conf:12]: MongoDB wire listener for recommendation db (0.0.0.0:27020).
  - auth: enabled; bind: 0.0.0.0; caller: svc:recommendation (vps2) - 3 established conns -> vps3:27020 observed 2026-12-03; dbPath: /var/lib/mongodb-recommendation; instance: recommendation; log: /var/log/mongodb/recommendation.log (18M at observation); port: 27020; wt_cache: 100M
- **mongod@reservation listener :27021** `mongodb:listener:27021` [deploy/mongod/reservation.conf:12]: MongoDB wire listener for reservation db (0.0.0.0:27021).
  - auth: enabled; bind: 0.0.0.0; caller: svc:reservation (vps2) - 3 established conns -> vps3:27021 observed 2026-12-03; also job:db-maintenance (hourly upkeep as maint user) and job:hotel-backup (mongodump as backup user); dbPath: /var/lib/mongodb-reservation (24M, largest data dir); instance: reserva…
- **mongod@review listener :27023** `mongodb:listener:27023` [deploy/mongod/review.conf:12]: MongoDB wire listener for review db (0.0.0.0:27023).
  - auth: enabled; bind: 0.0.0.0; caller: svc:review (vps2) - 3 established conns -> vps3:27023 observed 2026-12-03; dbPath: /var/lib/mongodb-review; instance: review; log: /var/log/mongodb/review.log (18M at observation); port: 27023; wt_cache: 100M
- **mongod@user listener :27022** `mongodb:listener:27022` [deploy/mongod/user.conf:12]: MongoDB wire listener for user db (0.0.0.0:27022).
  - auth: enabled; bind: 0.0.0.0; caller: svc:user (vps2) - 3 established conns -> vps3:27022 observed 2026-12-03; dbPath: /var/lib/mongodb-user; instance: user; log: /var/log/mongodb/user.log (18M at observation); port: 27022; wt_cache: 100M

## Resources
### config_file
- **per-instance mongod configs** `mongodb:cfg:instances` [deploy/mongod/geo.conf:1]: 8 flat YAML configs, one per instance, managed by infra-sync from /etc/hotel-infra.
  - common: dbPath /var/lib/mongodb-<name>; WT cache 100M; log file /var/log/mongodb/<name>.log (append, reopen); port 27017-27024; bindIp 0.0.0.0; authorization enabled; profiling off / 100ms threshold; includes: none (flat YAML); live: /etc/mongod-<name>.conf (8 files, mongod --config); managed: /etc/…

### data_dir
- **data directories** `mongodb:data:dirs`: One WiredTiger data dir per instance under /var/lib/mongodb-*.
  - dirs: /var/lib/mongodb-{geo,profile,rate,recommendation,reservation,user,review,attractions} (owner mongodb); sizes_2026_12_03: reservation 24M (largest, actively written), geo 0.5M, recommendation 0.5M, review 0.5M, rate 0.5M, user 0.5M, profile 0.6M, attractions 0.6M

### log_source
- **system log files** `mongodb:log:system` [deploy/mongod/geo.conf:7]: One file per instance in /var/log/mongodb/, logRotate reopen, rotated daily (7 kept).
  - format: single-line JSON {t, s, c, msg, ...} (default v8 format); path: /var/log/mongodb/<name>.log (8 files, owner mongodb, 18-37MB each at 2026-12-03; geo.log largest); records: startup/shutdown, connections, slow ops >100ms, errors/warnings; no per-request access log by design; rotation: /etc/log…

### setting
- **non-default settings** `mongodb:set:nondefaults` [deploy/mongod/geo.conf:13]: Non-defaults vs v8.0 (checked against official v8.0 config-options docs): 0.0.0.0 bind, auth on, 100M WT cache, file logging, reopen rotation.
  - at_default: operationProfiling.mode=off, slowOpThresholdMs=100, logLevel unset (=info); slow ops >100ms still logged at info level by default; files: /etc/mongod-<name>.conf (all 8); non_default: bindIp 0.0.0.0 (default 127.0.0.1); authorization enabled (default off); WiredTiger cache_size=100M (def…

# Service hotel-traffic (Level 2)

Continuous synthetic load generator on mon (python3, /opt/hotel-traffic/hotel-traffic.py) hitting http://vps1 at 15 RPS; sim_* metrics on :9300 scraped by Prometheus job 'traffic'

- code_folder: none (third-party); config: systemd hotel-traffic.service: HOTEL_URL=http://vps1, TRAFFIC_RPS=15, METRICS_PORT=9300; TRAFFIC_WORKERS=8 and JOURNEY_EVERY_S=10 left at script defaults; deploy_path: /opt/hotel-traffic/hotel-traffic.py (python3, 192-line stdlib-only script, not in repo, mti…

## Entry points
### listener
- **metrics HTTP endpoint :9300** `hotel-traffic:listener:9300` [/opt/hotel-traffic/hotel-traffic.py:192]: GET /metrics only; serves sim_* counters (ThreadingHTTPServer, 0.0.0.0:9300); HTTP access logging explicitly suppressed
  - bind: 0.0.0.0:9300 (METRICS_PORT env, set in systemd unit); serves: GET /metrics -> sim_actions_total{action}, sim_action_latency_seconds_sum{action}, sim_action_failures_total{action,reason}; 404 for any other path; access_log: suppressed (Metrics.log_message is a no-op, line 184) - non-default vs …

## Components
### client
- **call() HTTP client** `hotel-traffic:comp:call` [/opt/hotel-traffic/hotel-traffic.py:35]: urllib request to BASE+path?params with 10s timeout; every attempt counted as action + latency; failures counted by (action, reason) where reason is http_<code> or exception class name
  - timeout: TIMEOUT=10s; user_agent: hotel-traffic/1.0; counters: in-memory dicts actions/failures/latency_sum under a lock - reset on process restart (so counter resets are normal after restart); note: credentials sent in query string (same pattern as real users via nginx)

### module
- **journeys thread (login -> search -> book)** `hotel-traffic:comp:journeys` [/opt/hotel-traffic/hotel-traffic.py:152]: One daemon thread runs a full user journey every 10s: POST /user then GET /hotels then POST /reservation (skips rest if login fails)
  - interval: JOURNEY_EVERY_S default 10 (env not set in unit -> default); flow: login() is None -> continue (no journey); else search() + reserve()
- **worker threads (mixed workload)** `hotel-traffic:comp:worker` [/opt/hotel-traffic/hotel-traffic.py:143]: 8 daemon threads issue the DeathStarBench mixed workload at 15 RPS: 60% GET /hotels, 39% GET /recommendations, 0.5% POST /user, 0.5% POST /reservation, plus ~3% abandoned (30ms-timeout) and ~2% bot/4xx-noise requests
  - rate: RATE=TRAFFIC_RPS=15 shared across WORKERS=TRAFFIC_WORKERS=8 threads (per-thread gap = workers/rate); mix: mixed() line 121: n<0.03 impatient() (GET /hotels, 30ms timeout, counted as 'abandoned', never a failure); n<0.05 bot() (BOT_PATHS: /wp-login.php, /.env, /favicon.ico, /robots.txt, /admin,…

## Resources
### config_file
- **/opt/hotel-traffic/hotel-traffic.py** `hotel-traffic:config:script` [/opt/hotel-traffic/hotel-traffic.py:1]: The whole program: 192-line stdlib-only Python script (no package, no includes, no repo copy); mtime 2026-12-02
  - includes: none - single file; not_in_repo: true; permissions: root:root 755, runs as user traffic
- **hotel-traffic.service** `hotel-traffic:config:unit` [/etc/systemd/system/hotel-traffic.service:1]: Systemd unit: User=traffic, env HOTEL_URL=http://vps1 TRAFFIC_RPS=15 METRICS_PORT=9300, Restart=on-failure, journal output
  - env_set: HOTEL_URL, TRAFFIC_RPS, METRICS_PORT; env_not_set: TRAFFIC_WORKERS (default 8), JOURNEY_EVERY_S (default 10); output: StandardOutput=journal, StandardError=inherit (both journal); verified: systemctl show: ActiveState=active, NRestarts=0, User=traffic

### log_source
- **journalctl -u hotel-traffic** `hotel-traffic:log:journald` [/etc/systemd/system/hotel-traffic.service:7]: Only log channel: journald (systemd default). Script itself logs nothing; only Python tracebacks from dead daemon threads or startup errors appear here
  - custom: non-default only in that the :9300 HTTP access log is explicitly suppressed (log_message no-op, line 184); format: journald (default; no StandardOutput override); gaps: no per-request logging by design (sim_action_failures_total metric covers every failure); two real gaps remain: (1) worker/…

### setting
- **environment (set + defaults)** `hotel-traffic:setting:env` [/opt/hotel-traffic/hotel-traffic.py:14]: Set in unit: HOTEL_URL=http://vps1, TRAFFIC_RPS=15, METRICS_PORT=9300; left at script defaults: TRAFFIC_WORKERS=8, JOURNEY_EVERY_S=10
  - locations: HOTEL_URL/TRAFFIC_RPS/METRICS_PORT: /etc/systemd/system/hotel-traffic.service; TRAFFIC_WORKERS/JOURNEY_EVERY_S: not set -> defaults at script lines 16-17; values: no secrets involved

## Dependencies
### library
- **Python 3 stdlib (urllib, http.server, threading)** `hotel-traffic:dep:urllib` [/opt/hotel-traffic/hotel-traffic.py:6]: Pure stdlib; no third-party packages, no requirements file
  - runtime: system python3 (Ubuntu 24.04, 3.12) - interpreter version not separately verified

# Service alertmanager (Level 2)

Alertmanager on mon (:9093), alerting target of prometheus.

- config: /etc/prometheus/alertmanager.yml (Debian default path compiled into binary, verified via strings; no --config.file flag; single flat file, no includes); data_dir: /var/lib/prometheus/alertmanager (nflog, silences); known_weak_spot: AlertmanagerNotificationsFailing alert (reason=clientError, …

## Entry points
### listener
- **HTTP listener :9093** `alertmanager:listener:9093`: Alertmanager HTTP API + web UI on 0.0.0.0:9093 (v1/v2 API: alerts, silences, status, metrics)
  - bind: *:9093 (ss -tlnp); protocol: http; used_by: prometheus alerting push (POST /api/v2/alerts), prometheus scrape job 'alertmanager', humans for silences UI; auth: none (binds all interfaces, no TLS)

## Components
### client
- **vpsmon webhook receiver** `alertmanager:client:vpsmon-webhook`: Sends alert groups (and resolutions) via HTTP webhook to vpsmon at 127.0.0.1:8080/api/alertmanager
  - url: http://127.0.0.1:8080/api/alertmanager; send_resolved: true; auth: authorization.credentials_file (file /etc/prometheus/vpsmon-alert-token, masked); failure_signal: Prometheus rule 'AlertmanagerNotificationsFailing' (seen pending, reason=clientError, integration=webhook) fires when this webhook…

## Resources
### config_file
- **alertmanager.yml** `alertmanager:config:alertmanager.yml` [/etc/prometheus/alertmanager.yml]: Entire alerting config: one route -> receiver vpsmon -> webhook to vpsmon; no includes, no templates referenced
  - path: /etc/prometheus/alertmanager.yml; includes: none (alertmanager.yml has no file-include mechanism); sets: ["route.receiver=vpsmon", "route.group_wait=30s", "route.group_interval=5m", "route.repeat_interval=4h", "no group_by (comment: all alerts one group so related alerts reach the same investi…

# Service blackbox-exporter (Level 2)

Prometheus black-box prober v0.24.0 (mon :9115, unit prometheus-blackbox-exporter.service); Prometheus job=blackbox pulls /probe (file_sd probes.yml) -> prober dials vps1: 4 HTTP-2xx probes via nginx :80 + consul 8500 tcp

- code_folder: none (third-party); config: /etc/prometheus/blackbox.yml (single file, no includes, no log.level/log.format overrides -> defaults); deploy_path: /usr/bin/prometheus-blackbox-exporter; entry_point: yes; logs: ["journalctl -u prometheus-blackbox-exporter (journald, default level)"]; metri…

## Entry points
### listener
- **/probe HTTP listener (:9115)** `blackbox-exporter:listener:9115` [/etc/prometheus/prometheus.yml:74]: HTTP :9115 /probe — Prometheus pulls this with module+target query params; the prober then dials the external target itself
  - endpoint: /probe (metrics_path), queried by Prometheus with __param_target and __param_module (relabel_configs map target/module to query params and rewrite __address__ to localhost:9115); http: yes; port: 9115; socket: *:9115 (all interfaces, ss -tlnp verified); triggered_by: Prometheus job=blackbo…

## Components
### route_rule
- **module http_2xx** `blackbox-exporter:comp:http_2xx` [/etc/prometheus/blackbox.yml:2]: HTTP prober module: expect status 200, body must be non-empty, 5s timeout
  - fail_if_body_not_matches_regexp: ['.+'] (line 7); prober: http; timeout: 5s (line 4); valid_status_codes: [200] (line 6)
- **module tcp_connect** `blackbox-exporter:comp:tcp_connect` [/etc/prometheus/blackbox.yml:8]: TCP prober module: plain connect + 3s timeout, used for consul :8500
  - prober: tcp; timeout: 3s (line 10)

## Resources
### config_file
- **blackbox.yml (modules)** `blackbox-exporter:cfg:blackbox.yml` [/etc/prometheus/blackbox.yml:1]: Module definitions: http_2xx (http prober, 5s, 200-only, body must match .+) and tcp_connect (tcp prober, 3s)
  - includes: none (no include/include_dir directives; grep verified); path: /etc/prometheus/blackbox.yml

### log_source
- **journald log (prometheus-blackbox-exporter)** `blackbox-exporter:log:journal` [/usr/lib/systemd/system/prometheus-blackbox-exporter.service]: journald via systemd, default level; probe results live in metrics not logs
  - format: default (log.level info, log.format logfmt — no overrides in unit or config; StandardOutput=journal); path: journalctl -u prometheus-blackbox-exporter; records: startup/config load and any prober errors; probe outcomes are NOT logged here — they are emitted as Prometheus metrics (probe_succe…

### setting
- **http_2xx status/body rules** `blackbox-exporter:setting:http_2xx` [/etc/prometheus/blackbox.yml:6]: http_2xx accepts only status 200 and requires a non-empty body (regexp .+)
  - file: /etc/prometheus/blackbox.yml; setting: modules.http_2xx.http.valid_status_codes=[200], fail_if_body_not_matches_regexp=['.+']
- **prober timeouts** `blackbox-exporter:setting:timeouts` [/etc/prometheus/blackbox.yml:4]: Per-module probe timeouts (5s http, 3s tcp) set in blackbox.yml
  - file: /etc/prometheus/blackbox.yml; non_default: yes (module timeouts; default http module timeout is 5s so http_2xx matches built-in, tcp_connect 3s is custom); setting: modules.http_2xx.timeout=5s; modules.tcp_connect.timeout=3s

# Service node-exporter (Level 2)

prometheus-node-exporter 1.7.0 on all four hosts (:9100), identical config, systemd+processes collectors on

- code_folder: none (third-party); logs: ["journalctl -u prometheus-node-exporter (journald, info level, no file logs)"]; metrics: prometheus job=node, all 4 targets up (vps1/vps2/vps3:9100, localhost:9100 on mon); ports: 9100 on vps1, vps2, vps3, mon; role: node metrics scraped by prometheus; --colle…

## Entry points
### listener
- **/metrics listener :9100** `node-exporter:listener:9100` [/usr/bin/prometheus-node-exporter (default flag values)]: HTTP :9100 /metrics endpoint exposing node metrics, one per host, all 4 hosts
  - address: :9100 (all interfaces); format: Prometheus text exposition, path /metrics (default); non_default: false; scraped_by: prometheus job=node, targets vps1/vps2/vps3:9100 + localhost:9100 (mon) with host+role labels; service->entry_point calls edge not expressible in graph, recorded here; verifi…

## Resources
### config_file
- **/etc/default/prometheus-node-exporter** `node-exporter:config:env` [/etc/default/prometheus-node-exporter]: Env file supplying ARGS (the only node-exporter configuration; 3 collector flags, no other settings)
  - contents: ARGS="--collector.systemd --collector.systemd.enable-restarts-metrics --collector.processes"; includes: none (single environment file, no include mechanism); path: /etc/default/prometheus-node-exporter; set_by: referenced by unit EnvironmentFile=; verified identical on all 4 hosts
- **prometheus-node-exporter.service** `node-exporter:config:unit` [/usr/lib/systemd/system/prometheus-node-exporter.service]: Debian package systemd unit (distro default, no overrides)
  - fields: User=prometheus, Restart=on-failure, EnvironmentFile=/etc/default/prometheus-node-exporter, ExecStart=/usr/bin/prometheus-node-exporter $ARGS, TimeoutStopSec=20s, SendSIGKILL=no; no StandardOutput/StandardError (journal default), no drop-ins on vps1; path: /usr/lib/systemd/system/prometheus-…

### log_source
- **journald unit log** `node-exporter:log:journal` [/usr/lib/systemd/system/prometheus-node-exporter.service]: Only log source: systemd journal, default info level, identical on all hosts
  - command: journalctl -u prometheus-node-exporter; format: Go stdlib log lines via journald; level: info (node_exporter 1.7 default; no --log.level set); location: journald (unit has no StandardOutput/StandardError override); non_default: false; note: no file logs, no rotation config needed; collector…

### setting
- **enabled collectors** `node-exporter:setting:collectors` [/etc/default/prometheus-node-exporter]: systemd (+restarts metrics) and processes collectors explicitly enabled; everything else default
  - effective_command: /usr/bin/prometheus-node-exporter --collector.systemd --collector.systemd.enable-restarts-metrics --collector.processes (verified live on vps1 pid 723); non_default: systemd collector: disabled by default in node_exporter 1.7, explicitly enabled; systemd.enable-restarts-metrics: o…

## Dependencies
### library
- **systemd (D-Bus)** `node-exporter:dep:systemd` [/etc/default/prometheus-node-exporter]: systemd collector dependency (D-Bus bus connection for unit metrics)
  - note: systemd collector reads unit states/limits/restarts via D-Bus (/run/dbus/system_bus_socket); running as user prometheus, which can read public unit data

# Service prometheus (Level 2)

Prometheus on mon (:9090, 5s scrape, 7d retention) with alerts, blackbox probes and all hotel exporters as targets.

- code_folder: none (third-party); language: Go (Prometheus 2.45.3+ds, Ubuntu package, systemd unit prometheus.service, user prometheus); version: 2.45.3+ds-2ubuntu0.3 (verified live); deploy_path: /etc/prometheus (config), /var/lib/prometheus (TSDB metrics2 + alertmanager state + node-exporter text f…

## Entry points
### listener
- **Web/API listener :9090** `prometheus:listener:9090` [/etc/prometheus/prometheus.yml:1]: HTTP :9090 all interfaces: query API, target status, UI; self-scraped at /metrics; lifecycle endpoints enabled
  - address: *:9090 all interfaces (verified via ss on mon); endpoints: /api/v1/query|targets|series, /api/v1/status/*, /metrics (scraped by own job=prometheus, health=up), / UI; lifecycle: --web.enable-lifecycle (from /etc/default/prometheus) enables POST /-/reload and /-/shutdown; default off; auth: n…

## Components
### module
- **Scrape + alert pipeline** `prometheus:comp:scrape_manager` [/etc/prometheus/prometheus.yml:10]: Pulls 40 targets across 11 jobs every 5s; evaluates rules every 5s; fires alerts to alertmanager localhost:9093
  - jobs: node(4), hotel(10), consul(1), nginx(1), memcached(4 via vps2:9150 /scrape), mongodb(8 via vps3:9216 /scrape), blackbox(5 via localhost:9115 /probe), traffic(1), jaeger(1), exporters(3), prometheus(1 self), alertmanager(1); targets: 40 active, all health=up (verified 2026-12-03 via /api/v1/tar…
  - uses: /etc/prometheus/rules/alerts.yml (read), /etc/default/prometheus (ARGS) (read), /etc/prometheus/prometheus.yml (read), /etc/prometheus/file_sd/probes.yml (read), prometheus.service (systemd unit) (read), Non-default CLI flags (read)

## Resources
### config_file
- **/etc/default/prometheus (ARGS)** `prometheus:config:env` [/etc/default/prometheus:1]: Env file: ARGS="--storage.tsdb.retention.time=7d --web.enable-lifecycle" (only CLI flags; all else default)
  - path: /etc/default/prometheus; content: ARGS="--storage.tsdb.retention.time=7d --web.enable-lifecycle"; note: live process command matches (proc:prometheus); no --config.file flag needed (package default is /etc/prometheus/prometheus.yml)
- **/etc/prometheus/file_sd/probes.yml** `prometheus:config:probes` [/etc/prometheus/file_sd/probes.yml:1]: Blackbox file_sd: 5 probes on vps1 (home, hotels search, recommendations, consul tcp, partner-availability)
  - path: /etc/prometheus/file_sd/probes.yml; targets: http://vps1/ (probe=home, http_2xx), http://vps1/hotels?... (search), http://vps1/recommendations?... (recommendations), vps1:8500 (consul, tcp_connect), http://vps1/partner/availability (partner-availability, http_2xx); flow: relabel into blackbox …
- **/etc/prometheus/prometheus.yml** `prometheus:config:main` [/etc/prometheus/prometheus.yml:1]: Main config: global 5s intervals, alertmanager localhost:9093, rule_files glob, 11 scrape jobs (40 targets, all up)
  - path: /etc/prometheus/prometheus.yml; includes: rule_files: /etc/prometheus/rules/*.yml (-> alerts.yml only); file_sd: /etc/prometheus/file_sd/probes.yml (job blackbox); alerting: alertmanagers: localhost:9093 (alertmanager service on mon); global: scrape_interval 5s (default 15s), evaluation_interv…
- **/etc/prometheus/rules/alerts.yml** `prometheus:config:alerts` [/etc/prometheus/rules/alerts.yml:1]: Alert rules: 7 groups (hosts, units, app, users, web, datastores, monitoring), ~25 rules, warning/critical to alertmanager
  - path: /etc/prometheus/rules/alerts.yml (only file matching rule_files glob); groups: hosts: TargetDown, HostMemoryLow(<10% avail), OOMKillDetected(crit), HostDiskFull(>90%), HostHighCPU(>90% 5m), ClockSkew(>0.5s); units: ServiceDown(state=failed, crit), ServiceRestarting(>2 restarts/10m); app: HighE…
- **prometheus.service (systemd unit)** `prometheus:config:unit` [/usr/lib/systemd/system/prometheus.service:1]: Debian package unit: User=prometheus, Restart=on-abnormal, EnvironmentFile=/etc/default/prometheus, ExecStart=/usr/bin/prometheus $ARGS, heavy hardening, no journal overrides
  - path: /usr/lib/systemd/system/prometheus.service; fields: User=prometheus, Restart=on-abnormal, EnvironmentFile=/etc/default/prometheus, ExecStart=/usr/bin/prometheus $ARGS, ExecReload=kill -HUP, TimeoutStopSec=20s, SendSIGKILL=no, PrivateUsers/PrivateTmp/ProtectSystem=full, NoNewPrivileges, Restart…

### file_store
- **TSDB data dir /var/lib/prometheus/metrics2** `prometheus:resource:tsdb` [/var/lib/prometheus/metrics2]: TSDB: blocks + WAL + chunks_head in /var/lib/prometheus/metrics2, 7d retention (CLI flag)
  - path: /var/lib/prometheus/metrics2 (package default location); contents: 4+ TSDB blocks (01M8W...), chunks_head, queries.active, wal/; retention: 7d via --storage.tsdb.retention.time (default 15d); sibling_dirs: /var/lib/prometheus/alertmanager (nflog, silences - alertmanager state) and /var/lib/pro…

### log_source
- **journald unit log** `prometheus:log:journal` [/usr/lib/systemd/system/prometheus.service:1]: Only log source: systemd journal at info level (default); no file logs, no level override
  - command: journalctl -u prometheus; format: Go stdlib log lines via journald (level ts msg); level: info (2.45 default; --log.level unset in ARGS); records: target up/down transitions, scrape errors, config reloads, rule evaluation errors, lifecycle actions; non_default: false (unit has no journal ov…

### setting
- **Non-default CLI flags** `prometheus:setting:cli` [/etc/default/prometheus:1]: Two non-default flags: retention 7d (default 15d) and web.enable-lifecycle (default off) — both from /etc/default/prometheus
  - flags: --storage.tsdb.retention.time=7d (default 15d in 2.45), --web.enable-lifecycle (default disabled; enables POST /-/reload and /-/shutdown on :9090 with no auth); log_level: not set -> default info (2.45); where_set: /etc/default/prometheus via unit EnvironmentFile; risk_note: lifecycle endpoin…

# Service vpsmon (Level 2)

VPS Monitor agent daemon on mon (python, /opt/vpsmon); this is the monitoring system itself, not part of the hotel app.

- code_folder: none (third-party); config: /etc/vpsmon/config.yaml (single file, no includes); /etc/vpsmon/master.key (encryption key, secrets live in /var/lib/vpsmon/secrets.enc); data_dir: /var/lib/vpsmon (vpsmon.db sqlite, memory/, patches/, repo/ code copy, known_hosts, secrets.enc); deploy_path: …

## Entry points
### backend_route
- **POST /api/alertmanager** `vpsmon:route:POST /api/alertmanager` [vpsmon/api/monitor_routes.py]
  - handler: POST /api/alertmanager (route in api/monitor_routes.py); token auth via /etc/prometheus/vpsmon-alert-token (credentials_file, masked); note: alertmanager default receiver 'vpsmon' sends all alerts here; verified: /etc/prometheus/alertmanager.yml line 11
  - uses: vpsmon.db (sqlite) (write)

### listener
- **vpsmon web/dashboard :8080** `vpsmon:listener:8080`
  - bind: 127.0.0.1:8080 (loopback, verified via ss -tlnp); handler: FastAPI app (vpsmon.web) - dashboard + API + MCP; port: 8080; verified: LISTEN 127.0.0.1:8080 on mon

## Components
### client
- **writeflow (Jev safety + patch apply)** `vpsmon:comp:writeflow` [vpsmon/writeflow/jev.py]
  - description: Write-flow (config/code log change suggestions): Jev safety checks against api.typesafe.ai (model jev-latest, thresholds in config), apply/undo/restore, patches stored in /var/lib/vpsmon/patches/; location: vpsmon/writeflow/jev.py, apply.py, effects.py
  - uses: Jev safety API (typesafe.ai) (call)

### middleware
- **MCP server (/mcp)** `vpsmon:comp:mcp` [vpsmon/mcpserver.py]
  - description: MCP (Model Context Protocol) server mounted at /mcp with BearerAuth (tokens managed via /api/mcp-tokens); returns 409 setup_required before setup done; location: vpsmon/mcpserver.py; routing in vpsmon/main.py app()

### module
- **bubblewrap script sandbox** `vpsmon:comp:sandbox` [vpsmon/sandbox.py]
  - description: Bubblewrap-based sandbox for agent run_script (python/bash, repo read-only at /repo, no network, 60s); self-tested at startup (log.error SANDBOX BROKEN on failure); ProtectKernelTunables must stay off for --proc mounts; location: vpsmon/sandbox.py

### service_class
- **investigation runner** `vpsmon:comp:inv-runner` [vpsmon/monitor/runner.py]
  - description: Monitoring agent: investigation runs (intake, forums, playbooks, log analysis), max_parallel=1 from config, recovered/scheduled on restart; location: vpsmon/monitor/runner.py + vpsmon/monitor/intake.py, playbooks/
  - uses: LiteLLM / OpenRouter (qwen3.8-27b) (call), SSH to 4 VPSes (read-only) (call)
- **memory agent runner** `vpsmon:comp:agent-runner` [vpsmon/agent/runner.py]
  - class: agent runner (memory agent) + repocopy watcher (on_commit) + status.loop background task; description: LLM-driven memory/mapping agent: staged builds, code-copy watching, stage tool calls (graph/ssh/prometheus). Token limits from config (masked). Started in main.py start_background() after se…
  - uses: vpsmon.db (sqlite) (write), LiteLLM / OpenRouter (qwen3.8-27b) (call), Prometheus API (10.97.0.215:9090) (call), repo copy /var/lib/vpsmon/repo (read), SSH to 4 VPSes (read-only) (call)

## Resources
### config_file
- **config.yaml** `vpsmon:comp:config` [/etc/vpsmon/config.yaml]
  - includes: none - single file, no include mechanism; key_settings: access_mode: read_only; codebase_path: /srv/hotel; 4 VPSes (vps1 10.97.0.126, vps2 10.97.0.232, vps3 10.97.0.164, mon 10.97.0.215) ssh user monitor port 22; prometheus_url http://10.97.0.215:9090; llm openai/qwen/qwen3.8-27b via https…

### database
- **vpsmon.db (sqlite)** `vpsmon:res:db` [vpsmon/db.py]
  - description: SQLite storage: graph store (graph/store.py), runs, investigations, users, settings, suggestions, changes, mcp tokens, cheatsheet. Init in db.init() at startup.; path: /var/lib/vpsmon/vpsmon.db; size_observed: 3.7MB at 2026-12-03

### external_api
- **Jev safety API (typesafe.ai)** `vpsmon:res:jev` [vpsmon/writeflow/jev.py]
  - description: Jev safety model at api.typesafe.ai, model jev-latest; scores proposed commands/edits against thresholds (read_only_min 0.4, read_harmful_max 0.6, risky_max 0.4, outside_scope_max 0.4, code_changes_behavior_max 0.5, code_logs_sensitive_max 0.5); max_attempts 3, timeout 60s, check_all_re…
- **LiteLLM / OpenRouter (qwen3.8-27b)** `vpsmon:res:llm` [vpsmon/llm.py]
  - description: LLM via LiteLLM: model openai/qwen/qwen3.8-27b, base_url https://openrouter.ai/api/v1, providers Modal+River, allow_fallbacks false; LITELLM_LOCAL_MODEL_COST_MAP=True in unit env; token budget limits masked in config; location: vpsmon/llm.py
- **Prometheus API (10.97.0.215:9090)** `vpsmon:res:prometheus` [vpsmon/prom.py]
  - description: Prometheus queried at http://10.97.0.215:9090 for targets/series during investigations (config prometheus_url); location: vpsmon/prom.py
- **SSH to 4 VPSes (read-only)** `vpsmon:res:ssh-targets` [vpsmon/ssh.py]
  - access: read_only mode (config access_mode: read_only); ssh user monitor on 4 VPSes; codebase_path /srv/hotel; description: outgoing SSH to vps1/vps2/vps3/mon for read-only commands (allowlisted programs + Jev judgment for unknown ones); command_timeout_s 30; location: vpsmon/ssh.py, vpsmon/readallo…

### file_store
- **data dir /var/lib/vpsmon** `vpsmon:res:data_dir`
  - contents: vpsmon.db (sqlite, ~3.7MB - graph/stage/suggestion storage), memory/ (service summaries + system.md), patches/ (suggested code log patches), repo/ (private git copy of the mapped codebase, 14 entries), known_hosts (ssh), secrets.enc (encrypted secrets, 2916B); path: /var/lib/vpsmon; permis…
- **repo copy /var/lib/vpsmon/repo** `vpsmon:res:repocopy` [vpsmon/repocopy.py]
  - description: Private git copy of the mapped codebase under /var/lib/vpsmon/repo (14 entries), watched for new commits (repocopy.start(on_commit)); quiet_minutes 5, max_file_size_kb 2048; codebase_path /srv/hotel on servers; location: vpsmon/repocopy.py

### log_source
- **journald (vpsmon.service)** `vpsmon:log:journald`
  - command: journalctl -u vpsmon; description: uvicorn log_level=info + vpsmon logger INFO (logging.basicConfig in cli.py serve). App logs: unhandled errors (log.exception), sandbox self-test failures, interrupted changes warnings, SSH/LLM errors. Default journald storage, no file logs, no unit output …

## Dependencies
### framework
- **FastAPI/uvicorn web app** `vpsmon:comp:web` [vpsmon/main.py]
  - description: FastAPI + uvicorn web app: /api/* dashboard API (setup, auth, users, settings, vps, graph, summaries, log-suggestions, changes, runs, investigations, cheatsheet, alertmanager, mcp-tokens, repo), /mcp MCP server, / React SPA static. uvicorn.run in cli.py, log_level=info, proxy_headers, f…

### library
- **litellm / mcp** `vpsmon:dep:litellm` [/opt/vpsmon/venv/lib/python3.12/site-packages/vpsmon-0.1.0.dist-info/METADATA]
  - description: LiteLLM 1.108.4 (pinned) for LLM calls; mcp 2.3.0 for the MCP server; litellm bundled model cost map used (LITELLM_LOCAL_MODEL_COST_MAP=True); version: litellm==1.108.4, mcp==2.3.0 (dist-info METADATA, verified on server)

# Service nginx (Level 2)

nginx 1.24.0 reverse proxy on vps1 :80, sole public entry; proxies / to frontend :5000 (keepalive 32), /partner/ to 127.0.0.1:9300 (no listener on vps1 — dead); loopback :8080 stub_status; custom hotel access format with rt/urt/us.

- code_folder: none (third-party); config: /etc/nginx/nginx.conf + /etc/nginx/sites-enabled/hotel (conf.d empty; sites-available/default not enabled; modules-enabled empty); deploy_path: /etc/nginx, /var/log/nginx; logs: ["/var/log/nginx/hotel_access.log (CUSTOM hotel format: rt/urt/us — request_time,…

## Entry points
### listener
- **127.0.0.1:8080 (stub_status)** `nginx:listener:8080` [/etc/nginx/sites-enabled/hotel:32]: Loopback-only stub_status endpoint for nginx-prometheus-exporter (access log off)
  - evidence: ss -tlnp vps1: 127.0.0.1:8080 LISTEN; sites-enabled/hotel:32 'listen 127.0.0.1:8080'; access_log off; location /nginx_status { stub_status; } (line 34); purpose: scraped by nginx-prometheus-exporter --nginx.scrape-uri=http://127.0.0.1:8080/nginx_status (proc:nginx-exporter)
- **:80 default_server** `nginx:listener:80` [/etc/nginx/sites-enabled/hotel:10]: Sole public entry point (0.0.0.0:80, server_name _): frontend traffic + hotel-traffic (mon) + blackbox probes all arrive here
  - evidence: ss -tlnp vps1: 0.0.0.0:80 LISTEN; sites-enabled/hotel:10 'listen 80 default_server'
  - passes through: location /partner/, location /

## Components
### route_rule
- **location /** `nginx:route:root` [/etc/nginx/sites-enabled/hotel:20]: Catches everything (except /partner/): proxies to upstream hotel_frontend (frontend 127.0.0.1:5000) over http/1.1 keepalive
  - config: proxy_pass http://hotel_frontend; proxy_http_version 1.1; Connection "" (keepalive); Host $host; X-Forwarded-For $proxy_add_x_forwarded_for; proxy_connect_timeout 3s; proxy_read_timeout 30s; evidence: sites-enabled/hotel:20-28; forwards_to: upstream hotel_frontend (127.0.0.1:5000) — recorded…
- **location /nginx_status** `nginx:route:nginx_status` [/etc/nginx/sites-enabled/hotel:34]: stub_status metrics endpoint on loopback :8080
  - config: location /nginx_status { stub_status; }; evidence: sites-enabled/hotel:34; purpose: metrics for nginx-prometheus-exporter; loopback only
- **location /partner/** `nginx:route:partner` [/etc/nginx/sites-enabled/hotel:15]: Proxies /partner/* to 127.0.0.1:9300 — no listener observed on vps1, route is dead (502 expected)
  - config: proxy_pass http://127.0.0.1:9300; proxy_connect_timeout 2s; (no read/send timeout set → 60s defaults); evidence: sites-enabled/hotel:15-18; inherits: access_log hotel_access.log (hotel format) from vhost; unverified: no listener on 127.0.0.1:9300 on vps1 (ss -tlnp, 2026-12-03) — requests sho…

### upstream
- **hotel_frontend** `nginx:upstream:hotel_frontend` [/etc/nginx/sites-enabled/hotel:4]: Upstream pool for frontend: single server 127.0.0.1:5000, keepalive 32 (http/1.1 keepalive used by location /)
  - evidence: sites-enabled/hotel:4-7: upstream hotel_frontend { server 127.0.0.1:5000; keepalive 32; }; keepalive: 32; server: 127.0.0.1:5000 (live listener verified on vps1; serves frontend)

## Resources
### config_file
- **nginx.conf (main)** `nginx:file:nginx.conf` [/etc/nginx/nginx.conf]: Main config; includes conf.d/*.conf (empty) and sites-enabled/* (hotel)
  - path: /etc/nginx/nginx.conf; sets: user www-data; worker_processes auto; pid /run/nginx.pid; error_log /var/log/nginx/error.log (no level → build default error, --error-log-path=stderr overridden by config); access_log /var/log/nginx/access.log (default combined, but file stays 0 bytes — hotel vhost…
- **sites-enabled/hotel** `nginx:file:hotel` [/etc/nginx/sites-enabled/hotel]: Hotel site: custom hotel log format, upstream hotel_frontend (127.0.0.1:5000), :80 default_server, /partner/ proxy, stub_status :8080
  - content: log_format hotel '$remote_addr [$time_iso8601] "$request" $status $body_bytes_sent rt=$request_time urt=$upstream_response_time us=$upstream_status ua="$http_user_agent"'; upstream hotel_frontend { server 127.0.0.1:5000; keepalive 32; }; server :80 default_server (hotel_access.log + hotel f…

### log_source
- **global error log** `nginx:log:error` [/etc/nginx/nginx.conf]: /var/log/nginx/error.log — global error log, default level, stays empty (vhost overrides)
  - level: error (nginx.conf line, no level → built-in default 'error' for this version); non_default: no — distro default path; effectively unused (0 bytes) because the hotel vhost sets its own error_log; observed: 0 bytes since 2026-12-02 17:28 (ls /var/log/nginx)
- **hotel access log** `nginx:log:hotel_access` [/etc/nginx/sites-enabled/hotel:12]: /var/log/nginx/hotel_access.log — custom format with request_time/upstream_response_time/upstream_status for the :80 vhost
  - format: CUSTOM 'hotel' format (hotel vhost line 1-2): $remote_addr [$time_iso8601] "$request" $status $body_bytes_sent rt=$request_time urt=$upstream_response_time us=$upstream_status ua="$http_user_agent"; non_default: yes — adds request time, upstream response time and upstream status (default com…
- **hotel error log** `nginx:log:hotel_error` [/etc/nginx/sites-enabled/hotel:13]: /var/log/nginx/hotel_error.log — vhost error log at warn level
  - level: warn (non-default — nginx.conf default error_log level is 'error'; vhost line 13 sets warn); non_default: yes — dedicated vhost error log at warn level captures proxy connect failures and upstream errors (e.g. /partner/ 502s); observed: 235 KB and actively written (ls /var/log/nginx, 2026-12-…

### setting
- **core settings (non-default)** `nginx:setting:core` [/etc/nginx/nginx.conf]: worker_processes auto, worker_connections 768, gzip on, ssl_protocols TLSv1-1.3, upstream keepalive 32, proxy_read_timeout 30s
  - evidence: nginx -V build flags; config lines: ssl_protocols TLSv1 TLSv1.1 TLSv1.2 TLSv1.3 (nginx.conf), gzip on (nginx.conf), worker_processes auto, worker_connections 768 (nginx.conf events), proxy_read_timeout 30s + proxy_connect_timeout 2s/3s + keepalive 32 + proxy_http_version 1.1 (hotel vhost);…

## Dependencies
### extension
- **modules-enabled (empty)** `nginx:ext:modules-enabled` [/etc/nginx/modules-enabled]: No extra dynamic modules loaded; only standard compiled-in modules (gzip, ssl, stub_status, stream)
  - evidence: nginx -V build flags (with-http_stub_status_module, with-http_gzip_static_module, with-http_ssl_module, with-stream, ...); /etc/nginx/modules-enabled/ is EMPTY (ls -la) — no distro dynamic module .conf files, so only compiled-in modules are active; note: no third-party modules (no naxsi/mo…
- **stub_status module** `nginx:ext:stub_status`: stub_status compiled in and used by the 127.0.0.1:8080 /nginx_status endpoint (feeds nginx-prometheus-exporter)
  - evidence: nginx -V on vps1; with-http_stub_status_module in build; enabled_by: modules-enabled/*.conf include (empty dir — no extra distro modules loaded); compiled in

### library
- **nginx-core** `nginx:dep:nginx-core`: nginx 1.24.0 (Ubuntu 24.04 package) — core server + http/stream modules
  - evidence: nginx 1.24.0-2ubuntu7.21 (Ubuntu 24.04.5); dpkg -l vps1; version: 1.24.0-2ubuntu7.21

# Service consul (Level 2)

Consul v1.21.5 single-node registry on vps1 (datacenter 'hotel'); hotel services register/dial through it.

- code_folder: none (third-party); config: /etc/consul.d/*.hcl (datacenter=hotel, server bootstrap_expect=1, UI enabled, prometheus telemetry); deploy_path: /etc/consul.d, /opt/consul; logs: ["journalctl -u consul"]; metrics: exposes metrics on 8500 (telemetry prometheus_retention_time 60s); ports: 85…

## Entry points
### listener
- **DNS :8600** `consul:listener:8600`: Consul DNS resolver (default port) on 0.0.0.0:8600.
  - port: 8600; bind: 0.0.0.0; default_port: true; verified: ss -tlnp shows *:8600 LISTEN
- **HTTP API + UI :8500** `consul:listener:8500`: Consul HTTP API and web UI on 0.0.0.0:8500 (client_addr=0.0.0.0); agent API used for register/resolve/metrics.
  - port: 8500; bind: 0.0.0.0 (client_addr in /etc/consul.d/consul.hcl; default is 127.0.0.1); ui_enabled: true; metrics_endpoint: /v1/agent/metrics (Prometheus format, retention 60s); verified: ss -tlnp shows *:8500 LISTEN; prometheus job consul target vps1:8500 health=up
- **Server ports 8300-8302** `consul:listener:server`: Serf/LAN, serf/WAN and RPC server ports (default 8300/8301/8302), bound to private interface address via template.
  - ports: 8300 serf-lan, 8301 serf-wan, 8302 server rpc; bind: bind_addr={{ GetPrivateInterfaces | include "type" "IPv4" | attr "address" }} (private IP 10.97.0.126, not 0.0.0.0); verified: consul members shows vps1 10.97.0.126:8301 alive server; single node, DC hotel, protocol 2, build 1.21.5
- **gRPC :8503** `consul:listener:8503`: Consul gRPC API (default port) on 0.0.0.0:8503; used by services for name resolution.
  - port: 8503; bind: 0.0.0.0; default_port: true; verified: ss -tlnp shows *:8503 LISTEN

## Resources
### config_file
- **/etc/consul.d/consul.hcl** `consul:cfg:consul.hcl`: The only consul config file (config-dir /etc/consul.d); no include/include_dir lines; consul.env is 0 bytes.
  - path: /etc/consul.d/consul.hcl; includes: none (no include/include_dir directives in file); other_files: consul.env present but 0 bytes (loaded via EnvironmentFile=- in unit); effective_settings: datacenter=hotel; data_dir=/opt/consul; server=true; bootstrap_expect=1; bind_addr=private-IP template; …

### data_dir
- **/opt/consul data dir** `consul:res:data-dir`: Agent state dir (raft, serf, checks, services, node-id); owner consul, non-default location.
  - path: /opt/consul; set_by: data_dir in /etc/consul.d/consul.hcl (default is /var/lib/consul); contents: raft/, serf/, checks/, services/, node-id, server_metadata.json (verified ls)

### log_source
- **journald unit log** `consul:log:journal`: Agent logs to stdout/stderr captured by journald (no log file configured); level INFO (default).
  - command: journalctl -u consul; format: journald text lines (consul agent stdout/stderr); records: agent lifecycle, registration/deregistration, raft/serf membership events, HTTP API errors at INFO; retention: journald default (no size override visible on vps1; /var/log/journal ~25M at check time); s…

### setting
- **non-default settings** `consul:set:non-default`: Non-default settings, all set in /etc/consul.d/consul.hcl (verified against HashiCorp v1.21.5 docs).
  - defaults_checked: HashiCorp telemetry config reference (v1.21.5 era): prometheus_retention_time default 0s (off), disable_hostname default false — both non-default here; log_level default INFO (same as set); non_default: datacenter=hotel (default dc1); server=true + bootstrap_expect=1 (default clien…

# Service jaeger (Level 2)

Jaeger v2.23.0 all-in-one (OTel Collector format) on mon; receives hotel service spans via jaeger-client-go thrift/UDP 6831, serves query UI on 16686, memory-only storage (20000 traces).

- code_folder: none (third-party); config: /etc/jaeger/config.yaml (single file, no includes; OTel-collector format); deploy_path: /usr/local/bin/jaeger; systemd jaeger.service (User=jaeger, MemoryMax=400M, Restart=on-failure); entry_point: yes (query HTTP 16686, OTLP 4317/4318, jaeger thrift 6831/udp…

## Entry points
### listener
- **Healthcheck :13133** `jaeger:listener:13133`: healthcheckv2 endpoint, all interfaces (note: Level-1 proc:vpsmon node wrongly claimed 8888+13133)
  - bound_on: 0.0.0.0; evidence: ss -tlnp: jaeger pid=738 fd=8; config extensions.healthcheckv2.http.endpoint 0.0.0.0:13133; listener: healthcheckv2 HTTP; source_file: /etc/jaeger/config.yaml
- **Metrics :8888** `jaeger:listener:8888`: Prometheus pull endpoint (otelcol_* metrics, level basic)
  - bound_on: 0.0.0.0; evidence: ss -tlnp: jaeger pid=738 fd=3; config telemetry.metrics.readers.pull.prometheus host 0.0.0.0 port 8888; listener: prometheus exporter; source_file: /etc/jaeger/config.yaml
- **OTLP HTTP :4318** `jaeger:listener:4318`: OTLP HTTP trace receiver, all interfaces (unused: apps use jaeger-client-go thrift/UDP)
  - bound_on: 0.0.0.0; evidence: ss -tlnp: jaeger pid=738; config receivers.otlp.http.endpoint; listener: OTLP HTTP; source_file: /etc/jaeger/config.yaml
- **OTLP gRPC :4317** `jaeger:listener:4317`: OTLP gRPC trace receiver, all interfaces
  - bound_on: 0.0.0.0; evidence: ss -tlnp: jaeger pid=738; /etc/jaeger/config.yaml receivers.otlp.grpc.endpoint; listener: OTLP gRPC; source_file: /etc/jaeger/config.yaml
- **Query HTTP :16686** `jaeger:listener:16686`: jaeger_query HTTP endpoint (search API + UI), all interfaces, no auth
  - bound_on: 0.0.0.0; evidence: ss -tlnp: jaeger pid=738; config extensions.jaeger_query.http.endpoint 0.0.0.0:16686; listener: jaeger-query HTTP; source_file: /etc/jaeger/config.yaml
- **Query gRPC :16685** `jaeger:listener:16685`: jaeger_query gRPC endpoint on default port 16685 (not in config), all interfaces
  - bound_on: 0.0.0.0; evidence: ss -tlnp: jaeger pid=738 fd=6; NOT in config.yaml - jaeger v2 query gRPC default port (unverified against docs in this stage); listener: jaeger-query gRPC; source_file: /etc/jaeger/config.yaml (absent -> default)
- **jaeger thrift/UDP :6831** `jaeger:listener:6831`: jaeger-client-go agent endpoint (UDP thrift compact); what the hotel Go services send spans to
  - bound_on: 0.0.0.0; evidence: ss -ulnp *:6831 udp owned by jaeger pid 738; config receivers.jaeger.protocols.thrift_compact.endpoint; listener: jaeger thrift_compact UDP; source_file: /etc/jaeger/config.yaml

## Components
### extension
- **jaeger_query extension** `jaeger:comp:query`: Query extension: HTTP :16686 (UI/API) + gRPC :16685 (default), reads memory store
  - config: extensions.jaeger_query (storage mem; http 0.0.0.0:16686); service: jaeger

### processor
- **batch processor** `jaeger:comp:batch`: Default batch processor between receivers and storage exporter
  - config: processors.batch {} (all defaults) in /etc/jaeger/config.yaml; in_pipeline: traces; service: jaeger

## Resources
### config_file
- **config.yaml** `jaeger:config:main`: Single config file, no includes
  - includes: none (only file in /etc/jaeger/); path: /etc/jaeger/config.yaml; sets: extensions jaeger_storage/jaeger_query/healthcheckv2; pipeline traces: otlp+jaeger receivers -> batch -> jaeger_storage_exporter (memory); telemetry metrics level basic pull :8888; logs level info

### log_source
- **journald logs** `jaeger:log:journald`: stderr -> journald via systemd unit jaeger.service
  - command: journalctl -u jaeger; format: zerolog/OTel-collector structured logs, level info (config telemetry.logs.level); records: startup, config validation, receiver/exporter errors, pipeline status; service: jaeger; setting: telemetry.logs.level=info in /etc/jaeger/config.yaml (= default level)

### memory_store
- **memory trace store** `jaeger:store:memory`: In-memory trace storage (max 20000 traces); all traces lost on restart
  - evidence: config exporters.jaeger_storage_exporter trace_storage: mem; extensions.jaeger_storage backends.mem.memory.max_traces 20000; jaeger_query storage.traces: mem; limit: 20000 traces FIFO; default 200000 (docs not verified this stage - unverified); name: in-memory trace store; service: jaeger;…

### setting
- **memory.max_traces=20000** `jaeger:set:max_traces`: Trace retention cap set 10x below default (fits 400M MemoryMax)
  - configured: 20000; default: 200000 (contrib memorystorage extension default); location: extensions.jaeger_storage.backends.mem.memory.max_traces in /etc/jaeger/config.yaml; service: jaeger


## Log suggestions

# Log suggestions

## #1 Fix dropped mongo error text in NearbyRest/NearbyMus/NearbyCinema logs (code, proposed)
- service: attractions
- why: Final revision: the edits now only replace the three already-existing log.Error() statements (no new code paths, no new branches, no import changes). The current code is log.Error().Msgf("Failed get hotels: ", err): err is a format argument but the format string has no %v verb, so the real mongo error text never appears in the journal; the handler then continues with lat=0/lon=0 and silently returns 0 attractions. The replacement captures the error with .Err(err), adds hotelId, and names the handler - identical control flow. This lets a Monitoring Agent see the actual mongo error (connection timeout, auth failure, timeout) whenever a Nearby* call returns empty because the hotel lookup failed.

```diff
diff --git a/services/attractions/server.go b/services/attractions/server.go
--- a/services/attractions/server.go
+++ b/services/attractions/server.go
@@ -117,7 +117,7 @@
 
 	curr, err := c.Find(context.TODO(), bson.M{"hotelId": req.HotelId})
 	if err != nil {
-		log.Error().Msgf("Failed get hotels: ", err)
+		log.Error().Err(err).Str("hotelId", req.HotelId).Msg("NearbyRest: failed get hotels (continuing with zero coordinates)")
 	}
 	var hotelReqs []point
 	curr.All(context.TODO(), &hotelReqs)
@@ -154,7 +154,7 @@
 
 	curr, err := c.Find(context.TODO(), bson.M{"hotelId": req.HotelId})
 	if err != nil {
-		log.Error().Msgf("Failed get hotels: ", err)
+		log.Error().Err(err).Str("hotelId", req.HotelId).Msg("NearbyMus: failed get hotels (continuing with zero coordinates)")
 	}
 	var hotelReqs []point
 	curr.All(context.TODO(), &hotelReqs)
@@ -191,7 +191,7 @@
 
 	curr, err := c.Find(context.TODO(), bson.M{"hotelId": req.HotelId})
 	if err != nil {
-		log.Error().Msgf("Failed get hotels: ", err)
+		log.Error().Err(err).Str("hotelId", req.HotelId).Msg("NearbyCinema: failed get hotels (continuing with zero coordinates)")
 	}
 	var hotelReqs []point
 	curr.All(context.TODO(), &hotelReqs)
```

## #11 Log the MakeReservation error on the /reservation (booking) path (code, proposed)
- service: frontend
- why: The checkout path (/reservation) currently swallows the MakeReservation gRPC error: on failure it does http.Error(w, err.Error(), 500) with NO server-side log. The shared obs.HTTP wrapper only records that a 500 happened (route=/reservation, status=500) — not WHY (downstream timeout, reservation service down, unavailable, etc.). At the default log level (info, from tune/setting.go) the per-request handler lines are Trace-level and suppressed, so a failed booking leaves only an opaque 500 with no reason in journald. Logging the gRPC error plus the booking identifiers makes intermittent checkout failures diagnosable.

```diff
diff --git a/services/frontend/server.go b/services/frontend/server.go
--- a/services/frontend/server.go
+++ b/services/frontend/server.go
@@ -693,6 +693,8 @@
 		RoomNumber:   int32(numberOfRoom),
 	})
 	if err != nil {
+		log.Error().Str("hotelId", hotelId).Str("inDate", inDate).Str("outDate", outDate).
+			Int("rooms", numberOfRoom).Msgf("MakeReservation failed: %v", err)
 		http.Error(w, err.Error(), http.StatusInternalServerError)
 		return
 	}
```

## #2 geo: log real mongo error + index point count at startup (log-only) (code, proposed)
- service: geo
- why: Pure log-only change: adds the missing %v to two existing error messages (currently the real mongo error text is dropped) and adds one Info line with the number of points loaded into the in-memory index. No control flow or behavior changes. Every Nearby answer comes from this index, built once at startup; if the mongo read fails or the collection is empty the service still starts, registers healthy in Consul and silently returns 0 hotels for every request. The dropped error plus a loaded-point count in journald makes an empty or stale geo index immediately diagnosable.

```diff
diff --git a/services/geo/server.go b/services/geo/server.go
--- a/services/geo/server.go
+++ b/services/geo/server.go
@@ -142,13 +142,13 @@
 	collection := client.Database("geo-db").Collection("geo")
 	curr, err := collection.Find(context.TODO(), bson.D{})
 	if err != nil {
-		log.Error().Msgf("Failed get geo data: ", err)
+		log.Error().Msgf("Failed get geo data: %v", err)
 	}
 
 	var points []*point
 	curr.All(context.TODO(), &points)
 	if err != nil {
-		log.Error().Msgf("Failed get geo data: ", err)
+		log.Error().Msgf("Failed get geo data: %v", err)
 	}
 
 	// add points to index
@@ -156,6 +156,7 @@
 	for _, point := range points {
 		index.Add(point)
 	}
+	log.Info().Int("points", len(points)).Msg("geo index built from geo-db.geo")
 
 	return index
 }
```

## #3 profile: log real error text on mongo FindOne / marshal failure in GetProfiles (code, proposed)
- service: profile
- why: Both error paths drop the actual error text: Msgf has no %v for the err argument, so a Mongo FindOne failure only logs "Failed get hotels data: " with no cause, while the handler silently appends a nil hotel and caches "null" in memcached (server.go:145,155) with no error ever returned to the caller. Restoring the error text (and the hotel id) lets the monitoring agent distinguish "hotel id not found" (expected) from a real mongo failure (root cause) in journalctl -u hotel@profile. Same bug class as code suggestion #1 (attractions).

```diff
diff --git a/services/profile/server.go b/services/profile/server.go
--- a/services/profile/server.go
+++ b/services/profile/server.go
@@ -138,7 +138,7 @@
 				mongoSpan.Finish()
 
 				if err != nil {
-					log.Error().Msgf("Failed get hotels data: ", err)
+					log.Error().Msgf("Failed to get hotel profile [id: %v]: %v", hotelId, err)
 				}
 
 				mutex.Lock()
@@ -147,7 +147,7 @@
 
 				profJson, err := json.Marshal(hotelProf)
 				if err != nil {
-					log.Error().Msgf("Failed to marshal hotel [id: %v] with err:", hotelProf.Id, err)
+					log.Error().Msgf("Failed to marshal hotel [id: %v]: %v", hotelProf.Id, err)
 				}
 				memcStr := string(profJson)
```

## #4 Log the MongoDB error text on the GetRates cache-miss path (log-only) (code, proposed)
- service: rate
- why: In GetRates, both Mongo error checks call log.Error().Msgf("Failed get rate data: ", err) but the format string has no %v, so the actual error text is silently dropped from journald. This is a pure logging fix: only the format string and an added Str("hotelId", id) field change; control flow (Find, the always-called curr.All, and the later log.Panic on stale err) is untouched. When a cache-miss MongoDB read fails the handler otherwise returns a partial/empty rate list with no diagnosable line while the service stays consul-healthy. Capturing the error text + hotelId helps root-cause intermittent empty/partial rate responses.

```diff
diff --git a/services/rate/server.go b/services/rate/server.go
--- a/services/rate/server.go
+++ b/services/rate/server.go
@@ -146,13 +146,13 @@
 				collection := s.MongoClient.Database("rate-db").Collection("inventory")
 				curr, err := collection.Find(context.TODO(), bson.D{})
 				if err != nil {
-					log.Error().Msgf("Failed get rate data: ", err)
+					log.Error().Str("hotelId", id).Msgf("Failed get rate data (Find): %v", err)
 				}
 
 				tmpRatePlans := make(RatePlans, 0)
 				curr.All(context.TODO(), &tmpRatePlans)
 				if err != nil {
-					log.Error().Msgf("Failed get rate data: ", err)
+					log.Error().Str("hotelId", id).Msgf("Failed get rate data (All): %v", err)
 				}
 
 				mongoSpan.Finish()
```

## #5 Include the Mongo error text in loadRecommendations startup log lines (code, proposed)
- service: recommendation
- why: loadRecommendations (services/recommendation/server.go:114) fills the in-memory hotels map once at startup. Both error branches call log.Error().Msgf("Failed get hotels data: ", err) — the err argument is passed but the format string has no %v, so the error text never reaches journald. If Mongo is unreachable or returns an error at startup, the service stays consul-healthy and answers GetRecommendations with empty HotelIds, and the root cause is invisible in the logs (there is no per-request DB traffic, so metrics show nothing either). Interpolating %v makes a failed/stale startup load diagnosable from journalctl -u hotel@recommendation. Same fix pattern as the accepted log-only edits for geo, profile and rate. No program behavior changes.

```diff
diff --git a/services/recommendation/server.go b/services/recommendation/server.go
--- a/services/recommendation/server.go
+++ b/services/recommendation/server.go
@@ -115,13 +115,13 @@
 	collection := client.Database("recommendation-db").Collection("recommendation")
 	curr, err := collection.Find(context.TODO(), bson.D{})
 	if err != nil {
-		log.Error().Msgf("Failed get hotels data: ", err)
+		log.Error().Msgf("Failed get hotels data (Find): %v", err)
 	}
 
 	var hotels []Hotel
 	curr.All(context.TODO(), &hotels)
 	if err != nil {
-		log.Error().Msgf("Failed get hotels data: ", err)
+		log.Error().Msgf("Failed get hotels data (All): %v", err)
 	}
 
 	profiles := make(map[string]Hotel)
```

## #6 Log the actual Mongo error text in reservation handlers (dropped by Msgf with no format verb) (code, proposed)
- service: reservation
- why: In services/reservation/server.go, three failure sites call log.Error().Msgf("Failed get reservation data: ", err) / ...("Failed get reservation number data: ", err) where the error value is passed positionally but the format string has no %v verb, so the Mongo error text is silently dropped from journald. When reservation-db (vps3:27021) fails, the handler then proceeds, the nil cursor panics, obs.ServerInterceptor recovers it and returns codes.Internal to the caller (visible as grpc_server_requests_total{code="Internal"}), but the root-cause Mongo error is never in the logs. Adding %v makes connection/timeout/permission failures on the booking and availability path diagnosable. Same dropped-error pattern as geo/profile/rate/recommendation (4th and 5th instance).

```diff
diff --git a/services/reservation/server.go b/services/reservation/server.go
--- a/services/reservation/server.go
+++ b/services/reservation/server.go
@@ -135,7 +135,7 @@
 			filter := bson.D{{"hotelId", hotelId}, {"inDate", indate}, {"outDate", outdate}}
 			curr, err := resCollection.Find(context.TODO(), filter)
 			if err != nil {
-				log.Error().Msgf("Failed get reservation data: ", err)
+				log.Error().Msgf("Failed get reservation data: %v", err)
 			}
 			curr.All(context.TODO(), &reserve)
 			if err != nil {
@@ -270,11 +270,11 @@
 		capMongoSpan.SetTag("span.kind", "client")
 		curr, err := numCollection.Find(context.TODO(), bson.D{{"$in", queryMissKeys}})
 		if err != nil {
-			log.Error().Msgf("Failed get reservation number data: ", err)
+			log.Error().Msgf("Failed get reservation number data: %v", err)
 		}
 		curr.All(context.TODO(), &nums)
 		if err != nil {
-			log.Error().Msgf("Failed get reservation number data: ", err)
+			log.Error().Msgf("Failed get reservation number data: %v", err)
 		}
 		capMongoSpan.Finish()
 		if err != nil {
@@ -368,11 +368,11 @@
 					reserveMongoSpan.SetTag("span.kind", "client")
 					curr, err := resCollection.Find(context.TODO(), filter)
 					if err != nil {
-						log.Error().Msgf("Failed get reservation data: ", err)
+						log.Error().Msgf("Failed get reservation data: %v", err)
 					}
 					curr.All(context.TODO(), &reserve)
 					if err != nil {
-						log.Error().Msgf("Failed get reservation data: ", err)
+						log.Error().Msgf("Failed get reservation data: %v", err)
 					}
 					reserveMongoSpan.Finish()
```

## #7 Review: include Mongo error text in GetReviews failure logs (two Msgf calls drop it) (code, proposed)
- service: review
- why: In GetReviews (services/review/server.go:137,144) both Mongo error logs use Msgf with a format string that has no %v, so the actual error text is dropped from the log (and err is never returned to the caller). Worse, after a Mongo Find failure the empty review list is marshalled and cached forever under key=<hotelId> (no TTL), so the service then silently serves 'No Reviews' with no useful log line and no error metric (only app_log_messages_total error counter increments). The missing error text makes it impossible to tell connection drops, auth failures apart from timeouts when reviews vanish. Also the marshal error at :159-160 has the same shape (format lacks a trailing %v slot order issue is minor, err IS passed there) - fixed the two Mongo sites which are the real gaps.

```diff
diff --git a/services/review/server.go b/services/review/server.go
--- a/services/review/server.go
+++ b/services/review/server.go
@@ -134,14 +134,14 @@
 
 			curr, err := c.Find(context.TODO(), bson.M{"hotelId": hotelId})
 			if err != nil {
-				log.Error().Msgf("Failed get reviews: ", err)
+				log.Error().Msgf("Failed get reviews for hotel [%v]: %v", hotelId, err)
 			}
 
 			var reviewHelpers []ReviewHelper
 			//err = c.Find(bson.M{"hotelId": hotelId}).All(&reviewHelpers)
 			curr.All(context.TODO(), &reviewHelpers)
 			if err != nil {
-				log.Error().Msgf("Failed get hotels data: ", err)
+				log.Error().Msgf("Failed cursor All for reviews hotel [%v]: %v", hotelId, err)
 			}
 
 			for _, reviewHelper := range reviewHelpers {
```

## #9 Log which downstream (geo vs rate) failed in Search.Nearby (code, proposed)
- service: search
- why: When Nearby fails, the only log line is obs.ServerInterceptor's bare "request failed" (method=/search.Search/Nearby + code), which cannot tell a geo failure from a rate failure. Nearby Unavailable/Canceled codes are live-observed in metrics. These two lines name which downstream call (geo or rate) failed and log only its gRPC status code (no error body, no coordinates, no dates), so an investigator grepping journalctl -u hotel@search can immediately tell which service is down without cross-referencing grpc_client_requests_total. Only status is imported (it is used); codes is not needed.

```diff
diff --git a/services/search/server.go b/services/search/server.go
--- a/services/search/server.go
+++ b/services/search/server.go
@@ -20,6 +20,7 @@
 	context "golang.org/x/net/context"
 	"google.golang.org/grpc"
 	"google.golang.org/grpc/keepalive"
+	"google.golang.org/grpc/status"
 )
 
 const name = "srv-search"
@@ -137,6 +138,7 @@
 		Lon: req.Lon,
 	})
 	if err != nil {
+		log.Error().Str("downstream", "geo").Str("code", status.Code(err).String()).Msg("geo.Nearby failed")
 		return nil, err
 	}
 
@@ -151,6 +153,7 @@
 		OutDate:  req.OutDate,
 	})
 	if err != nil {
+		log.Error().Str("downstream", "rate").Str("code", status.Code(err).String()).Msg("rate.GetRates failed")
 		return nil, err
 	}
```

## #10 loadUsers: Msgf drops Mongo error text (no %v verb) (code, proposed)
- service: user
- why: loadUsers (services/user/server.go:109) logs errors with Msgf("Failed get users data: ", err) - no %v format verb - so the Mongo error text is discarded in both branches. This is a log-only change (identical control flow, only the format string gains a %v); no program behavior changes. Because this service loads all users into an in-memory snapshot at startup and serves CheckUser entirely from that map, a silent read failure would leave a partial/empty user map and cause wrong login outcomes with no diagnosable log line. Logging the real error text lets the Monitoring Agent attribute "logins always fail after restart" to a Mongo read failure.

```diff
diff --git a/services/user/server.go b/services/user/server.go
--- a/services/user/server.go
+++ b/services/user/server.go
@@ -110,13 +110,13 @@
 	collection := client.Database("user-db").Collection("user")
 	curr, err := collection.Find(context.TODO(), bson.D{})
 	if err != nil {
-		log.Error().Msgf("Failed get users data: ", err)
+		log.Error().Msgf("Failed get users data: %v", err)
 	}
 
 	var users []User
 	curr.All(context.TODO(), &users)
 	if err != nil {
-		log.Error().Msgf("Failed get users data: ", err)
+		log.Error().Msgf("Failed get users data (cursor): %v", err)
 	}
 
 	res := make(map[string]string)
```
