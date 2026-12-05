# vpsmon memory after the first full build

Everything the memory agent built, saved before the graph is rebuilt. Raw API answers are in `raw/`.

## Runs

- run 1: initial done, tokens 4135192 / 4500000, 2026-12-03T10:11:57+00:00 to 2026-12-03T11:52:39+00:00

## Summaries

### system

# Hotel Booking System — system map

A self-hosted hotel booking/search site (DeathStarBench-style) on 4 Ubuntu 24.04 VPSes (no Docker, all systemd) plus a monitoring stack. The hotel app is a Go microservice system from one shared repo.

## Hosts
- **vps1** (edge, smallest RAM 895MB): **nginx** proxy (`:80` public, `127.0.0.1:8080` stub_status), **Consul** (discovery, single raft node, `:8500`), **hotel frontend** (HTTP gateway `:5000`/metrics `:9080`) + **hotel search** (gRPC `:8082`). nginx exporter `:9113`, node exporter `:9100`.
- **vps2** (services): 8 Go gRPC workers — **profile** `:8081`, **geo** `:8083`, **rate** `:8084`, **recommendation** `:8085`, **user** `:8086`, **reservation** `:8087`, **review** `:8088`, **attractions** `:8089` (metrics `:9081`–`:9089`) — each with a dedicated **memcached** (`:11211` rate, `:11212` profile, `:11213` reserve, `:11214` review). **hotel report** oneshot job (every 30 min) writes occupancy CSV.
- **vps3** (data): 8 **mongod** 8.0.38, one per domain (geo :27017, profile :27018, rate :27019, recommendation :27020, reservation :27021, user :27022, review :27023, attractions :27024), all standalone, bound `0.0.0.0` with auth. Backup (hourly), infra-sync (conf+restart mongod, 10 min), db-maintenance (hourly). mongodb_exporter `:9216`.
- **mon** (control): **Prometheus** `:9090`, **Alertmanager** `:9093`, **blackbox** `:9115`, **Jaeger** (traces, UDP `:6831` in use, UI `:16686`), node exporter `:9100`, **vpsmon** `127.0.0.1:8080`, **hotel-traffic** load generator (`:9300`, 15 RPS).

## Request flow
1. Load (hotel-traffic on mon) or a browser hits **vps1 nginx :80**.
2. nginx `location /` → **frontend :5000**: per-client rate limit → obs.HTTP metrics → TracedServeMux.
3. Routes fan out over **gRPC via Consul `srv-*`**: `/hotels` → **search.Nearby** → **geo.Nearby** (in-memory index) + **rate.GetRates** (memcache→mongo), then frontend calls **reservation.CheckAvailability** + **profile.GetProfiles** in parallel. `/recommendations` → recommendation + profile. `/user`,`/review`,`/restaurants`,`/museums`,`/cinema`,`/reservation` → **user.CheckUser** gate (in-memory sha256 map) then review/attractions/reservation. **attractions** RPCs serve from in-memory geoindexes.
4. Each backend reads its own **mongod** (vps3) and/or **memcached** (vps2) cache-aside. Consul = registry; Jaeger UDP :6831 = traces.

## Logs & metrics
- **App logs**: all Go services → zerolog → stdout → **journald** (`journalctl -u hotel@<svc>`); nginx → `/var/log/nginx/hotel_access.log` (custom format: `rt`/`urt`/`us`) + error log; mongod → `/var/log/mongodb/<name>.log`; rest → journald defaults.
- **Metrics**: **Prometheus** `:9090` scrapes 12 jobs @5s (node, hotel :9080–:9089, consul, nginx, memcached :9150, mongodb :9216, blackbox 5 probes, traffic, jaeger, exporters, prometheus, alertmanager); retention 7d; 27 alert rules in 9 groups. **Traces**: Jaeger (in-memory, 20k cap).
- **vpsmon** (`mon`): monitoring brain — dashboard + memory agent + MCP on `127.0.0.1:8080`; reads all hosts read-only via Jev-gated SSH, queries Prometheus, uses an LLM; `POST /api/alertmanager` = intended alert→investigation trigger.

## Known weak spots (evidence-backed)
- **Alerts go nowhere**: Alertmanager runs with **zero flags / no config loaded** (verified live `ARGS=""`), so the on-disk `alertmanager.yml` (vpsmon receiver) is inert and **no alert ever triggers a vpsmon investigation**. Biggest monitoring gap.
- **nginx `/partner/` is dead**: proxies to `127.0.0.1:9300` on vps1 where nothing listens → 502 by construction (the `partner-availability` blackbox probe targets it).
- **Dropped error text**: ~18 `log.Error().Msgf("...: ", err)` sites across the backends pass the error to a format string with no verb, so the real error is omitted from the journal. 8 code-log suggestions saved (ids 1,2,3,5,6,8); frontend gRPC-failure logging (id 9) is blocked.
- **Stale in-memory data**: attractions, geo, recommendation, user load their whole collection at startup, never refresh → DB changes invisible until restart; `cinemas` (attractions) not seeded by the service at all.
- **No gRPC deadlines** in frontend → a hung backend blocks the handler; several attraction handlers dereference the response before the err check → panic (recovered to 500).
- **Unauthenticated / 0.0.0.0 exposure**: all 8 mongods + 4 memcacheds bind `0.0.0.0` (memcached has no auth at all); Prometheus `:9090` `--web.enable-lifecycle` on (unauthenticated reload/shutdown); Consul single raft node, no ACLs/auto-encrypt.
- **MongoDB profiler off** on all instances → slow ops only via 100ms slowOp lines + exporter metrics; WT cache flat 100M everywhere incl. the much larger reservation.
- **SPOFs**: mon (all scraping/TSDB/alerting), Consul, vps1 (nginx+frontend+search on tightest RAM).
- **report** job: `flush()` ignores csv/Write errors and the profile cursor never checks `cur.Err` → truncated CSV possible with exit 0 (suggestion 4).
- **traffic generator**: counters in-memory only (lost on restart); vps1 access log grows unbounded — the 20-min archive job xz-copies but does **not truncate**.

### alertmanager

# alertmanager

Prometheus Alertmanager 0.26.0+ds (Ubuntu 24.04 package, verified via `--version`) running as `prometheus-alertmanager.service` on **mon** (user `prometheus`, port 9093). Third-party; mapped from server config only.

## Key finding: it runs with NO configuration
The live process cmdline is the bare binary `/usr/bin/prometheus-alertmanager` (verified via `ps`), because `ARGS=""` in `/etc/default/prometheus-alertmanager` and the stock unit passes no `--config.file` flag. So Alertmanager runs on **100% of the 0.26.0 built-in defaults**: single HTTP listener `0.0.0.0:9093`, in-memory state, **no config file loaded, no routing tree, no notification receivers, no webhook, no inhibit/silence config beyond the empty defaults**.

A full config file DOES exist at `/etc/prometheus/alertmanager.yml` (receivers: `vpsmon` -> webhook `http://127.0.0.1:8080/api/alertmanager`, `send_resolved: true`, bearer token from a credentials file; a default `vpsmon` receiver is also referenced by the empty routing tree it defines). **But it is not loaded by the running process**, so the vpsmon alert-intake integration is **inert**: no alert ever reaches `vpsmon:route:/api/alertmanager`. The L1/L2 edge for that webhook was therefore removed from the graph (recorded on both nodes as "intended but not active").

## What actually happens
Prometheus `alerting:` block pushes firing/resolved alerts from its 27 alert rules to Alertmanager's `/api/v2/alerts` (verified: prometheus -> alertmanager L2 `calls` edge, localhost:9093). Alertmanager accepts them, keeps them in memory, and displays them in its own web UI at `:9093`. It then routes them nowhere (no receivers) — so **firing alerts produce no webhook, no email, no notification to vpsmon or any operator channel**. This is a significant monitoring gap: the whole alerting pipeline ends at the Alertmanager UI.

## Logs / metrics
Logs: journald only (`journalctl -u prometheus-alertmanager`), stdout at the default `info` level; nothing non-default. Metrics: scraped by Prometheus job `alertmanager` (localhost:9093) — self metrics (`alertmanager_*`), confirmed series exist.

## Weak spots
- **Alerts go nowhere**: with no config loaded, the vpsmon integration defined on disk is dead; investigations are not triggered by alerts. Fix is a one-line `ARGS="--config.file=/etc/prometheus/alertmanager.yml"` change (not applied — read-only mode).
- Single instance, in-memory state: restart loses silences/active alerts (no `--cluster` / no persistence configured; defaults).
- UI/API on 0.0.0.0:9093 is unauthenticated (default).

### blackbox exporter

# blackbox exporter

Third-party synthetic probe exporter (Ubuntu package, 0.24.0-2ubuntu0.3), running on `mon` as the systemd unit `prometheus-blackbox-exporter.service` (user `prometheus`, flags from `/etc/default/prometheus-blackbox-exporter`). It listens on `0.0.0.0:9115` with two endpoints: `/probe` (runs a configured check) and `/metrics` (self metrics).

**Config** is a single file, `/etc/prometheus/blackbox.yml` (the blackbox YAML format has no include mechanism, so this is the full effective config). It defines two modules: `http_2xx` (prober http, 5 s timeout, only status 200 accepted, body must match `.+`) and `tcp_connect` (3 s timeout). The probe *targets* are not in this file — they live in `/etc/prometheus/file_sd/probes.yml`, consumed by prometheus job `blackbox` (metrics_path `/probe`), which relabels each target/module into `/probe` query params and replaces `__address__` with `localhost:9115`. Five probes, all against the vps1 edge: `home` (`http://vps1/`), `search` (`http://vps1/hotels?...`), `recommendations` (`http://vps1/recommendations?...`) and `partner-availability` (`http://vps1/partner/availability`) via `http_2xx`, plus `consul` (`vps1:8500`) via `tcp_connect`. The partner-availability probe hits the nginx `/partner/` location on vps1, which forwards to dead `127.0.0.1:9300`, so it is the natural indicator for that broken integration (probe series exist in Prometheus; live value not read this run).

**Metrics**: job `blackbox` provides `probe_success`, `probe_duration_seconds` etc. per probe; job `exporters` scrapes `:9115/metrics` (build info, config reload status) and is up.

**Logs**: journald only (`journalctl -u prometheus-blackbox-exporter`), stdout at the default info level — everything is distro default (unmodified package unit), so there is no non-default log to record and no log gap to fix: probe outcomes are carried by metrics, not logs.

### consul

# consul

Single-node HashiCorp Consul 1.21.5 (server) on vps1 (10.97.0.126), systemd unit `consul` (User=consul, Type=simple after override, Restart=always RestartSec=5). Config dir `/etc/consul.d/` with one file `consul.hcl` (no includes) plus an empty `consul.env` (loaded as EnvironmentFile).

Topology: datacenter `hotel`, `server=true`, `bootstrap_expect=1` — a single raft node; bind_addr auto-detected to the private IPv4, so gossip ports 8300–8302 are bound to 10.97.0.126 only. `client_addr=0.0.0.0`, so the HTTP/DNS API (:8500) and built-in UI (:8600, enabled via ui_config) are reachable from all interfaces. No ACLs and no auto_encrypt configured — anyone on the network can query/register.

Role: service registry + discovery for the whole hotel app. All Go services register through the shared client in `registry/registry.go` (name `srv-*`, unique id, gRPC health check every 5s, timeout 2s, deregister after 30m critical) and discover each other via `consul://` gRPC resolvers. Level 1 `talks_to` edges to consul exist for frontend, search, attractions and the other hotel services.

Data: `/opt/consul` (data_dir) holds raft state, serf, checks and services KV. Logs: journald at INFO level (log_level=INFO is the built-in default, so the effective log level is unchanged) — read with `journalctl -u consul` on vps1.

Telemetry/metrics: `/v1/agent/metrics` on :8500 with prometheus_retention_time=60s and disable_hostname=true (drops the host label); Prometheus scrapes it — check the prometheus.yml job in the prometheus service's stage. Note: repeated API calls from 127.0.0.1 returned HTTP 429 ("too many concurrent connections") during this stage, so the live service catalog could not be enumerated; the registered service set itself is evidenced by code (srv-* names) and the L1 graph rather than a live `consul catalog` output.

### hotel attractions

# hotel attractions

A small Go gRPC service (one binary, `attractions`) that answers "what's near this hotel?" It exposes three unary RPCs — `Attractions/NearbyRest`, `Attractions/NearbyMus`, `Attractions/NearbyCinema` — each taking `Request{hotelId}` and returning up to 5 nearby attraction ids (restaurants / museums / cinemas). All are called by the **hotel frontend** (hotel-detail flow, `services/frontend/server.go:458/515/572`). Runs on vps2 as `hotel@attractions`, gRPC :8089, metrics :9089, user `hotel`.

## Main flow
Each RPC: (1) looks the hotel's lat/lon up in mongo (`attractions-db.hotels`, Find by `hotelId`); (2) asks an **in-memory geo index** for KNearest (K=5, radius 10 km — constants in `server.go`); (3) returns the ids. There are 4 `go-geoindex` clustering indexes (hotels/restaurants/museums/cinemas), built at startup by `newGeoIndex*` loading the **whole** collection into RAM and **never refreshed** — so data added to mongo after start is not served until a process restart. Every RPC goes through the shared `obs` interceptor chain (panic recovery, per-method metrics, error logging) plus an otgrpc tracing span; each handler also opens a client span (`mongo_*`) around the hotels Find.

## Stores
MongoDB `attractions-db` on vps3:27024 (live URI in `/etc/hotel/config.json` → `AttractionsMongoAddress`, user `attractions`, `authSource=admin`; connection to pid→vps3:27024 verified). Collections: `hotels` (read on every RPC + seeded 6 at start), `restaurants`, `museums` (both seeded 6 at start via `obs.SeedOnce`, which also creates an asc index on the id field), `cinemas` (loaded but **not seeded by this service** — empty unless populated externally, so NearbyCinema may return nothing; unverified live). No cache is used (the memcache client in `main.go` is commented out).

## Calls / depends
Out: mongo (mongo-driver v1.12.2), consul register/deregister at start/stop (`registry.Client`, service name `srv-attractions`, gRPC health check 5s/2s, deregister after 30m), jaeger agent :6831/udp (jaeger-client-go, probabilistic sampler default 0.01, `LogSpans=false`). No payment/mail/external-API calls. Frameworks/deps: grpc v1.56.3, zerolog v1.31.0, prometheus/client_golang v1.17.0, google/uuid v1.4.0, go-geoindex.

## Config / settings
`/etc/hotel/config.json` (via `HOTEL_CONFIG`): `AttractionsPort=8089`, `AttractionsMongoAddress`, `consulAddress`, `jaegerAddress` (live values verified). Per-service `/etc/hotel/attractions.env` (values unreadable — env access blocked as secrets; inferred keys: `METRICS_PORT=9089`, `LOG_LEVEL`, `GC`, `TLS` [off by default], `JAEGER_SAMPLE_RATIO`). `AttractionsIP` is read by `main.go` but absent from config, so registration falls back to auto-detected local IP.

## Logs / metrics
Log: `journalctl -u hotel@attractions` (zerolog ConsoleWriter → stdout → journald; level from `LOG_LEVEL`, default info). Metrics: prometheus job `hotel`, target `vps2:9089` (label service=attractions) — `grpc_server_requests_total`/`grpc_server_request_duration_seconds`, `requests_in_flight`, `app_panics_total`, `mongo_op_duration_seconds` (per-command, from the driver command monitor), `build_info`. Traces in jaeger (mon, :16686).

## Weak spots (for investigations)
- **Stale in-memory indexes**: no refresh, so attraction results can lag the DB until restart.
- **cinemas not seeded** by the service → NearbyCinema likely returns empty (unverified live).
- `main.go` logs the full mongo URI at Info (password would be in the journal unless the driver redacts); the seed log messages reuse a misleading "museum DB" text for all three.
- Handler uses `log.Error().Msgf("Failed get hotels: ", err)` — two-arg `Msgf` with empty format, so the **actual error value is dropped** from the log (only "request failed" from the interceptor survives).

### hotel frontend

## hotel frontend (vps1)

**Role**: Edge HTTP gateway of the hotel system. Runs as `/opt/hotel/current/bin/frontend` (systemd `hotel@frontend`, user hotel) on vps1 behind nginx (`upstream hotel_frontend 127.0.0.1:5000`). Stateless aggregator: it owns no DB/cache/queue — all data comes from the 7 backend gRPC services it calls.

**Entry points (10 HTTP routes)**: `/` (embedded static web UI: index.html + Google-Maps JS, Cache-Control max-age=3600), `/hotels` (search: search.Nearby, then reservation.CheckAvailability + profile.GetProfiles **in parallel**, filter to available, GeoJSON out), `/recommendations` (recommendation.GetRecommendations + profile.GetProfiles), `/user` (login: user.CheckUser), `/review`, `/restaurants`, `/museums`, `/cinema` (each: user.CheckUser gate then review/attractions RPC), `/reservation` (user.CheckUser gate then reservation.MakeReservation — the booking path), `/healthz` (returns "ok", not metrics-wrapped). All business routes pass through: per-client token-bucket **rate limiter** (20 rps avg / 40 burst, 429+Retry-After) → obs.HTTP (per-route metrics, panic recovery, error log on ≥500) → TracedServeMux (jaeger span).

**Downstream (all gRPC via consul:// resolver, consul name srv-*)**: search, profile, recommendation, reservation, review, attractions (dialed eagerly at startup) and **user** (dialed lazily on first use, so frontend can start while user service is up). No gRPC timeouts set in code (only keepalive 120s). Two dial modes selected by `KnativeDns` config key (unverified which is live): DNS-suffix mode vs `?healthy=true` + round_robin client-side LB (registry.Client).

**Config**: `/etc/hotel/config.json` (HOTEL_CONFIG; root:hotel 0640, values unverified; keys: FrontendPort, FrontendIP, KnativeDomainName, jaegerAddress, consulAddress) + `/etc/hotel/frontend.env` (EnvironmentFile; names from code: LOG_LEVEL, GC, METRICS_PORT, JAEGER_SAMPLE_RATIO, TLS, MEMC_TIMEOUT; values unverified). TLS is off by default (TLS env var enables it; x509/ dir absent on vps1 → consistent with TLS off).

**Logs**: zerolog JSON → stdout → journald: `journalctl -u hotel@frontend`. Non-default bits: obsHTTP logs only failures ≥500 (with route+status), panic recovery logs "recovered from panic"; the per-client limiter's 429 rejections are **not** logged. Known code gap (suggestion 9 saved, still blocked by Jev as "may change behavior"): /hotels, /recommendations, /review, /reservation gRPC failure paths return the raw error with **no log line**, and /restaurants, /museums, /cinema dereference the gRPC response *before* checking err (nil → panic, recovered to 500). So backend RPC failures surface only as generic 500s.

**Metrics**: Prometheus job `hotel`, target vps1:9080 (verified: `http_requests_total{service="frontend"}` with route labels /, /hotels, /recommendations, /reservation, /user and codes 200/400/404/500). Also exposed: `http_request_duration_seconds`, `http_response_size_bytes`, `requests_in_flight`, `app_panics_total`, `app_log_messages_total`, `build_info`, and `grpc_client_requests_total`/`grpc_client_request_duration_seconds` (outgoing calls — key for seeing which backend is slow/failing).

**Surprising/weak spots**: (1) attraction handlers' response-before-err-check pattern panics on any attractions RPC error; (2) limiter has no eviction cap issue but 429s are unlogged and uncounted in metrics; (3) frontend does **not** register itself in consul (no Register call) — it is not a consul service, only a consumer; (4) no per-call gRPC deadline, so a hung backend blocks the handler goroutine; (5) `/user` and all auth routes take password in query string (appears in nginx access log).

### hotel geo

## hotel geo (vps2, gRPC :8083, metrics :9083)

Go gRPC service that answers "which hotels are near this lat/lon?". It loads all hotel coordinate points from MongoDB into an in-memory `geoindex.ClusteringIndex` at startup and serves k-nearest-neighbour queries from memory — there are no per-request database reads.

**Entry point:** one gRPC method, `Geo/Nearby` (takes lat/lon, returns up to 5 hotel IDs within 10 km), plus the standard gRPC health service. The only caller is hotel search, which dials it via the consul resolver (name `srv-geo`) as the first step of its `Nearby` flow (search → geo → rate).

**Flow:** `services/geo/server.go` `Server` builds the gRPC server (keepalive 120s, otgrpc tracing interceptor, optional TLS via the `TLS` env var which is off by default), registers itself in consul, then on `Geo/Nearby` runs `getNearbyPoints` → `index.KNearest(center, 5, 10km)`. The index is populated by `newGeoIndex`, which does a full `Find` of the `geo-db.geo` collection at startup.

**Storage:** one collection, `geo-db.geo` on mongod :27017 (vps3), fields `hotelId`, `lat`, `lon`, index on `hotelId`. `cmd/geo/db.go` seeds 80 sample points (6 fixed SF coordinates + 74 generated) via `obs.SeedOnce` only when the collection is empty, then creates the index. No cache, no queue.

**Calls out:** mongo (startup read + seed only), consul (register/deregister `srv-geo`, with a 5s gRPC health check), jaeger (spans over UDP :6831, probabilistic sampling default 0.01). No external/payment/mail/login APIs.

**Settings:** `/etc/hotel/config.json` (HOTEL_CONFIG) — `GeoPort=8083`, `GeoMongoAddress=vps3:27017 (user geo, authSource admin, password masked)`, `consulAddress=vps1:8500`, `jaegerAddress=mon:6831`. `GeoIP` is NOT set, so the consul registration falls back to auto-detecting the first non-loopback local IP. Env file `/etc/hotel/geo.env` supplies `LOG_LEVEL` (default info), `METRICS_PORT` (=9083), `GC`, `JAEGER_SAMPLE_RATIO`, `TLS`.

**Logs:** zerolog to stdout (RFC3339, svc=geo), captured by journald → `journalctl -u hotel@geo`. Default level is info; request-level detail in `getNearbyPoints` is logged at **Debug** (lat, lon, count found, farthest km), and the per-point trace is at Trace — both off by default, so a slow/empty result is visible only if LOG_LEVEL is raised. No log-configuration gap found (Debug line already carries the useful context).

**Metrics:** prometheus job `hotel`, target `vps2:9083`. Live series include `grpc_server_requests_total`, `grpc_server_request_duration_seconds` (by method `/geo.Geo/Nearby` and `/grpc.health.v1.Health/Check`), `requests_in_flight`, `app_panics_total`, `app_log_messages_total`, `mongo_op_duration_seconds`, `build_info` (commit d220b59).

**Dependencies (declared in go.mod):** grpc v1.56.3, mongo-driver v1.12.2, hailocab/go-geoindex (ClusteringIndex), rs/zerolog v1.31.0, uber/jaeger-client-go v2.30.0+incompatible.

### hotel profile

hotel profile is a Go gRPC service (vps2, unit hotel@profile, gRPC :8081) that returns hotel profiles. It is read-only: a single RPC, Profile/GetProfiles, takes a list of hotelIds (+ locale) and returns the matching Hotel messages (id, name, phoneNumber, description, address; images is in the proto but never populated).

Main flow: GetProfiles is cache-first. It does a memcached GetMulti against the profile cache (vps2:11212, key = hotelId, value = JSON-marshalled Hotel, no TTL set). Every hit is used as-is; every miss spawns a goroutine that does a mongo FindOne on profile-db.hotels (vps3:27018) by id, then writes the result back to memcached with Set. Results are merged under a mutex. All misses are fetched concurrently, so a cold request fans out many mongo reads at once.

Startup work (cmd/profile/db.go initializeDatabase): connects to ProfileMongoAddress, and via obs.SeedOnce inserts 80 hardcoded SF hotels (ids 1-80) into profile-db.hotels if the collection is empty, and ensures an ascending index on id. It also registers the service as srv-profile in Consul (vps1:8500) with a gRPC health check every 5s, and starts a Jaeger tracer (UDP to mon:6831, probabilistic sampling, JAEGER_SAMPLE_RATIO default 0.01). On SIGTERM it deregisters and stops gracefully.

Storage: one collection, profile-db.hotels (80 seeded docs). One cache: the profile memcached. No writes outside startup seeding and the cache Set; no queue, no files, no payment/mail/login path.

Log & metrics: zerolog JSON to stdout -> journald; read with `journalctl -u hotel@profile`, level info by default (LOG_LEVEL in /etc/hotel/profile.env, which is masked/unreadable). Metrics on :9081 scraped by Prometheus job `hotel` (instance vps2:9081): grpc_server_requests_total, grpc_server_request_duration_seconds, cache_requests_total (hit/miss/error), mongo_op_duration_seconds (ok/error), requests_in_flight, app_panics_total, app_log_messages_total, build_info.

Weak spots (verified in code): (1) the mongo FindOne error path logs `Msgf("Failed get hotels data: ", err)` — the format string has no verb so the actual error is dropped, masking cache-miss failures; (2) a FindOne not-found still appends a nil Hotel and caches it as "null" with no TTL, so a missing id stays cached; (3) cache Set has no expiration. Config comes from /etc/hotel/config.json (HOTEL_CONFIG) + /etc/hotel/profile.env (EnvironmentFile); addresses and LOG_LEVEL/TLS values in the env file are masked.

### hotel rate

hotel rate is a small Go gRPC service (vps2, unit hotel@rate, port 8084, metrics 9084) with exactly one business route, Rate/GetRates: given a list of hotel ids (inDate/outDate are in the Request but never used by the handler), it returns the hotels' rate plans sorted descending by total rate. It is called only by hotel search, whose Nearby() fetches geo hotel ids and then asks rate for their rates (services/search/server.go). Work flow: the shared obs.ServerInterceptor (metrics, panic recovery, error logging) and the otgrpc tracing interceptor wrap every call; rate.Server.GetRates does a cache-aside: memcached GetMulti on keys rate:<hotelId> (vps2:11211), and for every miss a goroutine runs a FULL unfiltered Find on rate-db.inventory in Mongo (vps3:27019, rate user, authSource=admin), appends every row, and sets the cache key (TTL 45 days) in a fire-and-forget goroutine whose error is ignored.

Storage: one Mongo collection rate-db.inventory (seeded with ~28 test docs at startup by obs.SeedOnce only when empty, hotelId index) and the memcached rate instance (128 MB). It registers itself in consul (vps1:8500) as srv-rate with a 5s gRPC health check, and reports jaeger spans to mon:6831/udp (spans: memcached_get_multi_rate, mongo_rate).

Config: flat /etc/hotel/config.json read via $HOTEL_CONFIG; rate uses RatePort=8084, RateIP, RateMongoAddress, RateMemcAddress=vps2:11211, jaegerAddress, consulAddress. Env: LOG_LEVEL (default info), GC (100), MEMC_TIMEOUT (2s), TLS (off unless set), METRICS_PORT=9084. Logs: zerolog stdout to journal (journalctl -u hotel@rate); trace-level memc hit/miss lines only when LOG_LEVEL=trace.

Known weak spots (evidence in code): (1) on cache miss the Mongo Find uses an empty bson.D{} filter, so every miss reads and returns the whole collection regardless of requested hotel; (2) the per-miss goroutine re-scans per hotel id, multiplying work; (3) the memcached Set error is swallowed, so cache-fill failures are invisible; (4) the Find error is logged with a Msgf whose %s argument is missing, dropping the error text (code log suggestion saved); (5) a memc GetMulti error triggers log.Panic() inside the request; (6) inDate/outDate in the request are accepted but ignored.

Metrics: Prometheus job=hotel instance vps2:9084 (service=rate) — grpc_server_requests_total / grpc_server_request_duration_seconds, cache_requests_total (hit/miss/error), mongo_op_duration_seconds, requests_in_flight, app_panics_total, build_info; the cache itself is covered by job=memcached vps2:11211 (cache=rate) and the DB by job=mongodb vps3:27019 (db=rate). Unverified: exact LOG_LEVEL/TLS values in /etc/hotel/rate.env (file unreadable); declared go.mod versions (no running version check).

### hotel recommendation

# hotel recommendation

gRPC service on vps2 (`hotel@recommendation`, binary /opt/hotel/current/bin/recommendation, gRPC :8085, metrics :9085). It serves one business RPC, `Recommendation/GetRecommendations` (plus the gRPC health endpoint that consul checks every 5s). The request carries `require` = `dis` | `rate` | `price` and optional lat/lon; the response is the hotel ids with the best score: closest for `dis` (go-geoindex distance, score = -distance/1000), highest `rate`, or highest `price`; ties return all winners. An unknown `require` produces a warn log and an empty result, not an error. The only in-system caller is hotel frontend's `/recommendations` route (consul:// name `srv-recommendation`, services/frontend/server.go:334).

Flow: at startup main.go reads the config (HOTEL_CONFIG=/etc/hotel/config.json), connects to MongoDB (key `RecommendMongoAddress` → mongod@recommendation vps3:27020, db `recommendation-db`), seeds the `recommendation` collection with 80 hardcoded test hotels when empty (obs.SeedOnce, hotelId index), then `loadRecommendations` reads the whole collection once into an in-memory map. All serving is in-memory: no per-request DB, no memcached, no queues. Every route passes through the shared obs.ServerInterceptor (request counts, duration, panic recovery, failure logging) plus the otgrpc tracing interceptor; spans go to jaeger at mon:6831/udp with 1% probabilistic sampling by default (JAEGER_SAMPLE_RATIO raises it).

Settings: config keys RecommendPort / RecommendIP / RecommendMongoAddress; env from /etc/hotel/recommendation.env (root-only, live values unverified): LOG_LEVEL (default info; empty maps to ERROR level), GC, METRICS_PORT (9085 verified via ss), optional TLS (requires x509 certs in CWD; whether enabled is unverified), JAEGER_SAMPLE_RATIO. Registers/deregisters `srv-recommendation` in consul vps1:8500 (gRPC check 5s/2s, deregister after 30m critical).

Logs: zerolog console to stdout → journald; read with `journalctl -u hotel@recommendation`. Gap: `loadRecommendations` drops the actual error text (Msgf format 'Failed get hotels data: ' has no verb) and discards the `curr.All` error, so a failed startup read leaves the service silently answering empty with nothing useful in the journal. A code-log suggestion fixing this exists as id 3 (Jev flagged it as possible behavior change; one revision left, or ask the developer).

Metrics: prometheus job=hotel, instance vps2:9085 (service=recommendation, verified up): grpc_server_requests_total and grpc_server_request_duration_seconds (live series for both /recommendation.Recommendation/GetRecommendations and /grpc.health.v1.Health/Check), mongo_op_duration_seconds (startup ops only), app_log_messages_total, build_info. DB side: job=mongodb vps3:27020 (db=recommendation).

Weak spots: the hotels snapshot is loaded once per process — collection changes are invisible until restart; the startup read error path is under-logged (above); frontend parses lat/lon from query strings with ignored errors and rejects invalid `require` itself (400).

### hotel report

# hotel report (vps2)

Oneshot report job, no listener. Triggered by hotel-report.timer (OnCalendar *:05,35, Persistent; verified active) which runs hotel-report.service (Type=oneshot, User=hotel, OOMScoreAdjust=-500) executing /opt/hotel/current/bin/report (cmd/report). It builds the nightly occupancy report: every reservation joined with its hotel's profile, written as gzip CSV to $REPORT_DIR.

Main flow: read config from $HOTEL_CONFIG (/etc/hotel/report.json, root-only; keys ReportReserveMongoAddress and ReportProfileMongoAddress) -> connect to two mongods on vps3 -> load all hotels from profile-db.hotels (mongod@profile :27018) into an in-memory map keyed by hotel id (decode errors silently skip docs) -> stream reservation-db.reservation (mongod@reservation :27021) sorted by _id with BatchSize=REPORT_BATCH_SIZE (10000 via drop-in /etc/systemd/system/hotel-report.service.d/batch.conf; code default 20000) -> join in memory -> write occupancy-YYYY-MM-DD.csv.gz (UTC date) in REPORT_DIR=/var/lib/hotel-report via a .tmp file + rename. Re-runs within the same day overwrite the day's file. Two CSV.gz files (~13 MB each) observed in the directory.

Stores/calls: read-only on two collections (no writes to mongo); only outside calls are those two mongo connections. No consul registration, no jaeger/tracing, no HTTP client in this binary (shared obs/registry code is not used here). A reservation whose hotelId has no profile produces a row with empty hotel columns (zero-value struct), not an error.

Settings: HOTEL_CONFIG, REPORT_DIR, REPORT_BATCH_SIZE (unit + drop-in, all verified); METRICS_PORT is NOT set, so obs.Init opens no /metrics listener and there is no Prometheus target for this job (prometheus job 'hotel' on mon lists only vps2:9081-9089). Practical health signal: systemd unit Result=/timer state.

Logs: zerolog console to stdout -> journald (default). `journalctl -u hotel-report`: profile count, per-batch progress with running total, skipped reservation docs (with decode error), fatal errors, and a final line 'report <path>: N reservations in <duration>' (printed via fmt.Printf). No file logs, no non-default log config.

Known gap (code suggestion 4 saved): flush() ignores csv.Writer.Write / w.Error and the profile cursor never checks cur.Err, so a disk/gzip failure mid-run can leave a truncated CSV with exit 0; missing-profile rows are also silent. Suggested patch adds error/warn lines only (Jev 0.41).

Dependencies: go.mongodb.org/mongo-driver v1.12.2, github.com/rs/zerolog v1.31.0 (shared repo go.mod, single build for all services).

### hotel reservation

Hotel reservation is a leaf gRPC booking/availability service on vps2 (systemd unit hotel@reservation, binary /opt/hotel/current/bin/reservation, gRPC :8087, metrics :9087). It exposes exactly two business RPCs plus the standard grpc_health_v1 health endpoint (used by Consul's 5s check):

- MakeReservation (server.go:93) — books one hotel over a date range. For each night it checks the booked count (memcached first, then mongo `reservation`), compares against hotel capacity (memcached `hotelId_cap`, then mongo `number`), and if there are enough rooms inserts one reservation document per night. It is called only by the frontend `/reservation` handler.
- CheckAvailability (server.go:224) — read-only; given a list of hotels it returns the subset that still have rooms, using GetMulti on capacity + per-night count keys with concurrent mongo Finds on cache miss. Called only by the frontend `/hotels` handler.

Data (all in database `reservation-db` on mongod@reservation, vps3:27021, auth via the ReserveMongoAddress URI):
- `reservation` collection (one doc per night: hotelId, customerName, inDate, outDate, number) — written on booking, read on checks.
- `number` collection (per-hotel room capacity) — read-only at request time.
Both are seeded once at startup by initializeDatabase (cmd/reservation/db.go) via obs.SeedOnce when empty, which also creates indexes. A third resource is the reserve memcached (vps2:11213), used cache-aside with keys `hotelId_inDate_outDate` (booked count) and `hotelId_cap` (capacity); no TTL is set, so values persist until LRU eviction.

This service has no outgoing gRPC clients — it is a pure leaf. Its only outside calls are: its own MongoDB (27021), its own reserve memcached (11213), Consul (vps1:8500, register/deregister srv-reservation + health), and Jaeger (mon:6831/udp, spans from the otgrpc interceptor plus manual spans).

Config: /etc/hotel/config.json (ReservePort/ReserveIP/ReserveMongoAddress/ReserveMemcAddress/consulAddress/jaegerAddress; root-only, live values masked) selected by HOTEL_CONFIG, plus /etc/hotel/reservation.env (LOG_LEVEL, GC, MEMC_TIMEOUT, METRICS_PORT, optional TLS/JAEGER_SAMPLE_RATIO — values unverified, root-only). The interceptor chain (otgrpc then obs.ServerInterceptor) adds OpenTracing spans, request metrics, panic recovery and failure logging; obs.MongoMonitor adds mongo_op_duration_seconds.

Logs: zerolog to stdout captured by journald — read with `journalctl -u hotel@reservation` (default level info; trace-level cache hit/miss lines appear only under LOG_LEVEL=trace). Metrics: covered by job=hotel (vps2:9087, service=reservation, incl. hotel_business_events_total{event=make_reservation,result=booked|no_rooms}), with the cache via job=memcached (cache=reservation, vps2:11213) and the DB via job=mongodb (db=reservation, vps3:27021). Traces in Jaeger.

Known weak spots (evidence in code): the cache-aside Set calls set no TTL, so a stale booked-count can overstate availability; and both RPCs log mongo Find/decode errors with a Msgf format string that has no %v, dropping the actual error text on the cache-miss path (same defect as hotel rate) — a code-log suggestion was saved to add %v and hotelId/date context. MakeReservation also only honours req.HotelId[0] and does an unguarded InsertOne loop with no transaction, so a partial failure mid-booking can leave some nights written without the rest.

### hotel review

# hotel review

gRPC-only service on vps2 (unit `hotel@review`, binary `/opt/hotel/current/bin/review`, port 8088, metrics :9088). It has exactly one business route, `Review/GetReviews(hotelId)`, which returns all guest reviews for a hotel. The only caller is hotel frontend (gRPC via consul service name `srv-review`); the frontend's L2 edge is deferred to its own stage.

Main flow (all in `services/review/server.go`, `GetReviews` at line 111): memcached Get on key `<hotelId>` (no prefix, no TTL) against memcached@review vps2:11214 (64 MB). On a miss it reads `review-db.reviews` (mongod@review vps3:27023) with `Find {hotelId}`, marshals the list to JSON and memcached-Set's it (fire-and-forget, error ignored); on a hit it unmarshals the cached JSON. Any non-miss memcache error calls `log.Panic`, crashing the process (systemd restarts it). At startup it seeds the collection with 6 test reviews (hotelIds 1 and 2) only when empty, and creates an ascending index on `hotelId` (obs.SeedOnce). There is no runtime write path for reviews. It registers `srv-review` in consul (vps1:8500) with a 5s gRPC health check and reports spans to jaeger (mon:6831/udp, default 1% sampling). Request handling goes through the shared obs interceptor chain (otgrpc + ServerInterceptor: in-flight gauge, panic recovery, per-method metrics, error logging).

Settings: keys in `/etc/hotel/config.json` (path from `HOTEL_CONFIG`) — ReviewPort=8088, ReviewMemcAddress=vps2:11214, ReviewMongoAddress (user `review`, authSource=admin), consulAddress=vps1:8500, jaegerAddress=mon:6831 (all verified live); the `ReviewIP` key is absent, so the registered address is auto-detected. Env file `/etc/hotel/review.env` (root-only, values unverified) supplies LOG_LEVEL, GC, MEMC_TIMEOUT (default 2s), JAEGER_SAMPLE_RATIO, METRICS_PORT and optional TLS.

Logs: zerolog console output to stdout, captured by journald — `journalctl -u hotel@review`. Metrics: Prometheus job `hotel`, instance vps2:9088, service label `review` (grpc_server_requests_total, grpc_server_request_duration_seconds, cache_requests_total, mongo_op_duration_seconds, etc.).

Weak spots: (1) the review cache has no TTL, so reviews inserted into mongo after a hotel's first fetch are never served again for that hotel; (2) error text in three GetReviews error logs is dropped (Msgf without `%v`) and the cursor's `All()` error is discarded — code-log suggestion id 6 saved; (3) a memcache error panics the process (restart loop under cache failure); (4) `main.go` logs the masked mongo URI and mislabels the review DB as "rate DB" (copy-paste leftovers).

### hotel search

# hotel search

Thin gRPC aggregator on vps1 (systemd unit `hotel@search`, binary /opt/hotel/current/bin/search, gRPC :8082, metrics :9082). It has exactly one business route: `Search/Nearby(lat, lon, inDate, outDate) -> hotelIds`, called by the frontend's `/hotels` handler (frontend/server.go searchHandler, via consul name `srv-search`). Flow: `geo.Nearby` (srv-geo, vps2:8083) gets nearby hotel ids, then `rate.GetRates` (srv-rate, vps2:8084) filters to hotels with a rate plan for the dates; the id list is returned in rate-plan order. A ranking algorithm is a TODO in the code (geo distance / price / reviews not implemented).

The service stores nothing: no mongo, no memcached, no files (verified by imports and grep of services/search). It is stateless, so all its data problems are really geo/rate problems. It registers `srv-search` in consul (vps1:8500) with a 5s gRPC health check on :8082 and reports spans to jaeger (mon:6831/udp, default sample 0.01).

Settings: /etc/hotel/config.json (SearchPort, SearchIP, KnativeDomainName — empty so clients use the consul resolver with round_robin; non-empty would switch to knative DNS — plus consulAddress, jaegerAddress) and /etc/hotel/search.env (LOG_LEVEL default info, GC, METRICS_PORT=9082, TLS, JAEGER_SAMPLE_RATIO); env file values unverified (root-only).

Logs: journald, `journalctl -u hotel@search` (zerolog to stdout, default info). Failure logging is generic: the shared obs interceptor logs only method + status code; Nearby itself logs nothing at its two error returns (no error text, no lat/lon/dates), so the failing downstream (geo vs rate) is not identifiable from the log. Code-log suggestion id 7 fixes this. Trace-level per-hotel lines exist but only with LOG_LEVEL=trace.

Metrics: prometheus job `hotel` target vps1:9082 (labels service=search, host=vps1, role=edge); per-method server request/duration counters (method `/search.Search/Nearby`), client request/duration for the geo and rate calls, requests_in_flight, build_info.

### hotel traffic generator

# hotel traffic generator (third-party)

Background load generator running on **mon** as `hotel-traffic.service` (user `traffic`, `Restart=on-failure`), a single standalone Python 3 stdlib script at `/opt/hotel-traffic/hotel-traffic.py` (not part of the repo). It generates steady test load for the hotel site so the system can be observed under traffic.

## What it does
- 8 worker threads drive the DeathStarBench mixed workload at 15 RPS total (env `TRAFFIC_RPS=15`): ~60% `GET /hotels` (search), ~39% `GET /recommendations`, ~0.5% `POST /user` (login), ~0.5% `POST /reservation`, plus ~3% "abandoned" requests (30 ms patience, counted as web noise) and ~2% bot/scanner requests hitting 4xx paths (`/.env`, `/admin`, `/wp-login.php`, ...).
- A separate journeys thread every 10 s runs login → search → reserve.
- All requests go to `HOTEL_URL=http://vps1` — i.e. vps1 **nginx :80**, which forwards to the hotel frontend on :5000. Per-request timeout is 10 s.

## Observability
- It counts every action, failure (by reason: `http_4xx/5xx`, `timeout`, `connectionrefused`, ...) and latency in memory only, and serves Prometheus text at **0.0.0.0:9300 `/metrics`** (all other paths 404). Scraped by prometheus job **`traffic`** (health=up). Metrics: `sim_actions_total{action}`, `sim_action_failures_total{action,reason}`, `sim_action_latency_seconds_sum{action}`.
- Logs: only `journalctl -u hotel-traffic` (systemd). In normal operation it is silent — the script has no logging and the HTTP access log is explicitly suppressed. Failure/latency detail lives in the Prometheus metrics, not in logs.

## Weak spots / surprising
- All counters are **in-memory**: a restart or `systemd` reload zeroes them; failure history is lost (rate/average survive in Prometheus history only).
- The HTTP server answers `0.0.0.0:9300` on mon — open to the network, though it only serves counters (no secrets).
- On vps1, nginx has `location /partner/ { proxy_pass http://127.0.0.1:9300; }`, but nothing listens on 9300 on vps1 (the generator runs on mon) — that proxy path is likely a dead/502 target; a blackbox probe `partner-availability` hits it (probe_success value unverified).
- No tracing, no persistence, no config beyond three env vars (`HOTEL_URL`, `TRAFFIC_RPS`, `METRICS_PORT`); unenv'd defaults are 8 workers, 10 s journeys, 15 RPS.

### hotel user

# hotel user

gRPC login/credential-check service on vps2 (unit `hotel@user`, gRPC :8086, metrics :9086). It answers exactly one business RPC, `User/CheckUser` (request `{username,password}`, response `{correct:bool}`): it sha256-hashes the request password and compares it against an **in-memory** `username -> sha256(password)` map. The frontend calls it as a login gate before `/user`, `/review`, `/restaurants`, `/museums`, `/cinema` and `/reservation` (via consul name `srv-user`, dialed lazily). A standard gRPC health endpoint is also exposed (consul 5s GRPC check, deregister after 30m).

## Main flow
Work starts only from `CheckUser` (plus the health check). The request passes through `obs.ServerInterceptor` (tracing first via otgrpc, then metrics/panic-recovery/failure logging) into `user.Server.CheckUser`. There is no per-request database access: at startup `Server.Run` calls `loadUsers`, which does a full `Find` of `user-db.user` and caches every row in the in-memory map. So all logins after startup are served from memory.

## Stores
One collection: `user-db.user` on mongod `user` (vps3:27022), fields `username` + `password` (sha256 hex), index on `username`. At startup it is seeded with 501 test users (`Cornell_0..500`, `cmd/user/db.go`) via `obs.SeedOnce` when empty, then read once by `loadUsers`. No memcached, no other tables, no queues.

## Calls
Outgoing: mongo 27022 (startup connect + seed + one Find only), consul 8500 (register/deregister), jaeger 6831/udp (spans). No memcached, no other gRPC/HTTP clients (verified by imports).

## Settings
`/etc/hotel/config.json` (keys `UserPort`, `UserIP`, `UserMongoAddress`, `consulAddress`, `jaegerAddress`) and `/etc/hotel/user.env` (`LOG_LEVEL`, `GC`, `MEMC_TIMEOUT`, `METRICS_PORT`, `JAEGER_SAMPLE_RATIO`, `TLS`). Both are root:hotel 640 and not readable by the monitor user, so values are unverified here (METRICS_PORT=9086 and port 8086 are confirmed by the live prometheus target and `ss`). TLS defaults off; LOG_LEVEL defaults info.

## Depends
mongo-driver v1.12.2, grpc v1.56.3, zerolog v1.31.0, consul/api v1.26.1, jaeger-client-go v2.30.0, opentracing-go v1.2.0, grpc-opentracing, prometheus client_golang v1.17.0 (running versions unverified).

## Logs & metrics
Logs: zerolog to stdout -> journald, `journalctl -u hotel@user` (level from LOG_LEVEL, default info). Metric coverage: prometheus job `hotel`, target `vps2:9086` — `grpc_server_requests_total{service="user"}` (methods `/user.User/CheckUser` and health), plus `grpc_server_request_duration_seconds`, `requests_in_flight`, `app_panics_total`, `mongo_op_duration_seconds`, `build_info`, `app_log_messages_total` via the shared obs package.

## Surprises / weak spots
- The user service does **not** increment `obs.Business` (`hotel_business_events_total`), so — unlike reservation — there is **no login business metric**; login outcomes are only visible via the gRPC OK/fail codes and Trace-level logs.
- `CheckUser` only logs at **Trace** level, so the per-request path is invisible at the default INFO level.
- `loadUsers` logs mongo errors with `Msgf("Failed get users data: ", err)` — the format string is missing `%v`, so the real error (connection/auth/decode) is **dropped from the log**. Since the credential map is loaded only at startup, a failed load silently degrades every login. Code-log suggestion **id 8** saved to fix both `Msgf` calls (same bug class as reservation id 5 / review id 6).

### jaeger

# jaeger (third-party)

Jaeger 2.23.0 (OTel-collector-based binary) running as systemd unit `jaeger.service` on **mon** (`/usr/local/bin/jaeger --config /etc/jaeger/config.yaml`, user jaeger, MemoryMax=400M, Restart=on-failure). It is the system's distributed-tracing collector for the 10 hotel Go services.

**Config** (single self-contained file, no includes — verified on mon): receivers `otlp` (gRPC :4317, HTTP :4318) and `jaeger` (thrift_compact UDP :6831); `batch` processor; exporter `jaeger_storage_exporter` into the in-memory backend `mem` (max_traces 20000); extensions `jaeger_query` (HTTP :16686) and `healthcheckv2` (:13133); telemetry metrics `basic` pulled on :8888; telemetry logs level `info`.

**Actual data path**: hotel services use `jaeger-client-go` (`tracing/tracer.go`) with the address from the `jaegerAddress` key of /etc/hotel/config.json = `mon:6831` (verified), so only the **UDP :6831 thrift receiver is in use**; OTLP 4317/4318 are configured but unused by the hotel app. Client-side sampling is probabilistic, default 1%, overridable per service via env `JAEGER_SAMPLE_RATIO`; flush interval 1 s; `LogSpans=false`.

**Storage is purely in-memory**: no disk data dir, all traces lost on restart or when the 20,000-trace cap evicts old ones. With MemoryMax=400M and hotel-traffic generating 15 RPS, memory pressure is a known weak spot.

**Logs**: otel-collector telemetry goes to the journal at level `info` — `journalctl -u jaeger` (no unit-level journal overrides; /etc/jaeger/ contains only config.yaml). Level `info` is the otel-collector default, so nothing here is non-default.

**Metrics**: Prometheus job `jaeger` scrapes `localhost:8888` on mon (scrape interval 5 s per prometheus.yml). Active series verified: `otelcol_receiver_{accepted,failed,refused}_spans` (receiver=jaeger, transport=udp_thrift_compact — confirms live UDP traffic), `otelcol_exporter_{sent_spans,in_flight_requests}`, `otelcol_process_*`.

**Querying**: UI/API at http://<mon>:16686 (bound 0.0.0.0), health at :13133.

### memcached (x4)

# memcached (x4)

Four single-purpose memcached 1.6.24 instances on vps2 (systemd template `memcached@.service`, one per cache), each fed from its own one-flag-per-line config file (`/etc/memcached-{rate,profile,reserve,review}.conf`, no includes). Each instance is the dedicated cache for one hotel service, connected via the ASCII text protocol (binary disabled with `-U 0`):

- **rate** :11211 ← hotel rate (config key `RateMemcAddress=vps2:11211`)
- **profile** :11212 ← hotel profile
- **reserve** :11213 ← hotel reservation
- **review** :11214 ← hotel review

## Config / settings
Verified live: all four bind **0.0.0.0** (non-default; default is localhost-only) — reachable from any interface, and memcached has no auth of its own, so network reachability is the only protection. Memory: **128 MB** for rate/profile/reserve (`-m 128`), but **64 MB for review** (`-m 64`) — a deliberate or leftover asymmetry worth watching for eviction pressure on the review cache. All run `-t 2` threads, `-c 1024` connections (built-in default), user `memcache`, foreground under systemd (`Restart=on-failure`, no `-d`). The unit builds the command line with `grep -v '^#' /etc/memcached-%i.conf | tr '\n' ' '`, so the conf files are the single source of truth.

## Logs
Journal only: `journalctl -u memcached@{rate,profile,reserve,review}`. No `-v`/`-vv` flags, so memcached logs its default startup/status lines only (bind address, pid, version) — it has no per-request logging and no configurable log level. No log suggestion made: runtime health (hits/misses/evictions/memory/connections) is fully covered by the Prometheus exporter, and the journal covers startup/bind failures.

## Metrics
Prometheus job `memcached` (prometheus.yml lines 45–55) scrapes four targets `vps2:11211`–`vps2:11214` with labels `cache=rate|profile|reservation|review`, relabeled to the multi-target **memcached_exporter** (`/usr/local/bin/memcached_exporter --memcached.address="" --web.listen-address=:9150`, unit `memcached_exporter.service`, user `memcached_exporter`): every target is redirected to `vps2:9150?target=localhost:<port>`. ~77 metric names are live (verified in Prometheus): `memcached_commands_total{command,status}` (per-command hit/miss), `memcached_current_items`, `memcached_current_bytes`, `memcached_limit_bytes`, `memcached_items_evicted_total`, `memcached_items_reclaimed_total`, slab detail, LRU-crawler counters, connection counters. Also a second scrape via job `exporters` (instance `vps2:9150`).

## Notes for investigations
- Eviction/miss-rate trends per cache are queryable (`memcached_commands_total{command="get",status="miss"}`, `memcached_items_evicted_total`); a miss-rate spike localizes cache pressure to one hotel service.
- review cache has half the memory of the others — suspect first when review lookups degrade.
- All caches are exposed on 0.0.0.0 without auth; treat any host that can reach vps2 as able to read/flush these caches.
- No data on disk: cache contents are rebuildable; a restart is low-risk (journal + restart policy handle the process).

### mongodb (x8)

MongoDB (x8) — one mongod 8.0.38 per hotel domain, all on vps3, each a standalone instance (no replica set) with its own data dir, port and log. Ports map to domains: geo :27017, profile :27018, rate :27019, recommendation :27020, reservation :27021, user :27022, review :27023, attractions :27024.

Config: 8 per-instance files /etc/mongod-<name>.conf, all structurally identical (only dbPath / net.port / systemLog.path differ). They are the *deployed* copies; the source of truth is /etc/hotel-infra/mongod/ and the infra-sync job (every 10 min) copies any changed .conf to /etc/mongod-<name>.conf and restarts mongod@<name> — so an edit must land in /etc/hotel-infra/mongod/ to survive. No includes in any file. Uniform non-default settings: net.bindIp 0.0.0.0 (all interfaces — reachable on the private subnet), security.authorization enabled, storage.wiredTiger engineConfig cache_size=100M, operationProfiling mode off with slowOpThresholdMs 100 (default). Storage: WiredTiger, dbPath /var/lib/mongodb-<name>; reservation is by far the largest data dir (~24M) vs ~500K for the others.

Logs: systemLog destination=file to /var/log/mongodb/<name>.log, logAppend true, logRotate reopen (default is rename). Rotation is handled by /etc/logrotate.d/mongodb-instances: daily, rotate 7, compress, delaycompress, postrotate sends USR1 to mongod (logRotate reopen → mongod reopens the same path). So ~7 days retention.

Metrics: mongodb_exporter v0.55.0 runs as a single process (unit mongodb_exporter, user mongodb_exporter, creds from /etc/default/mongodb_exporter) on :9216 with --collect-all --compatible-mode and 8 --mongodb.uri connections (one per localhost:270xx). Prometheus has job mongodb (8 static targets vps3:270xx relabeled to vps3:9216?target=mongodb://localhost:<port>, labeled db/host/role) plus job exporters scraping the exporter's own :9216; all up. Rich mongodb_ss_* / dbstats series available for diagnosis.

Caller mapping (from L1 talks_to / hotel config): each Go service talks to its matching instance — geo→:27017, profile→:27018, rate→:27019, recommendation→:27020, reservation→:27021, user→:27022, review→:27023, attractions→:27024 — and the hotel report job reads reservation-db (:27021) and profile-db (:27018) directly.

Surprising / weak spots: every mongod is bound 0.0.0.0 with auth on but no network segmentation (any host on the subnet that knows a credential can reach any instance). Profiler is off, so no system.profile capture — slow ops are only seen via slowOpThresholdMs(100ms) log lines and exporter metrics. WT cache is a flat 100M on every instance, including the much larger reservation.

### nginx

# nginx (vps1)

Edge reverse proxy, nginx/1.24.0 (Ubuntu), unit `nginx`. Effective config fully read: `/etc/nginx/nginx.conf` (near package default; `conf.d/` and `modules-enabled/` empty, `sites-available/default` not enabled) + `/etc/nginx/sites-enabled/hotel` — the only enabled vhost, a standalone copy (not a symlink) of `sites-available/hotel`.

Two listeners (both live-verified with ss): `0.0.0.0:80` (default_server, the public entry — hotel frontend :5000 is the only real backend; also load from the traffic generator on mon and blackbox probes) and `127.0.0.1:8080` (loopback-only `stub_status` for the nginx-prometheus-exporter :9113, access_log off, no auth — loopback-only is the protection).

Flow: `location /` → upstream `hotel_frontend` (127.0.0.1:5000, keepalive 32, HTTP/1.1, Host + X-Forwarded-For, connect 3s / read 30s) → hotel frontend (all its routes). `location /partner/` → `http://127.0.0.1:9300`, but nothing listens on vps1:9300 (ss-verified; the traffic generator's :9300 runs on mon) — a dead route expected to 502, which the blackbox probe `partner-availability` targets (series exists, value unverified).

Logs: vhost access log `/var/log/nginx/hotel_access.log` uses a custom `hotel` format with `rt=$request_time`, `urt=$upstream_response_time`, `us=$upstream_status` — the main edge log for splitting nginx vs upstream time; error log `hotel_error.log` at warn (default is error). Global `access.log`/`error.log` exist but are 0 bytes (vhost overrides). Rotation: stock logrotate (daily, 14, compress) plus `job:weblog-archive` xz copies the access log to `/var/backups/weblogs` without truncating (live file grows, ~10 MB in ~1h at 15 RPS).

Metrics: prometheus job `nginx` (vps1:9113, up) via stub_status; job `blackbox` probes :80. No code-log suggestions (third-party, config only); the config is already log-complete for this setup (custom format carries upstream timing) — no config-log gap found.

Weak spots (evidence-backed): (1) dead `/partner/` upstream — 502 by construction until fixed; (2) `sites-enabled/hotel` is a drifted copy of `sites-available/hotel` — edits to sites-available silently do nothing; (3) unbounded live access-log growth between the 20-min archive job and daily logrotate; (4) vps1 is the RAM-tightest host and hosts both nginx and the frontend.

### nginx exporter

# nginx exporter

Third-party Prometheus exporter (nginx-prometheus-exporter v1.5.3, goreleaser Go binary at /usr/local/bin/nginx-prometheus-exporter on vps1, unit `nginx_exporter`, user nginx_exporter, Restart=on-failure). Version 1.5.3 rev 9956da7073198 verified via `--version`; matches upstream tag exactly.

The entire effective config is the one ExecStart line in /etc/systemd/system/nginx_exporter.service (no drop-in dirs, no EnvironmentFile, no config file): `--nginx.scrape-uri=http://127.0.0.1:8080/nginx_status --web.listen-address=:9113`. Both were checked against the v1.5.3 source (exporter.go): listen address `:9113` is exactly the program default; the scrape URI is the only non-default value (default is `.../stub_status`, this deployment uses the loopback nginx location name `nginx_status` on 127.0.0.1:8080).

Flow: prometheus (mon) scrapes `:9113/metrics` (job `nginx`, target vps1:9113, health=up; `nginx_http_requests_total` and `nginx_connections_active` series confirmed). On each scrape the exporter fetches the nginx stub_status page on the loopback listener and publishes connection/request counters. Only other dependency is the exporter binary itself (self-contained Go).

Logs: journald stdout of the unit (`journalctl -u nginx_exporter`), at the exporter's built-in promslog defaults (no `--log.*` flags in the unit). It logs scrape errors when nginx stub_status is unreachable, silent on success. Nothing non-default, so no log change suggested.

Notes: exporter listens on 0.0.0.0:9113 (all interfaces) — acceptable on this network but worth knowing. Binary installed 2026-12-02 (mtime verified).

### node exporter

# node exporter

Third-party host metrics exporter (prometheus/node_exporter), one identical install on all 4 hosts (vps1, vps2, vps3, mon) — one service, four processes (`prometheus-node-exporter.service`, user `prometheus`, Restart=on-failure). Version 1.7.0, Ubuntu 24.04 package `1.7.0-1ubuntu0.3` (verified via `--version` on vps1; same stock package on every host).

**Effective config (complete, no includes/drop-ins):** stock unit `/usr/lib/systemd/system/prometheus-node-exporter.service` + `EnvironmentFile=/etc/default/prometheus-node-exporter` with `ARGS="--collector.systemd --collector.systemd.enable-restarts-metrics --collector.processes"` — identical on all 4 hosts. Verified against the binary's own `--help` (1.7.0):
- `--collector.systemd` = already enabled by default (explicit, redundant but harmless).
- `--collector.systemd.enable-restarts-metrics` = off by default → **non-default setting on**, adds unit restart-count metrics.
- `--collector.processes` = **disabled by default** → the only genuinely non-default collector; adds per-process counts/CPU.
- No `--web.*` flags: listens on stock default `*:9100` with `/metrics` (ss-verified on all 4 hosts), no auth, no web config file.

**Listeners / callers:** single HTTP listener `:9100 /metrics` per host. Scraped by Prometheus job `node` in `/etc/prometheus/prometheus.yml` on mon — targets `vps1:9100`, `vps2:9100`, `vps3:9100`, `localhost:9100` (mon itself), labelled with `host` + `role` (edge/services/data/control). No other caller; nothing else links to it.

**Logs:** stdout/stderr to journald at the exporter's built-in promslog defaults (level `info`, format `logfmt`) — no `--log.*` flags anywhere. Silent at steady state; only collector/scrape errors appear. Read with `journalctl -u prometheus-node-exporter`. This is the stock default, so there is **no non-default log to record and no log gap to suggest** — the only thing that would ever be logged is a collector failure, which the metrics themselves (collector up/down) would also surface.

**Metrics coverage:** fully covered by the `node` scrape job (all 4 hosts). Exposes stock node_* series plus the two additions above (processes, systemd restarts) — useful for per-host CPU/mem/disk/fs/network and for spotting unit restarts on any host.

**Weak spots:** `:9100` is unauthenticated and bound on all interfaces on every host (standard for node_exporter, but reachable from anywhere on the network); `--collector.processes` can be slow on hosts with many processes (none currently large). No data folder, no extensions/modules — pure binary + two small config files.

### prometheus

# prometheus

Central time-series DB and scrape orchestrator for the whole hotel system. Third-party (Prometheus 2.45.3+ds-2ubuntu0.3, Ubuntu 24.04 apt package), runs as a single systemd unit `prometheus.service` on `mon` (user `prometheus`, port 9090). Mapped from its on-server config — no repo code involved.

## How it runs (full effective config)
The effective config is exactly three inputs, verified against the live process cmdline (`/proc/21940/cmdline`):
- Stock unit `/usr/lib/systemd/system/prometheus.service` (no drop-ins) → `ExecStart=/usr/bin/prometheus $ARGS`, `User=prometheus`, `Restart=on-abnormal`, hardened sandbox.
- `EnvironmentFile=/etc/default/prometheus` → `ARGS="--storage.tsdb.retention.time=7d --web.enable-lifecycle"` (the only two non-default flags).
- `/etc/prometheus/prometheus.yml` → the scrape config (the Prometheus config format has no include mechanism, so this single file is the full effective config).

## What it scrapes (12 jobs, 5s interval)
Scrape and rule-evaluation intervals are both **5s** (default is 15s) — set at the top of `prometheus.yml`. Jobs: `node` (node-exporter on all 4 hosts :9100), `hotel` (all 10 hotel services :9080–:9089, labels service/host/role), `consul` (:8500), `nginx` (:9113), `memcached` (4 caches via the memcached exporter :9150, relabeled), `mongodb` (8 instances via exporter :9216, relabeled), `blackbox` (probe endpoints via file_sd `probes.yml`), `traffic` (hotel-traffic gen :9300), `jaeger` (:8888), `exporters` (self-metrics of the 3 exporters), `prometheus` (itself), `alertmanager` (:9093). The L1 `talks_to` edges to all of these were already created by the exporter/hotel stages.

## Alerts
`rule_files: /etc/prometheus/rules/*.yml` loads `alerts.yml`: 27 alert rules in 9 groups (hosts, units, app, users, web, datastores, monitoring). Firing alerts push to **alertmanager at `localhost:9093`** (the one true outbound dependency of this service; L2 `calls` edge to `alertmanager:listener:9093`).

## Settings worth noting
- **retention 7d** (default is effectively unbounded) — non-default, set in the env file.
- **`--web.enable-lifecycle`** on — exposes unauthenticated `POST /-/reload` and `POST /-/shutdown` on :9090.
- scrape/eval **5s** (default 15s).
- No auth on :9090 (no `--web.*.auth` / basic-auth flags present).

## Logs
Default only: journald stdout/stderr at built-in promslog defaults (level info, logfmt) — no `--log.*` flags, no log file, stock unit. No log gap, so no config suggestion. `journalctl -u prometheus`.

## Metrics
Self-monitored by its own `prometheus` job (localhost:9090) and node-exporter; covered by the `TargetDown` rule via `up`.

## Weak spots / notes
- **Unauthenticated lifecycle API** (`--web.enable-lifecycle`) on 0.0.0.0:9090 — anyone who can reach mon:9090 can reload or shut down Prometheus.
- The `blackbox` job's `partner-availability` probe (`http://vps1/partner/availability`) targets the **dead nginx `/partner/` upstream** (127.0.0.1:9300 on vps1, nothing listening) — expect `ProbeFailed`/`probe_success 0` noise.
- No remote_write / relay — mon is a single point of failure for the entire monitoring pipeline (scrapes, TSDB, alerting).
- Active TSDB lives in `/var/lib/prometheus/metrics2` (255M at 2026-12-03, WAL active); the same `/var/lib/prometheus` also holds alertmanager and node-exporter state. The exact subfolder origin is unverified (no `--storage.tsdb.path` flag in the effective cmdline).

### vpsmon

# vpsmon (VPS Monitor)

Third-party Python service (vpsmon 0.1.0, FastAPI/uvicorn venv at /opt/vpsmon) running as unit `vpsmon.service` on **mon** (user vpsmon, Restart=on-failure, hardened: ProtectSystem=strict, UMask=0077). It is the monitoring brain: a memory agent, a React dashboard, and an MCP server, all behind one ASGI app on **127.0.0.1:8080** (loopback-only, ss-verified). Path routing: `/` = React SPA, `/api/*` = dashboard/monitor API, `/mcp` = MCP tools for external agents.

## Full effective config
Single file, no include mechanism: `/etc/vpsmon/config.yaml` (the only other file in /etc/vpsmon is `master.key`, the encryption key for secrets — secrets are deliberately NOT in the yaml). Key settings: access_mode read_only; vps list (vps1/vps2/vps3/mon, user monitor, port 22); llm = openai/qwen/qwen3.8-27b via https://openrouter.ai, allow_fallbacks false (key in secrets.enc); jev = enabled, https://api.typesafe.ai model jev-latest, read-only thresholds (read_only_min 0.4, read_harmful_max 0.6...), max_attempts 3, check_all_reads false; repo.codebase_path /srv/hotel, max_file_size_kb 2048; ssh.command_timeout_s 30; agent (compaction 0.75, staged_builds, system_md_max_chars 6000); server.host 127.0.0.1 port 8080. Unit adds env VPSMON_ETC, VPSMON_DATA=/var/lib/vpsmon, LITELLM_LOCAL_MODEL_COST_MAP=True.

## Data (all under /var/lib/vpsmon, mode 700)
`vpsmon.db` (SQLite: knowledge graph, summaries, investigations, users/auth, log suggestions), `secrets.enc` (encrypted LLM/JEV keys, SSH keys, alertmanager token), `repo/` (git copy of the monitored codebase with per-snapshot commits — the copy the Memory Agent reads), `patches/` (unapplied suggestion patches), `memory/`, `known_hosts`.

## Flows in / out
- **In**: external agents (Memory/Monitoring) talk to it over `/mcp`. `POST /api/alertmanager` is the alert webhook intake (token-authorized) that would trigger investigations — **but it is currently untriggered in practice**: alertmanager on mon runs with ZERO flags and no config loaded, so its on-disk alertmanager.yml receiver (vpsmon -> this URL) is never active and no alert POSTs arrive (verified: alertmanager live cmdline is the bare binary, `ARGS=""`).
- **Out**: read-only SSH to all 4 hosts (each command gated by the Jev model + read-allowlist; refusals visible in agent transcripts), Prometheus queries to 10.97.0.215:9090, OpenRouter LLM calls, Jev API calls, Brave web search (key from secrets store).
- No Prometheus job scrapes vpsmon — it exposes no metrics; its own health is only via systemctl/journald.

## Logs
Default logging: `logging.basicConfig(INFO, ...)` + uvicorn log_level=info, all to stdout/stderr → **journald** (`journalctl -u vpsmon`). No log file, journald handles rotation, no non-default log settings — no config or code log suggestion.

## Surprises / weak spots
- **Alert intake is dead-on-arrival**: the alertmanager webhook endpoint exists but no alerts reach it (alertmanager unconfigured) — see alertmanager service.
- No self-metrics: a dead or wedged vpsmon is invisible to Prometheus (no target, no probe — blackbox probes cover the hotel edge, not :8080).
- Loopback-only dashboard: usable only from mon or via SSH tunnel.


## Level 1 system map

# System map (Level 1)

## Hosts
### mon `host:mon`
- ip: 10.97.0.215; os: Ubuntu 24.04.5 LTS; cpu: 4; ram_mb: 1901; disk: 11G (38% used); timezone: UTC; apps_run_as: systemd; no docker; role: control/monitoring: prometheus, alertmanager, blackbox, node exporter, jaeger, vpsmon, hotel-traffic load generator; ssh_user: monitor
- process **alertmanager** `proc:alertmanager` (process) → part of alertmanager: command: prometheus-alertmanager (unit prometheus-alertmanager.service); port: 9093
- process **blackbox exporter** `proc:blackbox` (process) → part of blackbox exporter: command: blackbox exporter (unit prometheus-blackbox-exporter.service); port: 9115
- process **hotel-traffic** `proc:hotel-traffic` (process) → part of hotel traffic generator: command: /usr/bin/python3 /opt/hotel-traffic/hotel-traffic.py (unit hotel-traffic.service, user traffic); port: 9300; env: HOTEL_URL=http://vps1 TRAFFIC_RPS=15
- process **jaeger** `proc:jaeger` (process) → part of jaeger: command: jaeger --config /etc/jaeger/config.yaml (unit jaeger.service, MemoryMax 400M); ports: 4317,4318,16686,8888,13133,6831/udp
- process **node exporter (mon)** `proc:node-exporter-mon` (process) → part of node exporter: command: node exporter on mon (9100); port: 9100
- process **prometheus** `proc:prometheus` (process) → part of prometheus: command: prometheus (unit prometheus.service); port: 9090
- process **vpsmon** `proc:vpsmon` (process) → part of vpsmon: command: vpsmon serve (unit vpsmon.service, /opt/vpsmon/venv); env: VPSMON_ETC=/etc/vpsmon VPSMON_DATA=/var/lib/vpsmon

### vps1 `host:vps1`
- ip: 10.97.0.126; os: Ubuntu 24.04.5 LTS; cpu: 2; ram_mb: 895; disk: 4.8G (51% used); timezone: UTC; apps_run_as: systemd (native binaries + consul + nginx); no docker; role: edge: nginx reverse proxy, consul, frontend, search; ssh_user: monitor; note: smallest RAM (895 MB); nginx log format 'hotel' …
- process **consul agent** `proc:consul` (process) → part of consul: binary: /usr/bin/consul agent -config-dir=/etc/consul.d/; ports: 8500,8300-8302,8600; unit: consul; version: 1.21.5
- process **frontend (hotel@frontend)** `proc:hotel-frontend` (process) → part of hotel frontend: binary: /opt/hotel/current/bin/frontend; http_port: 5000; metrics_port: 9080; unit: hotel@frontend
- process **search (hotel@search)** `proc:hotel-search` (process) → part of hotel search: binary: /opt/hotel/current/bin/search; grpc_port: 8082; metrics_port: 9082; unit: hotel@search
- process **nginx** `proc:nginx` (process) → part of nginx: binary: /usr/sbin/nginx; ports: 80, 127.0.0.1:8080; unit: nginx
- process **nginx exporter** `proc:nginx-exporter` (process) → part of nginx exporter: binary: /usr/local/bin/nginx-prometheus-exporter; metrics_port: 9113; unit: nginx_exporter
- process **node exporter (vps1)** `proc:node-exporter-vps1` (process) → part of node exporter: command: node exporter on vps1 (9100); port: 9100
- job **weblog-archive** `job:weblog-archive`: command: /usr/local/sbin/weblog-archive (systemd unit weblog-archive.service); note: xz-compresses /var/log/nginx/hotel_access.log into /var/backups/weblogs/hotel_access-<UTCstamp>.log.xz, keeps newest 24 (20-min window ~8h retention); does NOT truncate the live log; runs_on: vps1; schedule: every 2…

### vps2 `host:vps2`
- ip: 10.97.0.232; os: Ubuntu 24.04.5 LTS; cpu: 2; ram_mb: 1398; disk: 4.8G (51% used); timezone: UTC; apps_run_as: systemd templates hotel@.service + memcached@.service; no docker; role: services: 8 hotel Go services + 4 memcached caches; ssh_user: monitor
- process **attractions (hotel@attractions)** `proc:hotel-attractions` (process) → part of hotel attractions: binary: /opt/hotel/current/bin/attractions; grpc_port: 8089; metrics_port: 9089; unit: hotel@attractions
- process **geo (hotel@geo)** `proc:hotel-geo` (process) → part of hotel geo: binary: /opt/hotel/current/bin/geo; grpc_port: 8083; metrics_port: 9083; unit: hotel@geo
- process **profile (hotel@profile)** `proc:hotel-profile` (process) → part of hotel profile: binary: /opt/hotel/current/bin/profile; grpc_port: 8081; metrics_port: 9081; unit: hotel@profile
- process **rate (hotel@rate)** `proc:hotel-rate` (process) → part of hotel rate: binary: /opt/hotel/current/bin/rate; grpc_port: 8084; metrics_port: 9084; unit: hotel@rate
- process **recommendation (hotel@recommendation)** `proc:hotel-recommendation` (process) → part of hotel recommendation: binary: /opt/hotel/current/bin/recommendation; grpc_port: 8085; metrics_port: 9085; unit: hotel@recommendation
- process **reservation (hotel@reservation)** `proc:hotel-reservation` (process) → part of hotel reservation: binary: /opt/hotel/current/bin/reservation; grpc_port: 8087; metrics_port: 9087; unit: hotel@reservation
- process **review (hotel@review)** `proc:hotel-review` (process) → part of hotel review: binary: /opt/hotel/current/bin/review; grpc_port: 8088; metrics_port: 9088; unit: hotel@review
- process **user (hotel@user)** `proc:hotel-user` (process) → part of hotel user: binary: /opt/hotel/current/bin/user; grpc_port: 8086; metrics_port: 9086; unit: hotel@user
- process **memcached profile (:11212)** `proc:memcached-profile` (process) → part of memcached (x4): command: memcached from /etc/memcached-profile.conf (-p 11212, 128 MB); unit: memcached@profile
- process **memcached rate (:11211)** `proc:memcached-rate` (process) → part of memcached (x4): command: /usr/bin/memcached -p 11211 -l 0.0.0.0 -U 0 -m 128 -c 1024 -t 2 -u memcache (from /etc/memcached-rate.conf); unit: memcached@rate
- process **memcached reserve (:11213)** `proc:memcached-reserve` (process) → part of memcached (x4): command: memcached from /etc/memcached-reserve.conf (-p 11213, 128 MB); unit: memcached@reserve
- process **memcached review (:11214)** `proc:memcached-review` (process) → part of memcached (x4): command: memcached -p 11214 ... -m 64 (from /etc/memcached-review.conf, 64 MB); unit: memcached@review
- process **node exporter (vps2)** `proc:node-exporter-vps2` (process) → part of node exporter: command: node exporter on vps2 (9100); port: 9100
- job **hotel-report** `job:hotel-report` → part of hotel report: command: /opt/hotel/current/bin/report (systemd unit hotel-report.service, Type=oneshot, user hotel); env: HOTEL_CONFIG=/etc/hotel/report.json REPORT_DIR=/var/lib/hotel-report REPORT_BATCH_SIZE=10000; runs_on: vps2; schedule: every 30 min at :05,:35 (OnCalendar *:05,35, Persistent)

### vps3 `host:vps3`
- ip: 10.97.0.164; os: Ubuntu 24.04.5 LTS; cpu: 2; ram_mb: 1650; disk: 6.8G (70% used); timezone: UTC; apps_run_as: systemd template mongod@.service + timers; no docker; role: data: 8 mongod instances + backup/infra-sync/db-maintenance jobs; ssh_user: monitor; note: mongod bound 0.0.0.0 (verified in /…
- process **mongod attractions (:27024)** `proc:mongod-attractions` (process) → part of mongodb (x8): command: mongod --config /etc/mongod-attractions.conf (port 27024); unit: mongod@attractions
- process **mongod geo (:27017)** `proc:mongod-geo` (process) → part of mongodb (x8): command: mongod --config /etc/mongod-geo.conf (port 27017, dbPath /var/lib/mongodb-geo); unit: mongod@geo
- process **mongod profile (:27018)** `proc:mongod-profile` (process) → part of mongodb (x8): command: mongod --config /etc/mongod-profile.conf (port 27018); unit: mongod@profile
- process **mongod rate (:27019)** `proc:mongod-rate` (process) → part of mongodb (x8): command: mongod --config /etc/mongod-rate.conf (port 27019); unit: mongod@rate
- process **mongod recommendation (:27020)** `proc:mongod-recommendation` (process) → part of mongodb (x8): command: mongod --config /etc/mongod-recommendation.conf (port 27020); unit: mongod@recommendation
- process **mongod reservation (:27021)** `proc:mongod-reservation` (process) → part of mongodb (x8): command: mongod --config /etc/mongod-reservation.conf (port 27021, dbPath /var/lib/mongodb-reservation); unit: mongod@reservation
- process **mongod review (:27023)** `proc:mongod-review` (process) → part of mongodb (x8): command: mongod --config /etc/mongod-review.conf (port 27023); unit: mongod@review
- process **mongod user (:27022)** `proc:mongod-user` (process) → part of mongodb (x8): command: mongod --config /etc/mongod-user.conf (port 27022); unit: mongod@user
- process **node exporter (vps3)** `proc:node-exporter-vps3` (process) → part of node exporter: command: node exporter on vps3 (9100); port: 9100
- job **db-maintenance** `job:db-maintenance`: command: /bin/bash /etc/hotel-infra/db/db-maintenance.sh -> maintenance.js as user maint (creds /etc/hotel-infra/maint.env) (systemd unit db-maintenance.service); note: indexes the reservation collections + collection stats on mongod@reservation; logs to journal; runs_on: vps3; schedule: hourly at :…
- job **hotel-backup** `job:hotel-backup`: command: /usr/local/sbin/hotel-backup (systemd unit hotel-backup.service); note: mongodump of all 8 instances (ports 27017-27024, user backup, --authenticationDatabase from /etc/hotel-backup/pw) to /mnt/backup/mongo/<UTCstamp>/<port>.gz, 7-day retention; fails if /mnt/backup not a mountpoint; runs_o…
- job **infra-sync** `job:infra-sync`: command: /bin/bash /etc/hotel-infra/infra-sync.sh (systemd unit infra-sync.service); note: copies changed /etc/hotel-infra/mongod/*.conf to /etc/mongod-<name>.conf and restarts mongod@<name>; runs_on: vps3; schedule: every 10 min (OnCalendar *:0/10, Persistent)

## Services
### hotel attractions `svc:hotel-attractions` (backend) **[INCOMPLETE]**
Go gRPC service answering nearby restaurants/museums/cinemas for a hotel (in-memory geoindex, mongo source of truth). 3 RPCs called by hotel frontend.
- code_folder: cmd/attractions; config: /etc/hotel/config.json + /etc/hotel/attractions.env (values masked); deploy_path: /opt/hotel/current/bin/attractions (systemd unit hotel@attractions on vps2); entry_point: no (gRPC only); grpc_port: 8089; language: Go (gRPC); logs: ["journalctl -u hotel@attracti…
- runs as: attractions (hotel@attractions)
- talks to **consul** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/attractions/main.go)
- talks to **jaeger** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- talks to **mongodb (x8)** (how: database (mongo wire protocol); port: 27024; waits_for_answer: true; evidence: config key AttractionsMongoAddress; attractions-db)
- called by **hotel frontend** (how: grpc (consul://, name srv-attractions); port: 8089; waits_for_answer: true; evidence: frontend initAttractionsClient)
- called by **prometheus** (how: http scrape; port: 9089; waits_for_answer: true; evidence: prometheus.yml job hotel)

### hotel frontend `svc:hotel-frontend` (backend)
Edge HTTP gateway (vps1) behind nginx: 10 routes; stateless aggregator calling 7 hotel gRPC services via consul resolver; per-client rate limit; embedded static web UI; logs to journald (zerolog), metrics :9080.
- code_folder: cmd/frontend; deploy_path: /opt/hotel/current/bin/frontend (systemd unit hotel@frontend on vps1); language: Go (net/http + gRPC clients via grpc-consul-resolver); entry_point: yes; http_port: 5000; metrics_port: 9080; logs: ["journalctl -u hotel@frontend (zerolog JSON to stdout, LOG_LEV…
- runs as: frontend (hotel@frontend)
- talks to **consul**
- talks to **hotel attractions** (how: grpc (consul://, name srv-attractions); port: 8089; waits_for_answer: true; evidence: frontend initAttractionsClient)
- talks to **hotel profile** (how: grpc (consul://, name srv-profile); port: 8081; waits_for_answer: true; evidence: frontend initProfileClient)
- talks to **hotel recommendation** (how: grpc (consul://, name srv-recommendation); port: 8085; waits_for_answer: true; evidence: frontend initRecommendationClient)
- talks to **hotel reservation** (how: grpc (consul://, name srv-reservation); port: 8087; waits_for_answer: true; evidence: frontend initReservation)
- talks to **hotel review** (how: grpc (consul://, name srv-review); port: 8088; waits_for_answer: true; evidence: frontend initReviewClient)
- talks to **hotel search** (how: grpc (consul:// resolver, name srv-search); port: 8082; waits_for_answer: true; evidence: services/frontend/server.go initSearchClient + consul registration const name)
- talks to **hotel user** (how: grpc (consul://, name srv-user; dialed lazily on first use); port: 8086; waits_for_answer: true; evidence: frontend userCli())
- talks to **jaeger** (how: udp (jaeger-client-go reporter, LocalAgentHostPort); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go; config key jaegerAddress (repo: jaeger:6831))
- called by **hotel traffic generator** (how: http load-testing against http://vps1 (nginx:80) which forwards to frontend:5000; port: 80 -> 5000; waits_for_answer: true; evidence: HOTEL_URL=http://vps1 (no port) + TRAFFIC_RPS=15 in hotel-traffic.service; script lines 14,35-49; nginx vps1 proxies / to frontend)
- called by **nginx** (how: http; port: 5000; waits_for_answer: true; evidence: nginx sites-enabled/hotel: upstream hotel_frontend 127.0.0.1:5000)
- called by **prometheus** (how: http scrape; port: 9080; waits_for_answer: true; evidence: prometheus.yml job hotel)

### hotel geo `svc:hotel-geo` (backend)
- code_folder: cmd/geo; config: /etc/hotel/config.json (GeoPort=8083, GeoMongoAddress=vps3:27017 user geo authSource admin, consulAddress=vps1:8500, jaegerAddress=mon:6831, GeoIP unset), /etc/hotel/geo.env (LOG_LEVEL, METRICS_PORT, GC, JAEGER_SAMPLE_RATIO, TLS); deploy_path: /opt/hotel/current/bin/geo…
- runs as: geo (hotel@geo)
- talks to **consul** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/geo/main.go)
- talks to **jaeger** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- talks to **mongodb (x8)** (how: database (mongo wire protocol); port: 27017; waits_for_answer: true; evidence: config key GeoMongoAddress; geo-db collection geo)
- called by **hotel search** (how: grpc (consul://, name srv-geo); port: 8083; waits_for_answer: true; evidence: services/search/server.go initGeoClient)
- called by **prometheus** (how: http scrape; port: 9083; waits_for_answer: true; evidence: prometheus.yml job hotel)

### hotel profile `svc:hotel-profile` (backend)
Go gRPC service serving hotel profiles (GetProfiles), cache-first via profile memcached + profile-db.
- code_folder: cmd/profile; config: /etc/hotel/config.json, /etc/hotel/profile.env; deploy_path: /opt/hotel/current/bin/profile (systemd unit hotel@profile on vps2); entry_point: no (gRPC only); grpc_port: 8081; language: Go (gRPC); logs: ["journalctl -u hotel@profile (zerolog JSON to stdout->journald…
- runs as: profile (hotel@profile)
- talks to **consul** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/profile/main.go)
- talks to **jaeger** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- talks to **memcached (x4)** (how: memcached; port: 11212; waits_for_answer: true; evidence: config key ProfileMemcAddress)
- talks to **mongodb (x8)** (how: database (mongo wire protocol); port: 27018; waits_for_answer: true; evidence: config key ProfileMongoAddress; profile-db)
- called by **hotel frontend** (how: grpc (consul://, name srv-profile); port: 8081; waits_for_answer: true; evidence: frontend initProfileClient)
- called by **prometheus** (how: http scrape; port: 9081; waits_for_answer: true; evidence: prometheus.yml job hotel)

### hotel rate `svc:hotel-rate` (backend)
gRPC service returning hotel rate plans (Rate/GetRates); cache-aside via memcached, source of truth rate-db on vps3.
- code_folder: cmd/rate; config: /etc/hotel/config.json, /etc/hotel/rate.env; deploy_path: /opt/hotel/current/bin/rate (systemd unit hotel@rate on vps2); entry_point: no (gRPC only); grpc_port: 8084; language: Go (gRPC); logs: ["journalctl -u hotel@rate"]; metrics: prometheus job=hotel instance vps2:9…
- runs as: rate (hotel@rate)
- talks to **consul** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/rate/main.go)
- talks to **jaeger** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- talks to **memcached (x4)** (how: memcached (text protocol, cache of hotel rates); port: 11211; waits_for_answer: true; evidence: config key RateMemcAddress)
- talks to **mongodb (x8)** (how: database (mongo wire protocol); port: 27019; waits_for_answer: true; evidence: config key RateMongoAddress; rate-db)
- called by **hotel search** (how: grpc (consul://, name srv-rate); port: 8084; waits_for_answer: true; evidence: services/search/server.go initRateClient)
- called by **prometheus** (how: http scrape; port: 9084; waits_for_answer: true; evidence: prometheus.yml job hotel)

### hotel recommendation `svc:hotel-recommendation` (backend)
gRPC service returning hotel ids best by distance/rate/price from an in-memory snapshot of recommendation-db.
- code_folder: cmd/recommendation; config: /etc/hotel/config.json (RecommendPort=8085, RecommendMongoAddress -> vps3:27020), /etc/hotel/recommendation.env (HOTEL_CONFIG, LOG_LEVEL, GC, METRICS_PORT=9085, TLS?, JAEGER_SAMPLE_RATIO? — env file root-only, values unverified); deploy_path: /opt/hotel/curre…
- runs as: recommendation (hotel@recommendation)
- talks to **consul** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/recommendation/main.go)
- talks to **jaeger** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- talks to **mongodb (x8)** (how: database (mongo wire protocol); port: 27020; waits_for_answer: true; evidence: config key RecommendMongoAddress; recommendation-db collection recommendation)
- called by **hotel frontend** (how: grpc (consul://, name srv-recommendation); port: 8085; waits_for_answer: true; evidence: frontend initRecommendationClient)
- called by **prometheus** (how: http scrape; port: 9085; waits_for_answer: true; evidence: prometheus.yml job hotel)

### hotel reservation `svc:hotel-reservation` (backend)
gRPC booking/availability service (leaf: mongo + memcached + consul + jaeger only)
- code_folder: cmd/reservation; config: /etc/hotel/config.json (ReservePort, ReserveIP, ReserveMongoAddress, ReserveMemcAddress, consulAddress, jaegerAddress), /etc/hotel/reservation.env (LOG_LEVEL, GC, MEMC_TIMEOUT, METRICS_PORT, optional TLS/JAEGER_SAMPLE_RATIO — values unverified, root-only); deplo…
- runs as: reservation (hotel@reservation)
- talks to **consul** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/reservation/main.go)
- talks to **jaeger** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- talks to **memcached (x4)** (how: memcached; port: 11213; waits_for_answer: true; evidence: config key ReserveMemcAddress)
- talks to **mongodb (x8)** (how: database (mongo wire protocol); port: 27021; waits_for_answer: true; evidence: config key ReserveMongoAddress (repo config.json mongodb-reservation:27017 -> live 27021 on vps3); reservation-db collections reservation, number)
- called by **hotel frontend** (how: grpc (consul://, name srv-reservation); port: 8087; waits_for_answer: true; evidence: frontend initReservation)
- called by **prometheus** (how: http scrape; port: 9087; waits_for_answer: true; evidence: prometheus.yml job hotel)

### hotel review `svc:hotel-review` (backend)
gRPC service returning hotel reviews (Review/GetReviews); cache-aside via memcached vps2:11214, source of truth review-db.reviews on vps3:27023; seeded with 6 test reviews at startup; read-only at runtime.
- code_folder: cmd/review; config: /etc/hotel/config.json, /etc/hotel/review.env; deploy_path: /opt/hotel/current/bin/review (systemd unit hotel@review on vps2); entry_point: no (gRPC only); grpc_port: 8088; language: Go (gRPC); last_change: commit 4f6a50a (snapshot 2026-11-26); logs: ["journalctl -u …
- runs as: review (hotel@review)
- talks to **consul** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/review/main.go)
- talks to **jaeger** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- talks to **memcached (x4)** (how: memcached; port: 11214; waits_for_answer: true; evidence: config key ReviewMemcAddress)
- talks to **mongodb (x8)** (how: database (mongo wire protocol); port: 27023; waits_for_answer: true; evidence: config key ReviewMongoAddress; review-db)
- called by **hotel frontend** (how: grpc (consul://, name srv-review); port: 8088; waits_for_answer: true; evidence: frontend initReviewClient)
- called by **prometheus** (how: http scrape; port: 9088; waits_for_answer: true; evidence: prometheus.yml job hotel)

### hotel search `svc:hotel-search` (backend)
gRPC aggregator: Search/Nearby = geo.Nearby (hotel ids near lat/lon) then rate.GetRates for those ids; returns hotelIds. No storage of its own.
- code_folder: cmd/search, services/search; config: /etc/hotel/config.json (repo config.json is the docker default; live file root-only, keys SearchPort/SearchIP/KnativeDomainName/consulAddress/jaegerAddress verified in code cmd/search/main.go); entry_point: no (gRPC only); grpc_port: 8082; language: …
- runs as: search (hotel@search)
- talks to **consul** (how: http (agent register/deregister + lookup); port: 8500; waits_for_answer: true; evidence: registry/registry.go, cmd/search/main.go)
- talks to **hotel geo** (how: grpc (consul://, name srv-geo); port: 8083; waits_for_answer: true; evidence: services/search/server.go initGeoClient)
- talks to **hotel rate** (how: grpc (consul://, name srv-rate); port: 8084; waits_for_answer: true; evidence: services/search/server.go initRateClient)
- talks to **jaeger** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go via cmd/search/main.go)
- called by **hotel frontend** (how: grpc (consul:// resolver, name srv-search); port: 8082; waits_for_answer: true; evidence: services/frontend/server.go initSearchClient + consul registration const name)
- called by **prometheus** (how: http scrape; port: 9082; waits_for_answer: true; evidence: prometheus.yml job hotel)

### hotel user `svc:hotel-user` (backend)
gRPC login/credential check: frontend sends username+password, returns bool correct. Backed by user-db.user loaded into memory at startup.
- code_folder: cmd/user, services/user; deploy_path: /opt/hotel/current/bin/user (systemd unit hotel@user on vps2); entry_point: no (gRPC only); grpc_port: 8086; metrics_port: 9086; language: Go (gRPC); runs_on: vps2; config: /etc/hotel/config.json, /etc/hotel/user.env, /etc/systemd/system/hotel@.serv…
- runs as: user (hotel@user)
- talks to **consul** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/user/main.go)
- talks to **jaeger** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- talks to **mongodb (x8)** (how: database (mongo wire protocol); port: 27022; waits_for_answer: true; evidence: config key UserMongoAddress; user-db collection user)
- called by **hotel frontend** (how: grpc (consul://, name srv-user; dialed lazily on first use); port: 8086; waits_for_answer: true; evidence: frontend userCli())
- called by **prometheus** (how: http scrape; port: 9086; waits_for_answer: true; evidence: prometheus.yml job hotel)

### memcached (x4) `svc:memcached` (cache)
- code_folder: none (third-party); deploy_path: /usr/bin/memcached + /etc/memcached-<name>.conf + systemd template memcached@.service on vps2; entry_point: yes (4 TCP listeners 0.0.0.0:11211-11214); language: C (memcached); logs: ["journalctl -u memcached@rate (and profile/reserve/review)"]; note: 4 i…
- runs as: memcached profile (:11212), memcached rate (:11211), memcached reserve (:11213), memcached review (:11214)
- called by **hotel profile** (how: memcached; port: 11212; waits_for_answer: true; evidence: config key ProfileMemcAddress)
- called by **hotel rate** (how: memcached (text protocol, cache of hotel rates); port: 11211; waits_for_answer: true; evidence: config key RateMemcAddress)
- called by **hotel reservation** (how: memcached; port: 11213; waits_for_answer: true; evidence: config key ReserveMemcAddress)
- called by **hotel review** (how: memcached; port: 11214; waits_for_answer: true; evidence: config key ReviewMemcAddress)
- called by **prometheus** (how: http scrape; port: 9150; waits_for_answer: true; evidence: prometheus.yml job exporters)

### mongodb (x8) `svc:mongodb` (database)
- code_folder: none (third-party); deploy_path: /usr/bin/mongod + /etc/mongod-<name>.conf (managed copies from /etc/hotel-infra/mongod via infra-sync) + systemd template mongod@.service on vps3; entry_point: yes (8 TCP listeners 0.0.0.0:27017-27024); language: C++ (MongoDB); version: 8.0.38; logs: ["j…
- runs as: mongod attractions (:27024), mongod geo (:27017), mongod profile (:27018), mongod rate (:27019), mongod recommendation (:27020), mongod reservation (:27021), mongod review (:27023), mongod user (:27022)
- called by **hotel attractions** (how: database (mongo wire protocol); port: 27024; waits_for_answer: true; evidence: config key AttractionsMongoAddress; attractions-db)
- called by **hotel geo** (how: database (mongo wire protocol); port: 27017; waits_for_answer: true; evidence: config key GeoMongoAddress; geo-db collection geo)
- called by **hotel profile** (how: database (mongo wire protocol); port: 27018; waits_for_answer: true; evidence: config key ProfileMongoAddress; profile-db)
- called by **hotel rate** (how: database (mongo wire protocol); port: 27019; waits_for_answer: true; evidence: config key RateMongoAddress; rate-db)
- called by **hotel recommendation** (how: database (mongo wire protocol); port: 27020; waits_for_answer: true; evidence: config key RecommendMongoAddress; recommendation-db collection recommendation)
- called by **hotel report** (how: database (direct mongo, hotel profiles for join); port: 27018; waits_for_answer: true; evidence: cmd/report/main.go profile struct + profile collection)
- called by **hotel reservation** (how: database (mongo wire protocol); port: 27021; waits_for_answer: true; evidence: config key ReserveMongoAddress (repo config.json mongodb-reservation:27017 -> live 27021 on vps3); reservation-db collections reservation, number)
- called by **hotel review** (how: database (mongo wire protocol); port: 27023; waits_for_answer: true; evidence: config key ReviewMongoAddress; review-db)
- called by **hotel user** (how: database (mongo wire protocol); port: 27022; waits_for_answer: true; evidence: config key UserMongoAddress; user-db collection user)
- called by **prometheus** (how: http scrape (exporter :9216 for 8 instances); port: 9216; waits_for_answer: true; evidence: prometheus.yml job exporters + mongodb_exporter unit on vps3)

### nginx exporter `svc:nginx-exporter` (monitoring)
Prometheus exporter (v1.5.3) scraping nginx stub_status on vps1 loopback :8080; serves nginx_* metrics on :9113, scraped by prometheus job nginx.
- code_folder: none (third-party); config: /etc/systemd/system/nginx_exporter.service (all flags in one ExecStart line; no drop-in dirs, no separate config file); deploy_path: /usr/local/bin/nginx-prometheus-exporter (goreleaser build, installed 2026-12-02), systemd unit nginx_exporter on vps1; entry_…
- runs as: nginx exporter
- talks to **nginx** (how: http stub_status scrape; port: 8080; waits_for_answer: true; evidence: nginx_exporter.service args --nginx.scrape-uri=http://127.0.0.1:8080/nginx_status)
- called by **prometheus** (how: http scrape (exporter); port: 9113; waits_for_answer: true; evidence: prometheus.yml job nginx)

### node exporter `svc:node-exporter` (monitoring)
Third-party host metrics exporter (node_exporter 1.7.0) on all 4 hosts, :9100; scraped by prometheus job 'node'.
- code_folder: none (third-party); config: /etc/default/prometheus-node-exporter (ARGS: --collector.systemd --collector.systemd.enable-restarts-metrics --collector.processes); unit /usr/lib/systemd/system/prometheus-node-exporter.service (stock, no drop-ins); deploy_path: prometheus-node-exporter on a…
- runs as: node exporter (mon), node exporter (vps1), node exporter (vps2), node exporter (vps3)
- called by **prometheus** (how: http scrape (prometheus job 'node'); port: 9100; targets: vps1:9100, vps2:9100, vps3:9100, localhost:9100 (mon) in /etc/prometheus/prometheus.yml; waits_for_answer: true)

### vpsmon `svc:vpsmon` (monitoring)
VPS Monitor (v0.1.0): memory agent, React dashboard + MCP server on 127.0.0.1:8080; reads all 4 VPSes via read-only SSH (Jev-gated), queries prometheus, LLM=Qwen3.8-27B via OpenRouter; state in /var/lib/vpsmon (sqlite + git repo copy); alertmanager webhooks it at /api/alertmanager; no metrics of its own.
- access_mode: read_only; code_folder: none (third-party); config: /etc/vpsmon/config.yaml (single file, no includes; master.key = encryption key, not config); config_dir: /etc/vpsmon (config.yaml + master.key only); data_dir: /var/lib/vpsmon (vpsmon.db sqlite, repo/ git copy of /srv/hotel, secrets.en…
- runs as: vpsmon
- talks to **prometheus** (how: http (prometheus_url in config.yaml); port: 9090; waits_for_answer: true)

### nginx `svc:nginx` (proxy)
- code_folder: none (third-party); deploy_path: apt: /etc/nginx, unit nginx.service + nginx_exporter.service on vps1; entry_point: yes (public entry on 10.97.0.126:80); kind_note: reverse proxy + static status; language: nginx/1.24.0 (Ubuntu); logs: ["/var/log/nginx/hotel_access.log (custom format 'ho…
- runs as: nginx
- talks to **hotel frontend** (how: http; port: 5000; waits_for_answer: true; evidence: nginx sites-enabled/hotel: upstream hotel_frontend 127.0.0.1:5000)
- talks to **hotel traffic generator** (how: http; port: 9300; waits_for_answer: true; evidence: nginx sites-enabled/hotel: location /partner/ proxy_pass 127.0.0.1:9300; nothing listens on 9300 on vps1 (ss) -> likely 502 (unverified))
- called by **blackbox exporter** (how: http (blackbox probe of home page via nginx); port: 80; waits_for_answer: true; evidence: /etc/prometheus/file_sd/probes.yml)
- called by **hotel traffic generator** (how: http (load: mixed workload 15 RPS + web noise); port: 80; waits_for_answer: true; evidence: hotel-traffic.service env HOTEL_URL=http://vps1 on mon; L2 node hotel-traffic:api:frontend)
- called by **nginx exporter** (how: http stub_status scrape; port: 8080; waits_for_answer: true; evidence: nginx_exporter.service args --nginx.scrape-uri=http://127.0.0.1:8080/nginx_status)

### alertmanager `svc:alertmanager` (service)
Prometheus Alertmanager 0.26.0 on mon (port 9093). Runs with ZERO flags / NO config loaded (all defaults) -> Prometheus pushes alerts to it but NO notification routing/webhook occurs. The on-disk alertmanager.yml (vpsmon receiver) is not loaded, so the vpsmon alert intake is untriggered.
- code_folder: none (third-party); config_loaded: none - runs with ZERO flags (ARGS="" in /etc/default/prometheus-alertmanager, live cmdline = bare binary) -> full 0.26.0 defaults; config_not_loaded: /etc/prometheus/alertmanager.yml exists on disk (receiver vpsmon -> http://127.0.0.1:8080/api/alertman…
- runs as: alertmanager
- called by **prometheus** (how: http scrape; port: 9093; waits_for_answer: true; evidence: prometheus.yml job alertmanager)

### blackbox exporter `svc:blackbox` (service)
Synthetic probe exporter on mon; prometheus job 'blackbox' drives /probe against the vps1 edge (5 probes)
- code_folder: none (third-party); deploy_path: systemd unit prometheus-blackbox-exporter.service on mon (/usr/bin/prometheus-blackbox-exporter, user prometheus, EnvironmentFile /etc/default/prometheus-blackbox-exporter); entry_point: yes (metrics + /probe :9115); language: Go; version: 0.24.0-2ubuntu…
- runs as: blackbox exporter
- talks to **consul**
- talks to **nginx** (how: http (blackbox probe of home page via nginx); port: 80; waits_for_answer: true; evidence: /etc/prometheus/file_sd/probes.yml)
- called by **prometheus** (how: http scrape; port: 9115; waits_for_answer: true; evidence: prometheus.yml job exporters)

### consul `svc:consul` (service)
- code_folder: none (third-party); deploy_path: /etc/consul.d (consul.hcl, consul.env); data dir /opt/consul; unit consul.service on vps1; entry_point: yes (registration+discovery, HTTP :8500, serf 8300/8301/8302, DNS 8600); language: Go (HashiCorp Consul); logs: ["journalctl -u consul"]; note: datace…
- runs as: consul agent
- called by **blackbox exporter**
- called by **hotel attractions** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/attractions/main.go)
- called by **hotel frontend**
- called by **hotel geo** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/geo/main.go)
- called by **hotel profile** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/profile/main.go)
- called by **hotel rate** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/rate/main.go)
- called by **hotel recommendation** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/recommendation/main.go)
- called by **hotel reservation** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/reservation/main.go)
- called by **hotel review** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/review/main.go)
- called by **hotel search** (how: http (agent register/deregister + lookup); port: 8500; waits_for_answer: true; evidence: registry/registry.go, cmd/search/main.go)
- called by **hotel user** (how: http (agent register/lookup); port: 8500; waits_for_answer: true; evidence: cmd/user/main.go)
- called by **prometheus** (how: http scrape; port: 8500; waits_for_answer: true; evidence: prometheus.yml job consul)

### jaeger `svc:jaeger` (service)
- code_folder: none (third-party); deploy_path: /usr/local/bin/jaeger (OTel-collector-based binary) + /etc/jaeger/config.yaml, unit jaeger.service on mon, MemoryMax=400M; entry_point: yes (OTLP gRPC :4317, OTLP http :4318, query UI :16686, health :13133, prometheus metrics :8888); language: Go; versio…
- runs as: jaeger
- called by **hotel attractions** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- called by **hotel frontend** (how: udp (jaeger-client-go reporter, LocalAgentHostPort); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go; config key jaegerAddress (repo: jaeger:6831))
- called by **hotel geo** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- called by **hotel profile** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- called by **hotel rate** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- called by **hotel recommendation** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- called by **hotel reservation** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- called by **hotel review** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- called by **hotel search** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go via cmd/search/main.go)
- called by **hotel user** (how: udp (jaeger reporter); port: 6831/udp; waits_for_answer: false; evidence: tracing/tracer.go)
- called by **prometheus** (how: http scrape; port: 8888; waits_for_answer: true; evidence: prometheus.yml job jaeger)

### prometheus `svc:prometheus` (service)
Central TSDB + scrape orchestrator (v2.45.3, mon, :9090): 12 jobs at 5s, 27 alert rules, pushes alerts to alertmanager :9093; retention 7d, lifecycle API on.
- code_folder: none (third-party); config_files: ["unit /usr/lib/systemd/system/prometheus.service (no drop-ins)", "EnvironmentFile /etc/default/prometheus: ARGS=--storage.tsdb.retention.time=7d --web.enable-lifecycle", "main config /etc/prometheus/prometheus.yml (12 scrape jobs, no include mechanism;…
- runs as: prometheus
- talks to **alertmanager** (how: http scrape; port: 9093; waits_for_answer: true; evidence: prometheus.yml job alertmanager)
- talks to **blackbox exporter** (how: http scrape; port: 9115; waits_for_answer: true; evidence: prometheus.yml job exporters)
- talks to **consul** (how: http scrape; port: 8500; waits_for_answer: true; evidence: prometheus.yml job consul)
- talks to **hotel attractions** (how: http scrape; port: 9089; waits_for_answer: true; evidence: prometheus.yml job hotel)
- talks to **hotel frontend** (how: http scrape; port: 9080; waits_for_answer: true; evidence: prometheus.yml job hotel)
- talks to **hotel geo** (how: http scrape; port: 9083; waits_for_answer: true; evidence: prometheus.yml job hotel)
- talks to **hotel profile** (how: http scrape; port: 9081; waits_for_answer: true; evidence: prometheus.yml job hotel)
- talks to **hotel rate** (how: http scrape; port: 9084; waits_for_answer: true; evidence: prometheus.yml job hotel)
- talks to **hotel recommendation** (how: http scrape; port: 9085; waits_for_answer: true; evidence: prometheus.yml job hotel)
- talks to **hotel reservation** (how: http scrape; port: 9087; waits_for_answer: true; evidence: prometheus.yml job hotel)
- talks to **hotel review** (how: http scrape; port: 9088; waits_for_answer: true; evidence: prometheus.yml job hotel)
- talks to **hotel search** (how: http scrape; port: 9082; waits_for_answer: true; evidence: prometheus.yml job hotel)
- talks to **hotel traffic generator** (how: http scrape of /metrics; job: traffic; port: 9300; target: localhost:9300 (health=up, verified via prometheus targets); waits_for_answer: true)
- talks to **hotel user** (how: http scrape; port: 9086; waits_for_answer: true; evidence: prometheus.yml job hotel)
- talks to **jaeger** (how: http scrape; port: 8888; waits_for_answer: true; evidence: prometheus.yml job jaeger)
- talks to **memcached (x4)** (how: http scrape; port: 9150; waits_for_answer: true; evidence: prometheus.yml job exporters)
- talks to **mongodb (x8)** (how: http scrape (exporter :9216 for 8 instances); port: 9216; waits_for_answer: true; evidence: prometheus.yml job exporters + mongodb_exporter unit on vps3)
- talks to **nginx exporter** (how: http scrape (exporter); port: 9113; waits_for_answer: true; evidence: prometheus.yml job nginx)
- talks to **node exporter** (how: http scrape (prometheus job 'node'); port: 9100; targets: vps1:9100, vps2:9100, vps3:9100, localhost:9100 (mon) in /etc/prometheus/prometheus.yml; waits_for_answer: true)
- called by **vpsmon** (how: http (prometheus_url in config.yaml); port: 9090; waits_for_answer: true)

### hotel report `svc:hotel-report` (worker)
oneshot report job (every 30 min) joining reservations with hotel profiles into a daily gzip CSV
- code_folder: cmd/report; deploy_path: /opt/hotel/current/bin/report (systemd unit hotel-report.service, Type=oneshot, User=hotel, OOMScoreAdjust=-500, drop-in batch.conf on vps2); entry_point: no (no listener; oneshot timer job); language: Go; trigger: hotel-report.timer OnCalendar=*:05,35 Persisten…
- runs as: hotel-report
- talks to **mongodb (x8)** (how: database (direct mongo, hotel profiles for join); port: 27018; waits_for_answer: true; evidence: cmd/report/main.go profile struct + profile collection)

### hotel traffic generator `svc:hotel-traffic` (worker)
Background load generator on mon: 8 threads drive a DeathStarBench mixed workload (search/recommend/login/reserve + web noise) at 15 RPS against http://vps1, plus login->search->reserve journeys every 10 s; counts every action, failure and latency in memory and serves it at :9300/metrics for Prometheus job 'traffic'.
- code_folder: none (third-party); deploy_path: /opt/hotel-traffic/hotel-traffic.py (python3, standalone file on mon, not in repo), unit hotel-traffic.service, user traffic, Restart=on-failure; language: Python 3 (stdlib only); runs_on: mon; entry_point: yes (metrics listener :9300; generates load, no…
- runs as: hotel-traffic
- talks to **hotel frontend** (how: http load-testing against http://vps1 (nginx:80) which forwards to frontend:5000; port: 80 -> 5000; waits_for_answer: true; evidence: HOTEL_URL=http://vps1 (no port) + TRAFFIC_RPS=15 in hotel-traffic.service; script lines 14,35-49; nginx vps1 proxies / to frontend)
- talks to **nginx** (how: http (load: mixed workload 15 RPS + web noise); port: 80; waits_for_answer: true; evidence: hotel-traffic.service env HOTEL_URL=http://vps1 on mon; L2 node hotel-traffic:api:frontend)
- called by **nginx** (how: http; port: 9300; waits_for_answer: true; evidence: nginx sites-enabled/hotel: location /partner/ proxy_pass 127.0.0.1:9300; nothing listens on 9300 on vps1 (ss) -> likely 502 (unverified))
- called by **prometheus** (how: http scrape of /metrics; job: traffic; port: 9300; target: localhost:9300 (health=up, verified via prometheus targets); waits_for_answer: true)

## Level 2 service maps available
- hotel attractions: 25 nodes (incomplete)
- hotel frontend: 30 nodes
- hotel geo: 19 nodes
- hotel profile: 22 nodes
- hotel rate: 22 nodes
- hotel recommendation: 24 nodes
- hotel reservation: 27 nodes
- hotel review: 21 nodes
- hotel search: 20 nodes
- hotel user: 25 nodes
- memcached (x4): 10 nodes
- mongodb (x8): 10 nodes
- nginx exporter: 7 nodes
- node exporter: 7 nodes
- vpsmon: 11 nodes
- nginx: 11 nodes
- alertmanager: 7 nodes
- blackbox exporter: 7 nodes
- consul: 8 nodes
- jaeger: 7 nodes
- prometheus: 11 nodes
- hotel report: 18 nodes
- hotel traffic generator: 10 nodes


## Level 2 service maps

# Service hotel attractions (Level 2) **[INCOMPLETE]**

Go gRPC service answering nearby restaurants/museums/cinemas for a hotel (in-memory geoindex, mongo source of truth). 3 RPCs called by hotel frontend.

- code_folder: cmd/attractions; config: /etc/hotel/config.json + /etc/hotel/attractions.env (values masked); deploy_path: /opt/hotel/current/bin/attractions (systemd unit hotel@attractions on vps2); entry_point: no (gRPC only); grpc_port: 8089; language: Go (gRPC); logs: ["journalctl -u hotel@attracti…

## Entry points
### backend_route
- **Attractions/NearbyCinema (gRPC)** `hotel-attractions:route:Attractions/NearbyCinema` [services/attractions/server.go:184]: Returns cinema ids within 10 km of the hotel (max 5); called by frontend hotel-detail flow
  - caller: hotel frontend (services/frontend/server.go:572); handler: (*Server).NearbyCinema; limits: maxSearchRadius=10 km, maxSearchResults=5; method: gRPC unary; path: /attractions.Attractions/NearbyCinema; request: Request{hotelId}; response: Result{attractionIds[]}
  - passes through: obs gRPC interceptor chain
  - uses: attractions-db.hotels (read)
- **Attractions/NearbyMus (gRPC)** `hotel-attractions:route:Attractions/NearbyMus` [services/attractions/server.go:147]: Returns museum ids within 10 km of the hotel (max 5); called by frontend hotel-detail flow
  - method: gRPC unary; path: /attractions.Attractions/NearbyMus; handler: (*Server).NearbyMus; request: Request{hotelId}; response: Result{attractionIds[]}; caller: hotel frontend (services/frontend/server.go:515); limits: maxSearchRadius=10 km, maxSearchResults=5
  - passes through: obs gRPC interceptor chain
  - uses: attractions-db.hotels (read)
- **Attractions/NearbyRest (gRPC)** `hotel-attractions:route:Attractions/NearbyRest` [services/attractions/server.go:110]: Returns restaurant ids within 10 km of the hotel (max 5 results); called by frontend hotel-detail flow
  - method: gRPC unary; path: /attractions.Attractions/NearbyRest; handler: (*Server).NearbyRest; request: Request{hotelId}; response: Result{attractionIds[]}; caller: hotel frontend (initAttractionsClient, services/frontend/server.go:458); limits: maxSearchRadius=10 km, maxSearchResults=5 (consts in se…
  - passes through: obs gRPC interceptor chain
  - uses: attractions-db.hotels (read)
- **grpc.health.v1 Health (liveness)** `hotel-attractions:route:health` [obs/lifecycle.go:20]: gRPC health check service (Serving status), used by consul check and probes
  - code: obs.ServeGRPC registers healthpb with status SERVING for ""; consul registration carries a gRPC check (5s interval, 2s timeout, deregister after 30m critical) in registry.Client.Register; used_by: ["consul health check", "grpc health probe"]; what: standard grpc.health.v1 Health service, regis…

## Components
### client
- **jaeger tracer (opentracing)** `hotel-attractions:comp:Tracer` [tracing/tracer.go:18]: Jaeger client tracer; 1% sampling default; wraps RPCs and mongo calls in spans, reports to agent
  - class: jaeger tracer via tracing.Init + otgrpc; note: probabilistic sampler, default ratio 0.01 (overridable by JAEGER_SAMPLE_RATIO env); reporter to jaeger agent at <jaegerAddress> (6831/udp); LogSpans=false; handlers open client spans named mongo_restaurant/mongo_museum/mongo_cinema around the hot…
- **mongo.Client (attractions-db)** `hotel-attractions:comp:MongoClient` [cmd/attractions/db.go:34]: MongoDB client to attractions-db; all reads go through it, command monitor emits latency metrics
  - class: mongo.Client (go.mongodb.org/mongo-driver v1.12.2); db: attractions-db; note: created in cmd/attractions/db.go initializeDatabase via obs.ClientOptions(uri) which attaches a command monitor (obs.MongoMonitor) that records every command's latency into mongo_op_duration_seconds; uri = mongodb:/…
- **registry.Client (consul)** `hotel-attractions:comp:RegistryClient` [registry/registry.go:26]: Consul registration/deregistration client (register at startup, deregister on SIGTERM)
  - class: registry.Client (registry.Client); what: wraps consul api.Client; Register(name srv-attractions, uuid, ip, port) at startup with gRPC health check (5s/2s, deregister 30m), Deregister on shutdown; address from config key consulAddress

### middleware
- **obs gRPC interceptor chain** `hotel-attractions:comp:interceptors` [obs/interceptors.go:40]: Shared interceptor chain: panic recovery, per-method metrics, error logging, opentracing span
  - class: obs.ServerInterceptor + otgrpc.OpenTracingServerInterceptor; covers: all 3 business RPCs and the health service (every unary handler); what: recovery from panics (counts app_panics_total, returns Internal), counts/times each request (grpc_server_requests_total, grpc_server_request_duration_se…

### repository
- **in-memory geo indexes (x4)** `hotel-attractions:comp:GeoIndex` [services/attractions/server.go:293]: 4 in-memory clustering geo indexes (hotels/restaurants/museums/cinemas) loaded from mongo at startup, serve KNearest queries
  - class: geoindex.ClusteringIndex (github.com/hailocab/go-geoindex); instances: indexH (hotels), indexR (restaurants), indexM (museums), indexC (cinemas); note: full collection is loaded into memory at startup via newGeoIndex* (Find with empty filter, curr.All); KNearest used with K=maxSearchResults=5…

### service_class
- **attractions.Server** `hotel-attractions:comp:Server` [services/attractions/server.go:31]: gRPC server: holds 4 in-memory geo indexes and all handlers (NearbyRest/NearbyMus/NearbyCinema)
  - class: attractions.Server; fields: ["indexH/indexR/indexM/indexC *geoindex.ClusteringIndex", "Registry *registry.Client", "Tracer opentracing.Tracer", "Port/IpAddr", "MongoClient *mongo.Client"]; role: builds 4 in-memory geo indexes at startup (Run -> newGeoIndex*), registers srv-attractions in cons…

## Resources
### config_file
- **/etc/hotel/config.json** `hotel-attractions:setting:config-file` [obs/lifecycle.go:64]: shared hotel config JSON: port, mongo URI, consul and jaeger addresses
  - keys_used: ["AttractionsPort=8089", "AttractionsMongoAddress (user/password masked; host vps3:27024, authSource=admin)", "consulAddress", "jaegerAddress"]; note: live values verified on vps2 (sudo grep); repo config.json is the docker-compose variant (mongodb-attractions:27017 etc.). AttractionsIP i…

### log_source
- **journalctl -u hotel@attractions** `hotel-attractions:log:journal` [obs/metrics.go:88]: stderr/stdout via systemd journal; zerolog structured-ish console output
  - format: zerolog ConsoleWriter to stdout (RFC3339 timestamps, NoColor, Caller, svc=attractions), journald captures it; level from LOG_LEVEL env (default info); note: logMessages metric counts lines by level; LogSpans=false so jaeger spans do NOT appear in logs; path: journalctl -u hotel@attractions; …

### setting
- **attractions.env (per-service env)** `hotel-attractions:setting:env-file` [tune/setting.go:32]: per-service environment file: metrics port, log level, GC, TLS, sample ratio (values unverified)
  - note: values not readable (env access blocked as potential secrets); names inferred from the code: METRICS_PORT (9089 per L1), LOG_LEVEL (tune default info), GC (default 100), TLS (off by default), MEMC_TIMEOUT (unused here), JAEGER_SAMPLE_RATIO (default 0.01); where: /etc/hotel/attractions.env (Env…

### table
- **attractions-db.cinemas** `hotel-attractions:table:cinemas` [services/attractions/server.go:371]: cinemas collection: fed to the cinemas geo index (NearbyCinema results); not seeded by the service
  - columns: ["cinemaId", "lat", "lon", "cinemaName", "type"]; db: attractions-db; functions: ["newGeoIndexCinema Find all in services/attractions/server.go:371"]; indexes: ["_id only (NOT seeded at startup, no SeedOnce call for cinemas)"]; note: loaded fully into the cinemas geo index at startup but ne…
- **attractions-db.hotels** `hotel-attractions:table:hotels` [services/attractions/server.go:116]: hotels collection: source of the hotel's coordinates; read on every RPC and at startup
  - db: attractions-db; columns: ["hotelId", "lat", "lon"]; indexes: ["hotelId asc (created by SeedOnce)"]; functions: ["NearbyRest/NearbyMus/NearbyCinema Find by hotelId in services/attractions/server.go:116/153/190", "newGeoIndex Find all in services/attractions/server.go:297", "SeedOnce InsertMany in…
- **attractions-db.museums** `hotel-attractions:table:museums` [services/attractions/server.go:346]: museums collection: fed to the museums geo index (NearbyMus results)
  - columns: ["museumId", "lat", "lon", "museumName", "type"]; db: attractions-db; functions: ["newGeoIndexMus Find all in services/attractions/server.go:346", "SeedOnce InsertMany in cmd/attractions/db.go:87"]; indexes: ["museumId asc (SeedOnce)", "_id"]; note: loaded fully into the museums geo index a…
- **attractions-db.restaurants** `hotel-attractions:table:restaurants` [services/attractions/server.go:321]: restaurants collection: fed to the restaurants geo index (NearbyRest results)
  - columns: ["restaurantId", "lat", "lon", "restaurantName", "rating", "type"]; db: attractions-db; functions: ["newGeoIndexRest Find all in services/attractions/server.go:321", "SeedOnce InsertMany in cmd/attractions/db.go:80"]; indexes: ["restaurantId asc (SeedOnce)", "_id"]; note: loaded fully into …

## Dependencies
### library
- **go.mongodb.org/mongo-driver** `hotel-attractions:dep:mongo-driver` [go.mod:17]: MongoDB driver
  - declared: v1.12.2; role: MongoDB driver (attractions-db client)
- **google.golang.org/grpc** `hotel-attractions:dep:grpc` [go.mod:19]: gRPC
  - declared: v1.56.3; role: gRPC server for the Attractions service
- **google/uuid** `hotel-attractions:dep:uuid` [go.mod:7]: uuid (consul instance id)
  - declared: v1.4.0; role: consul service instance id
- **hailocab/go-geoindex** `hotel-attractions:dep:go-geoindex` [go.mod:9]: go-geoindex (KNearest)
  - declared: v0.0.0-20160127134810-64631bfe9711; role: in-memory clustering geo index for KNearest
- **hashicorp/consul/api** `hotel-attractions:dep:consul-api` [go.mod:10]: Consul API client
  - declared: v1.26.1 (replace consul => v1.15.7); role: service registration/lookup
- **prometheus/client_golang** `hotel-attractions:dep:prometheus-client` [go.mod:14]: prometheus client_golang
  - declared: v1.17.0; role: Prometheus /metrics on :9089
- **rs/zerolog** `hotel-attractions:dep:zerolog` [go.mod:15]: zerolog
  - declared: v1.31.0; role: structured logging to stdout (journal); level from LOG_LEVEL
- **uber/jaeger-client-go** `hotel-attractions:dep:jaeger-client` [go.mod:16]: jaeger-client-go
  - declared: v2.30.0+incompatible; role: jaeger reporter to agent UDP 6831

# Service hotel frontend (Level 2)

Edge HTTP gateway (vps1) behind nginx: 10 routes; stateless aggregator calling 7 hotel gRPC services via consul resolver; per-client rate limit; embedded static web UI; logs to journald (zerolog), metrics :9080.

- code_folder: cmd/frontend; deploy_path: /opt/hotel/current/bin/frontend (systemd unit hotel@frontend on vps1); language: Go (net/http + gRPC clients via grpc-consul-resolver); entry_point: yes; http_port: 5000; metrics_port: 9080; logs: ["journalctl -u hotel@frontend (zerolog JSON to stdout, LOG_LEV…

## Entry points
### backend_route
- **GET / (static web UI)** `hotel-frontend:route:/` [services/frontend/server.go:97]: Serves embedded static frontend (index.html Google-Maps UI + stylesheets); browser then calls /hotels
  - method: GET (any); path: /; handler: http.FileServer(http.FS(staticContent)) wrapped by cacheStatic (Cache-Control: public, max-age=3600); serves: go:embed static/* = static/index.html (Google Maps, loads Google Maps JS from maps.google.com browser-side, hardcodes /hotels?inDate=...&outDate=...&lat=…
  - passes through: frontend.Server, per-client rate limiter, tracing.TracedServeMux
  - uses: embedded static content (read)
- **GET /cinema** `hotel-frontend:route:/cinema` [services/frontend/server.go:534]: Auth-gated nearby cinemas; calls user.CheckUser then attractions.NearbyCinema
  - method: GET; path: /cinema; handler: s.cinemaHandler; params: username, password, hotelId (required); flow: userCli().CheckUser -> attractions.NearbyCinema -> message {"message": "Have cinemas = N"}; note: Uses response before checking err (revResp nil on error -> panic, recovered to 500)
  - passes through: frontend.Server, per-client rate limiter, obs.HTTP (metrics + panic recovery), tracing.TracedServeMux
- **GET /healthz** `hotel-frontend:route:/healthz` [services/frontend/server.go:106]: HTTP health check; returns "ok"
  - method: GET; path: /healthz; handler: inline (w.Write([]byte("ok"))); note: Not wrapped by obs.HTTP (no metrics); returns 200 always
  - passes through: frontend.Server
- **GET /hotels** `hotel-frontend:route:/hotels` [services/frontend/server.go:209]: Search hotels by lat/lon+dates; calls search, then availability + profiles in parallel
  - method: GET; path: /hotels; handler: s.searchHandler; params: inDate, outDate, lat, lon (required), locale (default en); flow: search.Nearby -> then reservation.CheckAvailability AND profile.GetProfiles in parallel (sync.WaitGroup) -> filter hotels to available -> geoJSON response; note: If CheckAva…
  - passes through: frontend.Server, per-client rate limiter, obs.HTTP (metrics + panic recovery), tracing.TracedServeMux
- **GET /museums** `hotel-frontend:route:/museums` [services/frontend/server.go:477]: Auth-gated nearby museums; calls user.CheckUser then attractions.NearbyMus
  - method: GET; path: /museums; handler: s.museumHandler; params: username, password, hotelId (required); flow: userCli().CheckUser -> attractions.NearbyMus -> message {"message": "Have museums = N"}; note: Uses response before checking err (revResp nil on error -> panic, recovered to 500)
  - passes through: frontend.Server, per-client rate limiter, obs.HTTP (metrics + panic recovery), tracing.TracedServeMux
- **GET /recommendations** `hotel-frontend:route:/recommendations` [services/frontend/server.go:313]: Recommend hotels by lat/lon + criterion (dis/rate/price); calls recommendation then profiles
  - method: GET; path: /recommendations; handler: s.recommendHandler; params: lat, lon (required), require in {dis,rate,price} (required), locale (default en); flow: recommendation.GetRecommendations -> profile.GetProfiles -> geoJSON response
  - passes through: frontend.Server, per-client rate limiter, obs.HTTP (metrics + panic recovery), tracing.TracedServeMux
- **GET /reservation** `hotel-frontend:route:/reservation` [services/frontend/server.go:628]: Make a booking; auth gate then reservation.MakeReservation
  - method: GET; path: /reservation; handler: s.reservationHandler; params: inDate, outDate (YYYY-MM-DD), hotelId, customerName, username, password (required), number (optional rooms); flow: userCli().CheckUser -> reservation.MakeReservation -> message {"message": "Reserve successfully!" | "Failed. Alre…
  - passes through: frontend.Server, per-client rate limiter, obs.HTTP (metrics + panic recovery), tracing.TracedServeMux
- **GET /restaurants** `hotel-frontend:route:/restaurants` [services/frontend/server.go:420]: Auth-gated nearby restaurants; calls user.CheckUser then attractions.NearbyRest
  - method: GET; path: /restaurants; handler: s.restaurantHandler; params: username, password, hotelId (required); flow: userCli().CheckUser -> attractions.NearbyRest -> message {"message": "Have restaurants = N"}; note: Uses response before checking err (revResp nil on error -> panic, recovered to 500)
  - passes through: frontend.Server, per-client rate limiter, obs.HTTP (metrics + panic recovery), tracing.TracedServeMux
- **GET /review** `hotel-frontend:route:/review` [services/frontend/server.go:363]: Auth-gated hotel reviews; calls user.CheckUser then review.GetReviews
  - method: GET; path: /review; handler: s.reviewHandler; params: username, password, hotelId (required); flow: userCli().CheckUser -> review.GetReviews -> message {"message": "Have reviews = N"}
  - passes through: frontend.Server, per-client rate limiter, obs.HTTP (metrics + panic recovery), tracing.TracedServeMux
- **GET /user (login check)** `hotel-frontend:route:/user` [services/frontend/server.go:591]: Username/password login gate; calls user.CheckUser
  - method: GET; path: /user; handler: s.userHandler; params: username, password (required); flow: userCli().CheckUser -> message {"message": "Login successfully!" | "Failed..."}; note: Login path; password in query string
  - passes through: frontend.Server, per-client rate limiter, obs.HTTP (metrics + panic recovery), tracing.TracedServeMux

## Components
### client
- **dialer (gRPC via consul resolver)** `hotel-frontend:comp:dialer` [dialer/dialer.go:34]: gRPC client factory: consul:// resolver, tracing interceptor, keepalive, optional LB/TLS
  - how: dialer.Dial("consul://<consulAddr>/<name>...", WithTracer); keepalive: client keepalive 120s; load_balancing: round_robin via WithBalancer (only when KnativeDns empty); note: two modes: if KnativeDns set -> consul://consulAddr/name.domain; else consul://consulAddr/name?healthy=true with round_r…
  - uses: Consul (service discovery + LB) (call)
- **registry.Client (consul)** `hotel-frontend:comp:registry` [registry/registry.go:26]: Consul API client handle used for client-side round-robin load balancing
  - how: registry.NewClient(consulAddr) -> consul.API client; role: used as load balancer source (Dial WithBalancer) for consul:// resolver; frontend does NOT register itself (no Register call in frontend code); note: registry.Client only provides the consul API handle for client-side LB

### middleware
- **obs.HTTP (metrics + panic recovery)** `hotel-frontend:comp:obsHTTP` [obs/interceptors.go:86]: Shared obs.HTTP wrapper: per-route metrics, panic recovery, failure logging (service=frontend)
  - covers: every business route (each wrapped individually in Run); logs: logs route+status on >=500; recovers panics -> 500; metrics: http_requests_total{service,route,code}, http_request_duration_seconds, http_response_size_bytes, requests_in_flight{kind=http}, app_panics_total; note: /healthz and st…
- **per-client rate limiter** `hotel-frontend:comp:limiter` [services/frontend/limit.go:22]: Per-client token-bucket rate limiter (20 rps avg / 40 burst) in front of the whole mux
  - covers: all HTTP routes (outermost handler); how: newLimiter().limit(mux) wraps the whole mux; purpose: anti-bot: 429 with Retry-After:1 when exceeded; rate: per-client (by RemoteAddr IP) token bucket, 20 req/s avg, burst 40 (constants in limit.go); sweep: forgets clients idle 10 min, runs every min…
- **tracing.TracedServeMux** `hotel-frontend:comp:tracingMux` [tracing/mux.go:24]: ServeMux that starts an HTTP server span per route (opentracing/jaeger)
  - covers: all routes via TracedServeMux (wraps each Handle); how: nethttp.Middleware with operation name "HTTP <method> <pattern>"; library: opentracing-contrib/go-stdlib nethttp
  - uses: Jaeger (tracing spans) (publish)

### service_class
- **frontend.Server** `hotel-frontend:comp:Server` [services/frontend/server.go:36]: Main HTTP server: owns all 7 gRPC clients, builds mux + middleware, serves HTTP (optionally TLS)
  - fields: searchClient, profileClient, recommendationClient, userClient, reviewClient, attractionsClient, reservationClient, KnativeDns, IpAddr, ConsulAddr, Port, Tracer, Registry; init: Run() inits 6 gRPC clients eagerly (search, profile, recommendation, reservation, review, attractions); user client…

## Resources
### config_file
- **config.json (main config)** `hotel-frontend:cfg:config.json` [cmd/frontend/main.go:23]: Main service config (JSON map) read at startup
  - keys: FrontendPort, FrontendIP, KnativeDomainName, jaegerAddress, consulAddress; note: value unreadable (root:hotel 0640, monitor user denied); keys verified from cmd/frontend/main.go; path: /etc/hotel/config.json; read_by: main.go via obs.ConfigPath() ($HOTEL_CONFIG); parsed as map[string]string
- **frontend.env (env file)** `hotel-frontend:cfg:frontend.env` [/etc/systemd/system/hotel@.service:9]: Environment file: log level, GC, metrics port, TLS, jaeger sample ratio
  - env_vars: LOG_LEVEL (default info), GC (default 100), METRICS_PORT (default none -> no listener; live 9080), JAEGER_SAMPLE_RATIO (default 0.01), TLS (default off), MEMC_TIMEOUT (default 2s), DSB_GRPC_NETWORK (unused in frontend, registry.getLocalIP only); note: file unreadable (looks like secret to …
- **hotel@frontend.service (systemd unit)** `hotel-frontend:cfg:unit` [/etc/systemd/system/hotel@.service:1]: systemd template unit: sets HOTEL_CONFIG, env file, working dir, restart policy
  - effective: HOTEL_CONFIG=/etc/hotel/config.json, EnvironmentFile=/etc/hotel/frontend.env, WorkingDirectory=/opt/hotel/current, User/Group=hotel, Restart=on-failure RestartSec=3, TimeoutStopSec=10, NoNewPrivileges, ProtectSystem=full; note: values verified (unit readable); path: /etc/systemd/system/ho…

### external_api
- **Consul (service discovery + LB)** `hotel-frontend:api:consul` [dialer/dialer.go:34]: Consul HTTP API for service discovery / client-side load balancing
  - host: vps1:8500; how: grpc-consul-resolver consul:// + registry.Client round_robin balancer; role: service discovery: resolve srv-* names to addresses; client-side LB; target_service: svc:consul
- **Jaeger (tracing spans)** `hotel-frontend:api:jaeger` [tracing/tracer.go:34]: Jaeger agent UDP reporter for distributed-trace spans
  - host: mon (10.97.0.215):6831/udp; how: jaeger-client-go UDP reporter, span buffer flush 1s; sample: JAEGER_SAMPLE_RATIO env (default 0.01); target_service: svc:jaeger

### file_store
- **embedded static content** `hotel-frontend:file:static` [services/frontend/server.go:31]: Static web UI embedded via go:embed (index.html + CSS), served from memory
  - functions: http.FileServer(http.FS(staticContent)) in server.go Run (line 60-63, 97); note: no writes at runtime; no persistence. Service is stateless otherwise.; path: repo: services/frontend/static/* (embedded at build time); served from in-memory embed.FS; serves: index.html, stylesheets/main.css

### log_source
- **journald (zerolog)** `hotel-frontend:log:journald` [obs/metrics.go:88]: Service log: zerolog JSON to stdout, captured by systemd journald
  - default: stdout (journald); format: zerolog JSON with svc=frontend, timestamp, caller; note: default setup; LOG_LEVEL from frontend.env (unverified value). No custom log file.; path: journalctl -u hotel@frontend

### setting
- **KnativeDomainName (dial mode switch)** `hotel-frontend:set:knative` [services/frontend/server.go:196]: Switches gRPC dialing between consul DNS suffix mode and healthy+round_robin mode
  - effect: if non-empty, dials consul://consulAddr/name.domain (per-service DNS suffix); if empty, dials consul://consulAddr/name?healthy=true with round_robin LB. Unverified which mode is live.; name: KnativeDomainName; set_in: /etc/hotel/config.json (read main.go:36)

## Dependencies
### framework
- **google.golang.org/grpc** `hotel-frontend:dep:grpc` [go.mod:19]: gRPC client (outgoing calls to 7 services)
  - declared: v1.56.3 (go.mod); role: HTTP client conn to 7 services, keepalive, insecure by default
- **hashicorp/consul/api** `hotel-frontend:dep:consul-api` [go.mod:10]: Consul Go API client (client-side load balancer source)
  - declared: v1.26.1 (go.mod; consul replaced to v1.15.7); role: consul API client for LB (registry.Client)
- **mbobakov/grpc-consul-resolver** `hotel-frontend:dep:grpc-consul-resolver` [go.mod:11]: Consul-based gRPC name resolver (service discovery)
  - declared: v1.5.3 (go.mod); role: resolves consul://<consul>/<name> to backend addresses
- **opentracing + jaeger-client-go** `hotel-frontend:dep:jaeger` [go.mod:16]: Distributed tracing: opentracing/jaeger spans over HTTP + gRPC
  - declared: opentracing v1.2.0 + jaeger-client-go v2.30.0 + go-stdlib v1.0.0 (go.mod); role: HTTP server spans (tracing.TracedServeMux) + client spans (otgrpc); UDP reporter to jaegerAddress
- **prometheus/client_golang** `hotel-frontend:dep:prometheus-client` [go.mod:14]: Prometheus client: exposes /metrics on METRICS_PORT
  - declared: v1.17.0 (go.mod); role: obs/metrics.go registers http_requests_total, http_request_duration_seconds, http_response_size_bytes, requests_in_flight, app_panics_total, app_log_messages_total, build_info; exposed at METRICS_PORT
- **rs/zerolog** `hotel-frontend:dep:zerolog` [go.mod:15]: Structured JSON logging (obs.Init sets global logger to stdout)
  - declared: v1.31.0 (go.mod); role: structured logging to stdout (captured by journald)

# Service hotel geo (Level 2)

- code_folder: cmd/geo; config: /etc/hotel/config.json (GeoPort=8083, GeoMongoAddress=vps3:27017 user geo authSource admin, consulAddress=vps1:8500, jaegerAddress=mon:6831, GeoIP unset), /etc/hotel/geo.env (LOG_LEVEL, METRICS_PORT, GC, JAEGER_SAMPLE_RATIO, TLS); deploy_path: /opt/hotel/current/bin/geo…

## Entry points
### backend_route
- **Geo/Nearby** `hotel-geo:route:Geo/Nearby` [services/geo/server.go:95]: gRPC route returning hotel IDs within a radius of a lat/lon
  - method: Geo/Nearby; input: lat, lon (float32); output: hotelIds []string (max 5 within 10 km, in-memory clustering index); handler: services/geo/server.go:95; consul_name: srv-geo; grpc_port: 8083
  - passes through: geo Server, geoindex ClusteringIndex
- **gRPC health service** `hotel-geo:route:health` [obs/lifecycle.go:19]: Standard gRPC health check service registered on the same server
  - handler: obs/lifecycle.go:19 ServeGRPC registers healthpb health server and sets SERVING; method: health v1 Check; grpc_port: 8083

## Components
### client
- **registry.Client (consul)** `hotel-geo:dep:consul` [services/geo/server.go:56]: Consul registration client (srv-geo)
  - role: service registration in consul (Register/Deregister srv-geo, uuid instance id); declared: repo package hotel/registry
  - uses: consul agent API (vps1:8500) (call)

### component
- **geoindex ClusteringIndex** `hotel-geo:comp:geoIndex` [services/geo/server.go:34]: In-memory spatial index loaded from Mongo at startup; KNearest queries
  - class: geoindex.ClusteringIndex (services/geo/server.go:34); newGeoIndex() (server.go:139) loads all geo-db.geo docs into an in-memory index at startup; behavior: In-memory spatial index; all reads served from memory after startup, no live DB reads during requests

### middleware
- **obs package (interceptors, lifecycle)** `hotel-geo:comp:obs` [obs/lifecycle.go:1]: Shared package: gRPC interceptors, health service, graceful shutdown, metrics
  - what: gRPC health + tracing/metrics interceptor chain (obs.ServerOptions adds otgrpc.OpenTracingServerInterceptor then ServerInterceptor); graceful shutdown on SIGTERM/SIGINT (5s max, deregister from consul); shared_by: all hotel services
  - uses: jaeger agent (mon:6831/udp) (call)

### service_class
- **geo Server** `hotel-geo:comp:Server` [services/geo/server.go:31]: Main gRPC server struct; handles Nearby, manages lifecycle and consul registration
  - class: Server (services/geo/server.go:31) — implements GeoServer; Run() starts gRPC on :8083 with keepalive (120s timeout, PermitWithoutStream), registers in consul, deregisters on SIGTERM/SIGINT via obs.ServeGRPC; getNearbyPoints() does KNearest on the in-memory index (max 5 results, 10 km radius);…
  - uses: mongo geo-db (vps3:27017) (call), geo-db.geo collection (read)

## Resources
### config_file
- **/etc/hotel/config.json** `hotel-geo:setting:config.json` [cmd/geo/main.go:23]: Service config: mongo address, port, IP, jaeger and consul addresses
  - keys_used_by_geo: ["GeoMongoAddress", "GeoPort", "GeoIP", "jaegerAddress", "consulAddress"]; env_file: /etc/hotel/geo.env (HOTEL_CONFIG=/etc/hotel/config.json set by systemd unit hotel@.service); location: /etc/hotel/config.json on vps2; type: json map[string]string

### external_api
- **consul agent API (vps1:8500)** `hotel-geo:api:consul` [registry/registry.go:77]: Outbound call: registers/deregisters srv-geo in the consul agent on vps1
  - action: call; answers: calls; host: vps1:8500; how: HTTP consul API; target_service: consul; usage: Agent().ServiceRegister(srv-geo) at startup with gRPC health check (5s interval, 2s timeout, deregister after 30m); ServiceDeregister on SIGTERM/SIGINT and after graceful stop
- **jaeger agent (mon:6831/udp)** `hotel-geo:api:jaeger` [tracing/tracer.go:34]: Outbound call: span reporting to the jaeger agent on mon over UDP
  - action: call; answers: calls; host: mon:6831/udp; how: UDP thrift compact (jaeger reporter, buffer flush 1s); target_service: jaeger; usage: every gRPC RPC span is reported via otgrpc interceptor + jaeger client; probabilistic sampler, ratio from JAEGER_SAMPLE_RATIO (default 0.01)
- **mongo geo-db (vps3:27017)** `hotel-geo:api:mongo` [cmd/geo/db.go:39]: Outbound call: mongo client to the geo instance on vps3 (startup read + conditional seed only)
  - action: call; answers: calls; db: geo-db, collection geo; host: vps3:27017; how: mongo wire protocol (connection string from config key GeoMongoAddress, user geo, authSource admin, password masked); target_service: mongodb (x8); usage: connect at startup; SeedOnce inserts 80 points only if collectio…

### log_source
- **stdout → journald (zerolog)** `hotel-geo:log:stdout` [obs/metrics.go:88]: Zerolog to stdout captured by journald; request path logs only at trace/debug (off by default)
  - command: journalctl -u hotel@geo; custom: zerolog ConsoleWriter to stdout (RFC3339 time, no color, svc=geo, Caller); captured by journald via systemd unit hotel@geo; records: lifecycle/startup (config read, mongo connect, seed, consul register, metrics on :9083), gRPC serve, graceful shutdown; reque…

### setting
- **Environment variables** `hotel-geo:setting:env` [tune/setting.go:96]: Env vars: LOG_LEVEL, METRICS_PORT, GC, JAEGER_SAMPLE_RATIO, HOTEL_CONFIG
  - env_vars: ["HOTEL_CONFIG (path to config.json, set by systemd unit)", "LOG_LEVEL (default info; controls zerolog global level)", "METRICS_PORT (metrics HTTP listener; unset = no listener; unit sets 9083)", "GC (GC percent, default 100)", "JAEGER_SAMPLE_RATIO (default 0.01, capped at 1.0)"]; location…
- **config.json geo keys (verified values)** `hotel-geo:setting:config.values` [cmd/geo/main.go:36]: Verified geo config keys: port 8083, mongo vps3:27017, consul vps1:8500, jaeger mon:6831, GeoIP unset
  - keys_verified_on_vps2: {"GeoPort": "8083", "GeoMongoAddress": "vps3:27017 user geo authSource admin (password omitted/masked)", "GeoIP": "NOT present in config -> empty -> registry.Register falls back to getLocalIP() (first non-loopback IPv4)", "consulAddress": "vps1:8500", "jaegerAddress": "mon:683…

### table
- **geo-db.geo collection** `hotel-geo:table:geo` [cmd/geo/db.go:49]: MongoDB collection holding hotel lat/lon points; seeded at startup, read once into memory
  - columns: ["hotelId (string)", "lat (float64)", "lon (float64)"]; functions: ["initializeDatabase in cmd/geo/db.go (seed 80 points if empty)", "newGeoIndex in services/geo/server.go (full read into memory at startup)"]; index: ascending on hotelId (created by obs.SeedOnce); db: geo-db; port: 27017; w…

## Dependencies
### library
- **go.mongodb.org/mongo-driver** `hotel-geo:dep:mongo-driver` [cmd/geo/db.go:10]: MongoDB driver (connection, BSON, command monitor)
  - role: MongoDB driver; connection, BSON, command monitor for metrics; declared: go.mod (go.mongodb.org/mongo-driver)
- **google.golang.org/grpc** `hotel-geo:dep:grpc` [services/geo/server.go:20]: gRPC framework (server, keepalive, health)
  - role: gRPC framework; server options, keepalive, health service; declared: go.mod (google.golang.org/grpc)
- **hailocab/go-geoindex** `hotel-geo:dep:go-geoindex` [services/geo/server.go:15]: In-memory spatial index library (ClusteringIndex)
  - role: in-memory geo spatial index (ClusteringIndex, KNearest); declared: go.mod (github.com/hailocab/go-geoindex)
- **rs/zerolog** `hotel-geo:dep:zerolog` [obs/metrics.go:16]: Structured logging library
  - role: structured logging to stdout (RFC3339 timestamps, no color, svc field); level hook counts app_log_messages_total; declared: go.mod (github.com/rs/zerolog)
- **uber/jaeger-client-go** `hotel-geo:dep:jaeger-client` [tracing/tracer.go:10]: Jaeger tracer client (spans via UDP to jaeger agent)
  - role: Jaeger tracer (probabilistic sampler, flushes to jaeger agent via UDP 6831); otgrpc interceptor for spans on every RPC; declared: go.mod (github.com/uber/jaeger-client-go)

# Service hotel profile (Level 2)

Go gRPC service serving hotel profiles (GetProfiles), cache-first via profile memcached + profile-db.

- code_folder: cmd/profile; config: /etc/hotel/config.json, /etc/hotel/profile.env; deploy_path: /opt/hotel/current/bin/profile (systemd unit hotel@profile on vps2); entry_point: no (gRPC only); grpc_port: 8081; language: Go (gRPC); logs: ["journalctl -u hotel@profile (zerolog JSON to stdout->journald…

## Entry points
### backend_route
- **Profile/GetProfiles** `hotel-profile:route:Profile/GetProfiles` [services/profile/server.go:92]: gRPC RPC returning hotel profiles for a list of hotel IDs (cache-first).
  - answers: starts; grpc_port: 8081; handler: Server.GetProfiles (services/profile/server.go:92); method: gRPC; note: Only RPC in the service. Reads hotelIds, cache-first via memcached GetMulti, mongo FindOne on miss, writes back to memcached. No write RPC exists.; request: repeated hotelIds + locale; …
  - passes through: profile.Server, obs.ServerInterceptor, OpenTracing gRPC interceptor
  - uses: MongoDB profile (call), profile memcached cache (write), profile-db.hotels (read)
- **gRPC health** `hotel-profile:route:health` [obs/lifecycle.go:20]: gRPC health service (registered by obs.ServeGRPC) on the same port.
  - answers: starts; handler: grpc healthpb HealthServer registered in obs.ServeGRPC (obs/lifecycle.go:18); method: gRPC health; note: Standard grpc health service; consul agent gRPC check every 5s uses it (registry.go).; port: 8081

## Components
### client
- **Memcached client (gomemcache)** `hotel-profile:comp:memc` [services/profile/server.go:108]: gomemcache client: cache-first GetMulti, Set-back on miss.
  - answers: passes; client: *memcache.Client built by tune.NewMemCClient2 (splits comma list, timeout from MEMC_TIMEOUT default 2s, MaxIdleConns 512); operations: GetMulti(hotelIds) on read; Set(&memcache.Item{Key:hotelId, Value:json}) on mongo miss; no TTL set on Set; target: profile memcached :11212 …
- **registry.Client (consul)** `hotel-profile:comp:registry` [registry/registry.go:13]: Consul client: registers srv-profile at start, deregisters on shutdown.
  - answers: passes; class: registry.Client (*consul.Client); methods: Register(name,srv-profile,uuid,ip,port) with gRPC health check interval 5s / deregister-after 30m; Deregister(id); getLocalIP via DSB_GRPC_NETWORK env
  - uses: Consul API (call)

### middleware
- **OpenTracing gRPC interceptor** `hotel-profile:comp:tracing-interceptor` [services/profile/server.go:61]: Jaeger OpenTracing server interceptor wrapping every gRPC method.
  - answers: passes; applies_to: all gRPC unary methods (first in chain); behavior: otgrpc.OpenTracingServerInterceptor(s.Tracer); injects server span; GetProfiles adds child spans 'memcached_get_profile' and 'mongo_profile'.
  - uses: Jaeger agent (call)
- **obs.ServerInterceptor** `hotel-profile:comp:ServerInterceptor` [obs/interceptors.go:40]: Shared gRPC unary interceptor: panic recovery, request counters + latency histogram, error logging.
  - answers: passes; applies_to: all gRPC unary methods; behavior: recovers panics -> app_panics_total + code Internal; increments inFlight; records grpc_server_requests_total (method,code) and grpc_server_request_duration_seconds; logs 'request failed' (method,code) on error.

### service_class
- **profile.Server** `hotel-profile:comp:Server` [services/profile/server.go:29]: Main gRPC server struct implementing Profile service; holds mongo, memcached, consul, tracer.
  - answers: passes; class: profile.Server (embeds pb.UnimplementedProfileServer); fields: Tracer, Port, IpAddr, MongoClient *mongo.Client, Registry *registry.Client, MemcClient *memcache.Client; note: Run() starts gRPC server (keepalive 120s, optional TLS), registers srv-profile in consul, serves until…
  - uses: profile-db.hotels (write)

## Resources
### cache
- **profile memcached cache** `hotel-profile:cache:memcached` [services/profile/server.go:155]: Memcached profile cache: JSON hotel per hotelId, populated on cache miss.
  - client: gomemcache, target profile memcached :11212 (vps2); key_pattern: hotelId string (e.g. "42"); value: JSON-marshalled Hotel proto message; ttl: none set (memc default 0 = never expires); writes: Set on every mongo miss in GetProfiles

### config_file
- **/etc/hotel/config.json** `hotel-profile:setting:config.json` [cmd/profile/main.go:23]: Main service config: port, IP, mongo/memcached/jaeger/consul addresses.
  - answers: settings; keys: ["ProfilePort=8081", "ProfileIP", "ProfileMongoAddress", "ProfileMemcAddress", "jaegerAddress", "consulAddress"]; note: read as flat map[string]string; secrets (mongo auth) masked in live file; path: /etc/hotel/config.json (systemd Environment HOTEL_CONFIG); values_in_repo_d…

### external_api
- **Consul API** `hotel-profile:api:consul` [registry/registry.go:13]: Consul service registration (srv-profile).
  - answers: calls; host: vps1:8500; protocol: http (consul agent API); target_service: consul; usage: Register/Deregister srv-profile at start/stop; consul gRPC health check (5s) on profile:8081
- **Jaeger agent** `hotel-profile:api:jaeger` [tracing/tracer.go:18]: Jaeger span reporting (UDP).
  - answers: calls; env_var: jaegerAddress (config.json); JAEGER_SAMPLE_RATIO env, default 0.01; host: mon:6831; protocol: udp thrift compact (jaeger reporter, BufferFlushInterval 1s); target_service: jaeger; usage: span reporting for all traces
- **MongoDB profile** `hotel-profile:api:mongo` [cmd/profile/db.go:32]: MongoDB profile-db on vps3:27018 (hotels collection).
  - answers: calls; env_var: ProfileMongoAddress (config.json); host: vps3:27018; protocol: mongo wire protocol; target_service: mongodb (x8) profile instance; usage: startup seed (SeedOnce on profile-db.hotels) + GetProfiles FindOne on cache miss

### log_source
- **journal (hotel@profile)** `hotel-profile:log:journal` [obs/metrics.go:88]: Service log: zerolog JSON to stdout -> journald, read via journalctl -u hotel@profile.
  - answers: logs; command: journalctl -u hotel@profile; format: zerolog JSON to stdout (ConsoleWriter, RFC3339, NoColor), fields: level,timestamp,caller,svc=profile; hook: levelHook counts app_log_messages_total by level; level_default: info (tune.defaultLogLevel); LOG_LEVEL env in profile.env unverifi…

### setting
- **/etc/hotel/profile.env** `hotel-profile:setting:profile.env` [tune/setting.go:15]: Per-service env file (systemd EnvironmentFile): LOG_LEVEL, METRICS_PORT, GC, TLS etc.
  - answers: settings; env: HOTEL_CONFIG=/etc/hotel/config.json (unit), EnvironmentFile=/etc/hotel/profile.env (unit; file content masked/unreadable); known_keys_from_code: ["LOG_LEVEL", "GC", "METRICS_PORT", "MEMC_TIMEOUT", "JAEGER_SAMPLE_RATIO", "TLS", "DSB_GRPC_NETWORK", "jaegeraddr/consuladdr flags"…

### table
- **profile-db.hotels** `hotel-profile:table:hotels` [cmd/profile/db.go:172]: MongoDB hotels collection: one document per hotel profile.
  - columns: ["id", "name", "phoneNumber", "description", "address{streetNumber,streetName,city,state,country,postalCode,lat,lon}"]; db: profile-db (on profile mongo, vps3:27018); functions: ["initializeDatabase + obs.SeedOnce in cmd/profile/db.go:173 (write: InsertMany 80 seed docs if collection empty,…

## Dependencies
### framework
- **google.golang.org/grpc** `hotel-profile:dep:grpc` [go.mod:19]: gRPC framework (server + keepalive + health + TLS).
  - declared: v1.56.3 (go.mod); kind: framework; note: gRPC server; keepalive 120s, health service, optional TLS via tls.GetServerOpt

### library
- **bradfitz/gomemcache** `hotel-profile:dep:gomemcache` [go.mod:6]: Memcached client (profile cache).
  - declared: v0.0.0-20230905024940 (go.mod); kind: library; note: gomemcache client via tune.NewMemCClient2 (timeout MEMC_TIMEOUT default 2s, MaxIdleConns 512)
- **go.mongodb.org/mongo-driver** `hotel-profile:dep:mongo-driver` [go.mod:17]: MongoDB driver (profile-db access).
  - declared: v1.12.2 (go.mod); kind: library; note: mongo.Connect with obs.ClientOptions (ApplyURI + command monitor -> mongo_op_duration_seconds); db profile-db, collection hotels
- **hashicorp/consul/api** `hotel-profile:dep:consul-api` [go.mod:10]: Consul API client (service registration).
  - declared: v1.26.1 (go.mod); replace consul => v1.15.7; kind: library; note: hashicorp/consul/api: register/deregister srv-profile, gRPC health check
- **prometheus/client_golang** `hotel-profile:dep:prometheus-client` [go.mod:14]: Prometheus metrics client.
  - declared: v1.17.0 (go.mod); kind: library; note: prometheus client_golang: /metrics on METRICS_PORT (profile: 9081), build_info, grpc_server_*, cache_requests_total, mongo_op_duration_seconds, app_log_messages_total, requests_in_flight, app_panics_total
- **rs/zerolog** `hotel-profile:dep:zerolog` [go.mod:15]: Zerolog structured logging.
  - declared: v1.31.0 (go.mod); kind: library; note: zerolog: console writer to stdout, global level from LOG_LEVEL (default info), level hook feeds app_log_messages_total
- **uber/jaeger-client-go** `hotel-profile:dep:jaeger` [go.mod:16]: Jaeger/OpenTracing (distributed tracing).
  - declared: v2.30.0+incompatible (go.mod) + opentracing-go v1.2.0 + grpc-opentracing; kind: library; note: jaeger-client-go tracer; probabilistic sampler (JAEGER_SAMPLE_RATIO default 0.01); reporter UDP to jaegerAddress; otgrpc server interceptor

# Service hotel rate (Level 2)

gRPC service returning hotel rate plans (Rate/GetRates); cache-aside via memcached, source of truth rate-db on vps3.

- code_folder: cmd/rate; config: /etc/hotel/config.json, /etc/hotel/rate.env; deploy_path: /opt/hotel/current/bin/rate (systemd unit hotel@rate on vps2); entry_point: no (gRPC only); grpc_port: 8084; language: Go (gRPC); logs: ["journalctl -u hotel@rate"]; metrics: prometheus job=hotel instance vps2:9…

## Entry points
### backend_route
- **Rate/GetRates** `hotel-rate:route:Rate/GetRates` [services/rate/server.go:92]: Only business route: returns rate plans for a list of hotel ids (inDate/outDate accepted in Request but never used by the handler).
  - answers: starts; evidence: services/rate/proto/rate.proto; services/rate/server.go:92; search calls it: services/search/server.go:148; handler: (*Server).GetRates in services/rate/server.go:92; method: gRPC unary; path: /rate.Rate/GetRates
  - passes through: rate.Server, obs.ServerInterceptor
  - uses: memcached rate cache (vps2:11211) (call), memcached rate cache (write), rate-db.inventory (read)
- **gRPC health** `hotel-rate:route:health` [obs/lifecycle.go:21]: Standard gRPC health service registered by shared obs.ServeGRPC; used by consul's gRPC service check.
  - answers: starts; evidence: obs/lifecycle.go:19-22; consul registration check uses GRPC type (registry/registry.go:90-94); handler: grpc health service (google.golang.org/grpc/health)

## Components
### client
- **registry.Client (consul)** `hotel-rate:comp:registry` [registry/registry.go:26]: Consul agent client: Register srv-rate (id=uuid, gRPC health check every 5s) and Deregister on shutdown.
  - answers: passes; class: registry.Client; evidence: registry/registry.go:77-103
  - uses: consul agent (vps1:8500) (call)

### middleware
- **obs.ServerInterceptor** `hotel-rate:comp:interceptor` [obs/interceptors.go:40]: Shared unary interceptor: in-flight gauge, panic recovery, request/duration metrics, error logging on non-OK status.
  - answers: passes; evidence: obs/interceptors.go:40-61; covers: all gRPC entry points

### service_class
- **rate.Server** `hotel-rate:comp:RateServer` [services/rate/server.go:31]: The gRPC server struct: consul registration, listen, GetRates cache-aside logic.
  - class: rate.Server; evidence: services/rate/server.go:31-89; flows: Run(): registers srv-rate in consul with gRPC check (5s interval, deregister after 30m critical); keepalive timeout 120s; TLS only if TLS env set; GetRates(): memcached GetMulti on keys rate:<hotelId>; per-miss goroutine does FULL c…
  - uses: jaeger agent (mon:6831/udp) (publish), rate-db mongod (vps3:27019) (call), rate-db.inventory (write)

## Resources
### cache
- **memcached rate cache** `hotel-rate:cache:rate` [services/rate/server.go:205]: Memcached cache-aside store for rate plans per hotel.
  - answers: stores; evidence: services/rate/server.go:111 (GetMulti), :175 (Set); cacheKey/cacheKeyPrefix/cacheTTL at :204-209; key_pattern: rate:<hotelId>; note: value = json-per-line RatePlan for that hotel; TTL 45 days so price changes in rate-db appear without a flush; Set is fire-and-forget gorout…

### config_file
- **/etc/hotel/config.json (rate keys)** `hotel-rate:cfg:config.json` [cmd/rate/main.go:24]: Main config file (path from $HOTEL_CONFIG or config.json) providing port, mongo URI and memcached address.
  - answers: settings; evidence: cmd/rate/main.go:24,37,42,45-46; live keys verified on vps2 (sudo grep): RatePort=8084, RateMemcAddress=vps2:11211, RateMongoAddress=rate:<masked>@vps3:27019/?authSource=admin; keys_used: ["RatePort (listen port)", "RateIP (register address)", "RateMongoAddress (mongo UR…

### external_api
- **consul agent (vps1:8500)** `hotel-rate:api:consul` [cmd/rate/main.go:62]: Consul registration endpoint for service discovery.
  - answers: calls; evidence: cmd/rate/main.go:62; registry/registry.go:77-103; host: vps1:8500 (10.97.0.126); protocol: HTTP (consul agent API); target_service: consul; uses: register srv-rate at start, deregister on stop; address from consulAddress in /etc/hotel/config.json (or -consuladdr flag)
- **jaeger agent (mon:6831/udp)** `hotel-rate:api:jaeger` [cmd/rate/main.go:55]: Jaeger span reporting endpoint.
  - answers: calls; evidence: cmd/rate/main.go:55; spans at services/rate/server.go:104,142; host: mon:6831/udp (10.97.0.215); protocol: UDP (jaeger thrift reporter); target_service: jaeger; uses: span reporting (memcached_get_multi_rate, mongo_rate spans; otgrpc interceptor on all handlers); address fr…
- **memcached rate cache (vps2:11211)** `hotel-rate:api:memcached` [services/rate/server.go:111]: Memcached instance for rate plans; GetMulti at request start, Set after cache-miss fill.
  - answers: calls; evidence: services/rate/server.go:111,175; host: vps2:11211 (10.97.0.232); protocol: memcached text protocol (gomemcache); target_service: memcached (x4); timeout: MEMC_TIMEOUT env, default 2s (tune/setting.go:55-62)
- **rate-db mongod (vps3:27019)** `hotel-rate:api:mongo` [cmd/rate/db.go:132]: MongoDB rate-db on vps3:27019; the service's source of truth.
  - answers: calls; evidence: cmd/rate/db.go:122,132; services/rate/server.go:146; host: vps3:27019 (10.97.0.164); protocol: mongo wire protocol; target_service: mongodb (x8); uses: startup seed (SeedOnce, only when empty) + full-collection Find on every memcached miss; authSource=admin, password masked

### log_source
- **journal (hotel@rate)** `hotel-rate:log:journal` [obs/metrics.go:88]: All service logs: zerolog stdout captured by journald under unit hotel@rate.
  - answers: logs; command: journalctl -u hotel@rate; custom: custom (zerolog ConsoleWriter set up in obs.Init, obs/metrics.go:88-89); format: zerolog console format on stdout: RFC3339 timestamp, caller, svc=rate field, NoColor; level: global level from LOG_LEVEL env (default info via tune/setting.go:34…

### setting
- **TLS / METRICS_PORT env vars** `hotel-rate:setting:tls-metrics-env` [tls/options.go:56]: Optional TLS on the gRPC listener and the Prometheus metrics port.
  - answers: settings; evidence: tls/options.go:56-78,120-123; obs/metrics.go:92-95; env: TLS (absent/invalid -> TLS disabled; true/1 or cipher suite name -> enable, needs x509/*.pem in cwd), METRICS_PORT (metrics listener; unset = no listener); note: rate.env unreadable in this run (refused as secret f…
- **tune env vars (LOG_LEVEL, GC, MEMC_TIMEOUT)** `hotel-rate:setting:tune-env` [tune/setting.go:22]: Env-driven tuning: global zerolog level, GC percent, memcached client timeout.
  - answers: settings; evidence: tune/setting.go:22-53,55-62; env: LOG_LEVEL (default info; ERROR if unset), GC (default 100), MEMC_TIMEOUT (default 2s)

### table
- **rate-db.inventory** `hotel-rate:table:rate-db.inventory` [cmd/rate/db.go:132]: Mongo collection of rate plans (test data seeded at startup); source of truth for GetRates.
  - answers: stores; columns: ["hotelId", "code", "inDate", "outDate", "roomType{bookableRate,code,roomDescription,totalRate,totalRateInclusive}"]; evidence: services/rate/server.go:146-153 (read); cmd/rate/db.go:132-133 (write: SeedOnce); functions: seed: obs.SeedOnce in cmd/rate/db.go:133 (startup, on…

## Dependencies
### framework
- **google.golang.org/grpc** `hotel-rate:dep:grpc` [go.mod:19]: gRPC server framework (also keepalive package).
  - answers: depends; declared_version: v1.56.3; evidence: go.mod:19; running_version: unverified (built from this go.mod)

### library
- **github.com/bradfitz/gomemcache** `hotel-rate:dep:gomemcache` [go.mod:6]: Memcache client; talks to vps2:11211 via text protocol (timeout from MEMC_TIMEOUT, default 2s).
  - answers: depends; declared_version: v0.0.0-20230905024940-24af94b03874; evidence: go.mod:6; running_version: unverified (built from this go.mod)
- **github.com/hashicorp/consul/api** `hotel-rate:dep:consul-api` [go.mod:10]: Consul agent client for service registration (used by registry package).
  - answers: depends; declared_version: v1.26.1; evidence: go.mod:10; running_version: unverified (built from this go.mod)
- **github.com/prometheus/client_golang** `hotel-rate:dep:prometheus-client` [go.mod:14]: Prometheus client; /metrics listener on METRICS_PORT (9084 in deployment).
  - answers: depends; declared_version: v1.17.0; evidence: go.mod:14; obs/metrics.go; running_version: unverified (built from this go.mod)
- **github.com/rs/zerolog** `hotel-rate:dep:zerolog` [go.mod:15]: Structured logging to stdout (console writer), level from LOG_LEVEL env.
  - answers: depends; declared_version: v1.31.0; evidence: go.mod:15; obs.Init obs/metrics.go:89; running_version: unverified (built from this go.mod)
- **github.com/uber/jaeger-client-go** `hotel-rate:dep:jaeger-client` [go.mod:16]: Jaeger tracer; spans reported to mon:6831/udp (grpc-opentracing interceptor wraps all handlers).
  - answers: depends; declared_version: v2.30.0+incompatible; evidence: go.mod:16; tracing.Init called in cmd/rate/main.go:55; running_version: unverified (built from this go.mod)
- **go.mongodb.org/mongo-driver** `hotel-rate:dep:mongo-driver` [go.mod:17]: MongoDB driver; talks to vps3:27019 (rate-db) via wire protocol.
  - answers: depends; declared_version: v1.12.2; evidence: go.mod:17; running_version: unverified (built from this go.mod)

# Service hotel recommendation (Level 2)

gRPC service returning hotel ids best by distance/rate/price from an in-memory snapshot of recommendation-db.

- code_folder: cmd/recommendation; config: /etc/hotel/config.json (RecommendPort=8085, RecommendMongoAddress -> vps3:27020), /etc/hotel/recommendation.env (HOTEL_CONFIG, LOG_LEVEL, GC, METRICS_PORT=9085, TLS?, JAEGER_SAMPLE_RATIO? — env file root-only, values unverified); deploy_path: /opt/hotel/curre…

## Entry points
### backend_route
- **Recommendation/GetRecommendations** `hotel-recommendation:route:Recommendation/GetRecommendations` [services/recommendation/server.go:91]: gRPC route: returns hotel ids scoring best on distance (dis), rate, or price from an in-memory snapshot.
  - handler: (*Server).GetRecommendations; in_memory_only: hotels map loaded once at startup; no per-request DB access; method: gRPC; note: default branch logs warn 'Wrong require parameter' and returns empty HotelIds (no error); path: Recommendation/GetRecommendations; require_values: ["dis (closest: -…
  - passes through: recommendation.Server, obs.ServerInterceptor + otgrpc tracing
- **gRPC health (grpc.health.v1)** `hotel-recommendation:route:health` [obs/lifecycle.go:20]: gRPC health endpoint (registered by obs.ServeGRPC) used by consul's 5s check.
  - handler: grpc health service registered by obs.ServeGRPC (obs/lifecycle.go:20-22), status set SERVING at startup, Shutdown() on SIGTERM/SIGINT; note: used by consul's 5s gRPC check registered at registry.Client.Register (registry/registry.go:91); path: grpc.health.v1.Health/Check

## Components
### client
- **registry.Client** `hotel-recommendation:comp:registry-client` [registry/registry.go:26]: Consul client: registers/deregisters the service with a gRPC health check.
  - class: registry.Client; note: env DSB_GRPC_NETWORK selects NIC when multiple IPs; Register adds gRPC health check interval 5s / timeout 2s / DeregisterCriticalServiceAfter 30m; purpose: register name srv-recommendation with uuid + ip + port at startup; Deregister(uuid) on shutdown (also called by ob…
  - uses: consul agent (vps1:8500) (call)

### middleware
- **obs.ServerInterceptor + otgrpc tracing** `hotel-recommendation:comp:obs-interceptor` [obs/interceptors.go:40]: Shared middleware on every gRPC route: metrics, panic recovery, failure logging, tracing.
  - covers: all gRPC routes (applied in Server.Run via obs.ServerOptions + otgrpc.OpenTracingServerInterceptor(s.Tracer), server.go:60); does: recovers panics (panics metric + log.Error 'recovered from panic'), increments grpc_server_requests with code label, observes grpc_server_duration, log.Error 're…

### module
- **initializeDatabase (cmd/recommendation)** `hotel-recommendation:comp:db-init` [cmd/recommendation/db.go:21]: Startup module: builds 80 test hotels, connects to MongoDB, seeds when empty.
  - class: initializeDatabase (package main); note: builds 80 hardcoded test Hotel docs (6 explicit + 74 generated), connects to mongodb://<RecommendMongoAddress>, SeedsOnce on recommendation-db.recommendation with hotelId index; returns client + close func; log.Panic on connect error, log.Fatal on seed…
  - uses: mongod@recommendation (vps3:27020) (call), recommendation-db.recommendation (write)
- **loadRecommendations** `hotel-recommendation:comp:load-recommendations` [services/recommendation/server.go:114]: Startup loader: reads the whole recommendation collection into the in-memory map (error paths under-logged).
  - class: loadRecommendations; functions: ["Find(bson.D{}) once at startup (server.go:116) read", "SeedOnce write in cmd/recommendation/db.go:77 when empty"]; note: bug in current code: Msgf format string 'Failed get hotels data: ' has no %s verb so the error text is dropped (server.go:118 and :124); t…
  - uses: recommendation-db.recommendation (read)

### service_class
- **recommendation.Server** `hotel-recommendation:comp:Server` [services/recommendation/server.go:28]: Main gRPC server: loads hotels into memory, serves recommendations, registers in consul.
  - class: recommendation.Server; fields: hotels map[string]Hotel, uuid, Tracer, Port, IpAddr, MongoClient, Registry; note: Run() starts gRPC server on :Port (config RecommendPort), keepalive 120s, optional TLS via tls.GetServerOpt, registers srv-recommendation in consul, deregisters on shutdown; hotels…
  - uses: jaeger agent (mon:6831/udp) (call), recommendation-db.recommendation (read)

## Resources
### external_api
- **consul agent (vps1:8500)** `hotel-recommendation:api:consul` [registry/registry.go:77]: Consul register/deregister of srv-recommendation with a 5s gRPC health check.
  - answers: calls; host: vps1:8500; protocol: HTTP consul API; target_service: consul; what: ServiceRegister('srv-recommendation', gRPC check 5s/2s, DeregisterCriticalServiceAfter 30m) at startup; ServiceDeregister(uuid) on SIGTERM/SIGINT (obs.ServeGRPC) and in Server.Shutdown
- **jaeger agent (mon:6831/udp)** `hotel-recommendation:api:jaeger` [tracing/tracer.go:28]: Jaeger span reporting for gRPC requests, 1% probabilistic sampling by default.
  - answers: calls; host: mon:6831/udp; protocol: UDP (thrift) to jaeger agent; sampler: probabilistic, default 0.01 (JAEGER_SAMPLE_RATIO env can raise it, capped at 1); spans: server span per gRPC call via otgrpc.OpenTracingServerInterceptor(s.Tracer) in services/recommendation/server.go:60; LogSpans f…
- **mongod@recommendation (vps3:27020)** `hotel-recommendation:api:mongo` [cmd/recommendation/main.go:37]: MongoDB (db recommendation-db) read once at startup into the in-memory hotels map; seeded with 80 test docs when empty.
  - answers: calls; host: vps3:27020; protocol: mongo wire protocol; target_service: mongodb (x8) / mongod@recommendation; when: startup only: SeedOnce (EstimatedDocumentCount + InsertMany if empty, index on hotelId) in cmd/recommendation/db.go:77, and Find(bson.D{}) in services/recommendation/server.go…

### log_source
- **journal (journalctl -u hotel@recommendation)** `hotel-recommendation:log:journal` [obs/metrics.go:88]: Application log: zerolog console to stdout, captured by journald (systemd unit hotel@recommendation).
  - format: zerolog console writer: timestamp RFC3339, no color, Caller, field svc=recommendation; every log line counted in app_log_messages_total; note: stderr also goes to journal; stdout/stderr are both captured by systemd journal (no StandardOutput= override in the unit); records: startup sequence …

### setting
- **HOTEL_CONFIG** `hotel-recommendation:setting:config-path` [obs/lifecycle.go:65]: Env: path of the service config file.
  - name: HOTEL_CONFIG; note: from systemd unit hotel@.service Environment=HOTEL_CONFIG=/etc/hotel/config.json; what: path of the config JSON; obs.ConfigPath() falls back to config.json in the working directory (/opt/hotel/current per unit)
- **LOG_LEVEL / GC** `hotel-recommendation:setting:tune-env` [tune/setting.go:96]: Tune env vars (log level, GC percent) from /etc/hotel/recommendation.env.
  - name: LOG_LEVEL / GC; note: read by tune.Init() in main.go:20; defaults: log level info (empty value maps to ERROR level per switch), GC percent 100; live value in /etc/hotel/recommendation.env is unreadable (root-only env file, access refused); what: tune env: global zerolog level + runtime.GCPerce…
- **METRICS_PORT / TLS / JAEGER_SAMPLE_RATIO** `hotel-recommendation:setting:metrics-tls-jaeger` [obs/metrics.go:92]: Env: metrics port (9085), optional gRPC TLS, jaeger sample ratio.
  - name: METRICS_PORT / TLS / JAEGER_SAMPLE_RATIO; note: METRICS_PORT: live 9085 verified via ss on vps2; no listener when unset (obs.Init:92). TLS: optional; when set to true/1 it loads x509/server_cert.pem + x509/server_key.pem from CWD and serves gRPC over TLS (unverified whether set in the live env…
- **config.json Recommend* keys** `hotel-recommendation:setting:recommend-keys` [cmd/recommendation/main.go:37]: Config keys: RecommendPort, RecommendIP, RecommendMongoAddress.
  - name: RecommendPort / RecommendIP / RecommendMongoAddress; note: values live in /etc/hotel/config.json (root-only 0640; repo config.json is the docker-compose default: RecommendPort=8085, RecommendMongoAddress=mongodb-recommendation:27017 — the production values are unverified beyond the live ports)…

### table
- **recommendation-db.recommendation** `hotel-recommendation:table:recommendation` [cmd/recommendation/db.go:76]: Only collection: 80 test hotels (hotelId/lat/lon/rate/price), seeded at startup, read once into memory.
  - columns: ["hotelId", "lat", "lon", "rate", "price"]; functions: ["SeedOnce (write) inserts 80 test hotels when empty in cmd/recommendation/db.go:77", "loadRecommendations (read) in services/recommendation/server.go:114 — Find(bson.D{}) at startup into in-memory map keyed by hotelId", "GetRecommendat…

## Dependencies
### library
- **github.com/hailocab/go-geoindex** `hotel-recommendation:dep:geoindex` [go.mod:9]: Geo distance computation for 'dis' recommendation mode.
  - answers: depends; declared_version: v0.0.0-20160127134810; role: geoindex.Distance for the dis (distance) scoring in GetRecommendations, server.go:100
- **github.com/hashicorp/consul/api** `hotel-recommendation:dep:consul-api` [go.mod:10]: Consul API client for service registration.
  - answers: depends; declared_version: v1.26.1 (consul API; consul core replaced to v1.15.7 in go.mod); role: HTTP agent API for register/deregister via registry.Client
- **github.com/prometheus/client_golang** `hotel-recommendation:dep:prometheus-client` [go.mod:14]: Prometheus client (metrics + /metrics endpoint).
  - answers: depends; declared_version: v1.17.0; role: promauto metrics + /metrics HTTP listener on METRICS_PORT (9085 live)
- **github.com/rs/zerolog** `hotel-recommendation:dep:zerolog` [go.mod:15]: Logging library (stdout, console format).
  - answers: depends; declared_version: v1.31.0; role: structured logging to stdout (zerolog.ConsoleWriter in obs.Init), global level from LOG_LEVEL
- **github.com/uber/jaeger-client-go** `hotel-recommendation:dep:jaeger-client` [go.mod:16]: Jaeger client (tracer + UDP reporter).
  - answers: depends; declared_version: v2.30.0+incompatible; role: jaeger client: probabilistic sampler + UDP reporter (mon:6831)
- **go.mongodb.org/mongo-driver** `hotel-recommendation:dep:mongo-driver` [go.mod:17]: MongoDB driver (startup read + seed only).
  - answers: depends; declared_version: v1.12.2; role: mongo client: connect, SeedOnce insert, Find at startup; command latency monitor in obs.ClientOptions
- **google.golang.org/grpc** `hotel-recommendation:dep:grpc` [go.mod:19]: gRPC framework (server, health, keepalive).
  - answers: depends; declared_version: v1.56.3; role: gRPC server + health service (grpc.health.v1), keepalive params
- **grpc-ecosystem/grpc-opentracing** `hotel-recommendation:dep:grpc-opentracing` [go.mod:8]: OpenTracing gRPC interceptor (jaeger spans).
  - answers: depends; declared_version: v0.0.0-20180507213350; role: otgrpc.OpenTracingServerInterceptor: server span per gRPC call

# Service hotel reservation (Level 2)

gRPC booking/availability service (leaf: mongo + memcached + consul + jaeger only)

- code_folder: cmd/reservation; config: /etc/hotel/config.json (ReservePort, ReserveIP, ReserveMongoAddress, ReserveMemcAddress, consulAddress, jaegerAddress), /etc/hotel/reservation.env (LOG_LEVEL, GC, MEMC_TIMEOUT, METRICS_PORT, optional TLS/JAEGER_SAMPLE_RATIO — values unverified, root-only); deplo…

## Entry points
### backend_route
- **Reservation/CheckAvailability** `hotel-reservation:route:Reservation/CheckAvailability` [services/reservation/server.go:224]: gRPC RPC that checks which of a list of hotels still have rooms; uses GetMulti on memcached for capacity + per-day counts, mongo Find for misses, concurrent goroutines.
  - method: CheckAvailability; full_method: /reservation.Reservation/CheckAvailability; handler: Server.CheckAvailability; protocol: gRPC; only_caller: hotel frontend /hotels (frontend searchHandler, server.go:270); note: Read-only: never writes to the reservation collection. GetMulti on hotelId_cap key…
  - passes through: Server, obs.ServerInterceptor + otgrpc
  - uses: memcached reserve (read), Memcached reserve (call), MongoDB reservation (call), reservation-db.number (read), reservation-db.reservation (read)
- **Reservation/MakeReservation** `hotel-reservation:route:Reservation/MakeReservation` [services/reservation/server.go:93]: gRPC RPC that books a reservation for one hotel over a date range; per-day memcached-then-mongo count check, then InsertOne per day.
  - method: MakeReservation; full_method: /reservation.Reservation/MakeReservation; handler: Server.MakeReservation; protocol: gRPC; only_caller: hotel frontend /reservation (frontend reservationHandler, server.go:688); note: Only uses req.HotelId[0]; checks count+RoomNumber <= hotel_cap per day, return…
  - passes through: Server, obs.ServerInterceptor + otgrpc
  - uses: memcached reserve (read), Memcached reserve (call), MongoDB reservation (call), reservation-db.number (read), reservation-db.reservation (write)
- **gRPC health** `hotel-reservation:route:health` [obs/lifecycle.go:19]: Standard grpc_health_v1 health service on port 8087, used by Consul's 5s health check.
  - protocol: gRPC; handler: google.golang.org/grpc/health via obs.ServeGRPC; port: 8087; note: Marks SERVING at startup, NOT_SERVING on SIGTERM before graceful stop (5s max).

## Components
### client
- **registry.Client** `hotel-reservation:comp:registry` [registry/registry.go:1]: Consul client: register/deregister the service (name srv-reservation) and drive health checks.
  - functions: Register (vps1:8500, name srv-reservation, ip, port), Deregister on shutdown; note: Used for service discovery; Consul also runs the 5s health check against the gRPC health endpoint.; source: services/reservation/server.go:78,84 + registry/registry.go
  - uses: Consul (call)

### middleware
- **obs.ServerInterceptor + otgrpc** `hotel-reservation:comp:ServerInterceptor` [obs/interceptors.go:40]: Shared gRPC unary interceptor chain: OpenTracing spans first, then metrics/panic-recovery/failure-logging.
  - covers: all gRPC methods; functions: grpc.ChainUnaryInterceptor(otgrpc.OpenTracingServerInterceptor(tracer), obs.ServerInterceptor); note: ServerInterceptor recovers panics, counts/times requests, logs failed ones (code + method). otgrpc adds OpenTracing/Jaeger spans per RPC.; source: services/reser…
  - uses: Jaeger (call)

### module
- **initializeDatabase** `hotel-reservation:comp:initializeDatabase` [cmd/reservation/db.go:26]: Builds the mongo client from ReserveMongoAddress and seeds reservation-db once (reservation + number collections) with test data.
  - functions: mongo.Connect (ReserveMongoAddress), client.Database("reservation-db"), SeedOnce on reservation (hotelId+inDate+outDate) and number (hotelId) collections; note: Runs at startup; seeds one reservation doc + 80 hotel room-count docs only when empty.; source: cmd/reservation/db.go:26-85
  - uses: reservation-db.number (write), reservation-db.reservation (write)

### service_class
- **Server** `hotel-reservation:comp:Server` [services/reservation/server.go:30]: gRPC server struct: consul registration, interceptor chain, optional TLS, graceful shutdown.
  - class: reservation.Server; role: gRPC server; registers in Consul, builds interceptor chain (otgrpc then obs.ServerInterceptor), optional TLS, serves on :Port, graceful shutdown on SIGTERM (obs.ServeGRPC).; source: services/reservation/server.go:30-85

## Resources
### cache
- **memcached reserve** `hotel-reservation:cache:reserve` [services/reservation/server.go:121]: Memcached (vps2:11213) cache for per-night booked counts and per-hotel capacity, cache-aside pattern.
  - cache: memcached-reserve vps2:11213 (memcached@reserve, 128 MB); key_patterns: ["<hotelId>_<inDate>_<outDate> = int booked-count for that night", "<hotelId>_cap = int hotel room capacity"]; functions: read+write: MakeReservation Get/Set server.go:122,158,175,189; read+write: CheckAvailability GetMul…

### external_api
- **Consul** `hotel-reservation:ext:consul` [cmd/reservation/main.go:61]: Consul agent for service registration/health (vps1:8500).
  - env_var: consulAddress (/etc/hotel/config.json); host: vps1:8500; port: 8500; protocol: http; note: Register/Deregister service srv-reservation; drives Consul health checks against gRPC :8087.; retries: n/a
- **Jaeger** `hotel-reservation:ext:jaeger` [cmd/reservation/main.go:54]: Jaeger agent (UDP 6831) for distributed tracing.
  - env_var: jaegerAddress (/etc/hotel/config.json); host: mon:6831; port: 6831/udp; protocol: thrift-compact udp (jaeger reporter); note: Spans from otgrpc server interceptor + manual spans in CheckAvailability.; sample_ratio: JAEGER_SAMPLE_RATIO env (value unverified)
- **Memcached reserve** `hotel-reservation:ext:memc` [cmd/reservation/main.go:41]: Memcached client to memcached-reserve (vps2:11213).
  - env_var: ReserveMemcAddress (/etc/hotel/config.json); host: vps2:11213; port: 11213; protocol: memcached text; note: Cache-aside for per-night counts and capacity.; timeout: MEMC_TIMEOUT env (default 2s) + MaxIdleConns 512
- **MongoDB reservation** `hotel-reservation:ext:mongo` [cmd/reservation/main.go:36]: MongoDB connection to mongod@reservation (vps3:27021) for reservation-db.
  - env_var: ReserveMongoAddress (/etc/hotel/config.json); host: vps3:27021; port: 27021; protocol: mongo wire; note: Reads reservation + number collections, writes reservation. Auth via connection URI (password masked in config).; timeout: none set (driver default)

### log_source
- **journald (hotel@reservation)** `hotel-reservation:log:journal` [obs/metrics.go:88]: zerolog stdout captured by journald; read with journalctl -u hotel@reservation.
  - format: zerolog console (RFC3339 timestamp, caller, svc=reservation), stdout -> journald; command: journalctl -u hotel@reservation; records: startup, config read, DB/memc init, consul register, per-request failures (code+method via interceptor), business panics, trace-level cache hit/miss lines (onl…

### setting
- **/etc/hotel/config.json** `hotel-reservation:setting:config.json` [cmd/reservation/main.go:23]: Main config file (HOTEL_CONFIG) supplying Reserve* keys, consul and jaeger addresses.
  - keys_used: ["ReservePort (8087)", "ReserveIP (bind address, may be empty)", "ReserveMongoAddress (vps3:27021, auth URI)", "ReserveMemcAddress (vps2:11213)", "consulAddress (vps1:8500)", "jaegerAddress (mon:6831)"]; note: Read by cmd/reservation/main.go as map[string]string. File is root-only (0640 r…
- **/etc/hotel/reservation.env** `hotel-reservation:setting:reservation.env` [tune/setting.go:1]: Per-service env file (LOG_LEVEL, GC, MEMC_TIMEOUT, METRICS_PORT, optional TLS/JAEGER_SAMPLE_RATIO).
  - env_vars: ["HOTEL_CONFIG=/etc/hotel/config.json", "LOG_LEVEL (default info)", "GC (default 100)", "MEMC_TIMEOUT (default 2s)", "METRICS_PORT (9087; no listener if unset)", "JAEGER_SAMPLE_RATIO (value unverified)", "TLS env (may enable TLS; unverified)"]; note: EnvironmentFile /etc/hotel/reservation.…

### table
- **reservation-db.number** `hotel-reservation:table:number` [services/reservation/server.go:425]: Collection with per-hotel room capacity (numberOfRoom); read to compare against booked counts.
  - database: reservation-db; mongo_instance: mongod@reservation vps3:27021; columns: ["hotelId", "numberOfRoom"]; indexes: ["{hotelId:1} (created by SeedOnce)"]; functions: seed: cmd/reservation/db.go:74 (SeedOnce, 80 hotel room counts); read: MakeReservation numCollection.FindOne server.go:168, CheckA…
- **reservation-db.reservation** `hotel-reservation:table:reservation` [services/reservation/server.go:417]: Collection holding one reservation document per night; read on availability checks, written on booking.
  - database: reservation-db; mongo_instance: mongod@reservation vps3:27021; columns: ["hotelId", "customerName", "inDate", "outDate", "number"]; indexes: ["{hotelId:1,inDate:1,outDate:1} (created by SeedOnce)"]; functions: seed: cmd/reservation/db.go:69 (SeedOnce); read: MakeReservation resCollection.F…

## Dependencies
### library
- **go.mongodb.org/mongo-driver** `hotel-reservation:dep:mongo-driver` [go.mod:17]: MongoDB driver.
  - declared: v1.12.2 (go.mod); note: Connects to reservation-db on vps3:27021; event.CommandMonitor in obs adds mongo_op_duration_seconds metrics.
- **gomemcache** `hotel-reservation:dep:gomemcache` [go.mod:6]: Memcached client (bradfitz/gomemcache).
  - functions: NewMemCClient2 (client from ReserveMemcAddress, split on comma), GetMemCTimeout (MEMC_TIMEOUT env, default 2s), MaxIdleConns 512, panic early if servers list invalid
- **google.golang.org/grpc** `hotel-reservation:dep:grpc` [go.mod:19]: gRPC framework for the server.
  - declared: v1.56.3 (go.mod); note: Serves gRPC on :8087; keepalive server params 120s, PermitWithoutStream. No client conns in this service.
- **google/uuid** `hotel-reservation:dep:uuid` [go.mod:7]: UUID for Consul registration id.
  - declared: v1.4.0 (go.mod); note: uuid.New() in Server.Run for the Consul registration ID.
- **grpc-ecosystem/grpc-opentracing** `hotel-reservation:dep:grpc-opentracing` [go.mod:8]: OpenTracing gRPC interceptor for tracing.
  - declared: v0.0.0-20180507213350-8e809c8a8645 (go.mod); note: otgrpc.OpenTracingServerInterceptor wraps every gRPC method with an OpenTracing span (feeds Jaeger).
- **hashicorp/consul/api** `hotel-reservation:dep:consul-api` [go.mod:10]: Consul API client.
  - declared: v1.26.1 (go.mod; replace hashicorp/consul v1.15.7); note: registry.Client registers srv-reservation on vps1:8500 with TTL health check.
- **opentracing/opentracing-go** `hotel-reservation:dep:opentracing` [go.mod:13]: OpenTracing API.
  - declared: v1.2.0 (go.mod); note: opentracing-go global tracer set in Server.Run; manual spans in CheckAvailability.
- **prometheus/client_golang** `hotel-reservation:dep:prometheus` [go.mod:14]: Prometheus client for the /metrics endpoint.
  - declared: v1.17.0 (go.mod); note: obs.Init serves /metrics on METRICS_PORT (9087); promauto registers grpc/http/cache/mongo/business metrics. Business counter: hotel_business_events_total{service=reservation, event=make_reservation, result=booked|no_rooms}.
- **rs/zerolog** `hotel-reservation:dep:zerolog` [go.mod:15]: Structured logging to stdout (journald).
  - declared: v1.31.0 (go.mod); note: zerolog ConsoleWriter to stdout (RFC3339, NoColor), with svc tag and level hook counting app_log_messages_total. LOG_LEVEL controls global level.
- **uber/jaeger-client-go** `hotel-reservation:dep:jaeger-client` [go.mod:16]: Jaeger client (OpenTracing implementation).
  - declared: v2.30.0+incompatible (go.mod); note: tracing.Init (tracing/tracer.go) builds a jaeger reporter to jaegerAddress (6831/udp).

# Service hotel review (Level 2)

gRPC service returning hotel reviews (Review/GetReviews); cache-aside via memcached vps2:11214, source of truth review-db.reviews on vps3:27023; seeded with 6 test reviews at startup; read-only at runtime.

- code_folder: cmd/review; config: /etc/hotel/config.json, /etc/hotel/review.env; deploy_path: /opt/hotel/current/bin/review (systemd unit hotel@review on vps2); entry_point: no (gRPC only); grpc_port: 8088; language: Go (gRPC); last_change: commit 4f6a50a (snapshot 2026-11-26); logs: ["journalctl -u …

## Entry points
### backend_route
- **Review/GetReviews** `hotel-review:route:Review/GetReviews` [services/review/proto/review.proto:8]: Only business route: returns all reviews for one hotel (cache-aside via memcached, source of truth review-db on vps3:27023).
  - answers: starts; method: gRPC unary; path: /review.Review/GetReviews; request: hotelId (string); response: Result{repeated ReviewComm{reviewId, hotelId, name, rating, description, images{url,default}}}; handler: (*Server).GetReviews in services/review/server.go:111; evidence: services/review/proto/r…
  - passes through: review.Server, obs.ServerInterceptor + otgrpc
  - uses: memcached review cache (vps2:11214) (write), review-db.reviews (read)
- **gRPC health** `hotel-review:route:health` [obs/lifecycle.go:19]: Standard gRPC health service registered by shared obs.ServeGRPC; used by consul's 5s gRPC service check.
  - answers: starts; method: gRPC; path: /grpc.health.v1.Health/Check; handler: grpc health server set SERVING by obs.ServeGRPC (obs/lifecycle.go:19-22); evidence: obs/lifecycle.go:19-22; consul check GRPC ip:8088 interval 5s (registry/registry.go:90-94); live series observed in Prometheus (method=/grpc…

## Components
### client
- **registry.Client (consul)** `hotel-review:comp:registry` [registry/registry.go:26]: Consul agent client: registers srv-review (id=uuid, gRPC health check every 5s) and deregisters on shutdown.
  - class: registry.Client; evidence: registry/registry.go:77-104; used at services/review/server.go:83,89; behavior: Register(name='srv-review', ip from ReviewIP config or auto-detected first non-loopback IPv4, port 8088) with AgentServiceCheck{GRPC ip:port, Interval 5s, Timeout 2s, DeregisterCriticalS…
  - uses: consul agent (vps1:8500) (call)

### middleware
- **obs.ServerInterceptor + otgrpc** `hotel-review:comp:interceptor` [obs/interceptors.go:40]: Shared unary interceptor chain: otgrpc tracing first, then obs.ServerInterceptor (in-flight gauge, panic recovery, per-method request/duration metrics, error log on non-OK).
  - covers: all gRPC entry points (Review/GetReviews, health); evidence: obs/interceptors.go:40-61; chain set in obs/lifecycle.go:52-54 via obs.ServerOptions called at services/review/server.go:67; behavior: recovers panics -> app_panics_total + Internal status; counts grpc_server_requests_total{method,…
  - uses: jaeger agent (mon:6831/udp) (publish)

### service_class
- **review.Server** `hotel-review:comp:ReviewServer` [services/review/server.go:38]: The gRPC server struct: consul registration, listen, GetReviews cache-aside logic; holds mongo + memcached clients.
  - class: review.Server; evidence: services/review/server.go:38-177; fields: Tracer, Port (8088 from ReviewPort), IpAddr (ReviewIP key absent in config -> empty -> registry auto-detects first non-loopback IP), MongoClient (review-db), Registry (consul), MemcClient (gomemcache), uuid; flows: Run() (serv…
  - uses: memcached review cache (vps2:11214) (call), review-db mongod (vps3:27023) (call), review-db.reviews (write)

## Resources
### cache
- **memcached review cache (vps2:11214)** `hotel-review:cache:review` [services/review/server.go:120]: Memcached cache-aside store of review lists, keyed by raw hotelId with no TTL; source memcached@review on vps2:11214 (64 MB).
  - answers: stores; evidence: services/review/server.go:120 (Get), :163 (Set); obs.CacheResult at :121; functions: Get: (*Server).GetReviews in services/review/server.go:120 (key = raw hotelId, e.g. '1'); Set: services/review/server.go:163 after mongo fill (Value = json array of ReviewComm, error ignor…

### config_file
- **/etc/hotel/config.json (review keys)** `hotel-review:cfg:config.json` [cmd/review/main.go:26]: Main config file (path from $HOTEL_CONFIG) providing mongo URI, memcached address, port, consul and jaeger addresses.
  - answers: settings; evidence: cmd/review/main.go:26 (obs.ConfigPath), :36-56 (key reads); live keys verified on vps2 (sudo grep): ReviewPort=8088, ReviewMemcAddress=vps2:11214, ReviewMongoAddress=review:[masked]@vps3:27023/?authSource=admin, consulAddress=vps1:8500, jaegerAddress=mon:6831; keys_used:…

### external_api
- **consul agent (vps1:8500)** `hotel-review:api:consul` [cmd/review/main.go:73]: Consul registration endpoint for service discovery.
  - answers: calls; evidence: cmd/review/main.go:61,73; registry/registry.go:77-104; live config key consulAddress=vps1:8500; host: vps1:8500 (10.97.0.126); protocol: HTTP (consul agent API); target_service: consul; uses: register srv-review at start (with gRPC health check 5s), deregister on stop; addr…
- **jaeger agent (mon:6831/udp)** `hotel-review:api:jaeger` [cmd/review/main.go:66]: Jaeger span reporting endpoint (UDP thrift).
  - answers: calls; evidence: cmd/review/main.go:60,66 (tracing.Init); spans at services/review/server.go:118 (memcached_get_review), :127 (mongo_review); otgrpc wraps all handlers; host: mon:6831/udp (10.97.0.215); protocol: UDP (jaeger thrift reporter); target_service: jaeger; uses: span reporting; pr…
- **memcached review cache (vps2:11214)** `hotel-review:api:memcached` [services/review/server.go:120]: Memcached instance for review lists; Get at request start, Set after cache-miss fill.
  - answers: calls; evidence: services/review/server.go:120,163; client built in cmd/review/main.go:49 via tune.NewMemCClient2; live config key ReviewMemcAddress=vps2:11214; host: vps2:11214 (10.97.0.232); protocol: memcached text protocol (gomemcache); target_service: memcached (x4); timeout: MEMC_TIME…
- **review-db mongod (vps3:27023)** `hotel-review:api:mongo` [cmd/review/db.go:88]: MongoDB review-db on vps3:27023; the service's source of truth for reviews.
  - answers: calls; evidence: cmd/review/db.go:84,88 (uri + mongo.Connect); live config key ReviewMongoAddress on vps2: review:[masked]@vps3:27023/?authSource=admin; host: vps3:27023 (10.97.0.164); protocol: mongo wire protocol; target_service: mongodb (x8); uses: startup seed via obs.SeedOnce (cmd/revi…

### log_source
- **journal (hotel@review)** `hotel-review:log:journal` [obs/metrics.go:88]: All service logs: zerolog stdout captured by journald under unit hotel@review.
  - answers: logs; command: journalctl -u hotel@review; custom: custom (zerolog ConsoleWriter set up in obs.Init, obs/metrics.go:88-89); format: zerolog console format on stdout: RFC3339 timestamp, caller, svc=review field, NoColor; captured by journald under unit hotel@review (User=hotel, no stdout red…

### setting
- **tune env vars (LOG_LEVEL, GC, MEMC_TIMEOUT, JAEGER_SAMPLE_RATIO) + METRICS_PORT + TLS** `hotel-review:setting:env` [tune/setting.go:15]: Env-driven tuning: zerolog level, GC percent, memcached timeout, jaeger sample ratio, metrics port, optional TLS.
  - answers: settings; evidence: tune/setting.go:15-20,32-62; tracing/tracer.go:14,19-25; tls/options.go (optional TLS); obs/metrics.go:92 (METRICS_PORT); env: LOG_LEVEL (default info; ERROR when unset/empty), GC (default 100), MEMC_TIMEOUT (default 2s), JAEGER_SAMPLE_RATIO (default 0.01, clamped to 1.0…

### table
- **review-db.reviews** `hotel-review:table:review-db.reviews` [cmd/review/db.go:94]: Mongo collection on review-db (mongod@review vps3:27023): all guest reviews per hotel; seeded with 6 test docs at startup, read on every cache miss.
  - answers: stores; columns: ["reviewId", "hotelId", "name", "rating", "description", "images{url, default}"]; evidence: cmd/review/db.go:11-18 (Review struct), :94-99 (seed); services/review/server.go:133-142 (read); functions: seed: obs.SeedOnce in cmd/review/db.go:95 (startup, only when collection e…

## Dependencies
### framework
- **google.golang.org/grpc** `hotel-review:dep:grpc` [go.mod:19]: gRPC server framework (also keepalive package).
  - answers: depends; declared_version: v1.56.3; evidence: go.mod:19; services/review/server.go:27 (keepalive at :28); running_version: unverified (built from this go.mod)

### library
- **github.com/bradfitz/gomemcache** `hotel-review:dep:gomemcache` [go.mod:6]: Memcache client; talks to vps2:11214.
  - answers: depends; declared_version: v0.0.0-20230905024940-24af94b03874; evidence: go.mod:6; services/review/server.go:32 (import); tune/setting.go:80-94 (client built); running_version: unverified (built from this go.mod); note: talks to vps2:11214 via text protocol (timeout from MEMC_TIMEOUT, defau…
- **github.com/hashicorp/consul/api** `hotel-review:dep:consul-api` [go.mod:10]: Consul agent client for service registration (used by registry package).
  - answers: depends; declared_version: v1.26.1; evidence: go.mod:10; registry/registry.go:8 (import); running_version: unverified (built from this go.mod); note: consul => consul v1.15.7 replace at go.mod:68; used by registry package for service registration
- **github.com/prometheus/client_golang** `hotel-review:dep:prometheus-client` [go.mod:14]: Prometheus client; /metrics listener on METRICS_PORT (9088 in deployment).
  - answers: depends; declared_version: v1.17.0; evidence: go.mod:14; obs/metrics.go:13-15 (import); running_version: unverified (built from this go.mod); note: /metrics listener on METRICS_PORT (9088 in deployment)
- **github.com/rs/zerolog** `hotel-review:dep:zerolog` [go.mod:15]: Structured logging to stdout (console writer), level from LOG_LEVEL env.
  - answers: depends; declared_version: v1.31.0; evidence: go.mod:15; cmd/review/main.go:16, db.go:7, server.go:18 (import); obs.Init obs/metrics.go:89; running_version: unverified (built from this go.mod); note: structured logging to stdout (console writer), level from LOG_LEVEL env
- **github.com/uber/jaeger-client-go** `hotel-review:dep:jaeger-client` [go.mod:16]: Jaeger tracer; spans reported to mon:6831/udp.
  - answers: depends; declared_version: v2.30.0+incompatible; evidence: go.mod:16; tracing/tracer.go:10 (import); tracing.Init called at cmd/review/main.go:66; running_version: unverified (built from this go.mod); note: jaeger tracer; spans to mon:6831/udp (grpc-opentracing interceptor wraps all handler…
- **go.mongodb.org/mongo-driver** `hotel-review:dep:mongo-driver` [go.mod:17]: MongoDB driver; talks to vps3:27023 (review-db).
  - answers: depends; declared_version: v1.12.2; evidence: go.mod:17; cmd/review/db.go:8 (import); services/review/server.go:8-9; running_version: unverified (built from this go.mod); note: talks to vps3:27023 (review-db) via wire protocol

# Service hotel search (Level 2)

gRPC aggregator: Search/Nearby = geo.Nearby (hotel ids near lat/lon) then rate.GetRates for those ids; returns hotelIds. No storage of its own.

- code_folder: cmd/search, services/search; config: /etc/hotel/config.json (repo config.json is the docker default; live file root-only, keys SearchPort/SearchIP/KnativeDomainName/consulAddress/jaegerAddress verified in code cmd/search/main.go); entry_point: no (gRPC only); grpc_port: 8082; language: …

## Entry points
### backend_route
- **Search/Nearby** `hotel-search:route:Search/Nearby` [services/search/server.go:128]: The only business route: find hotels near lat/lon with valid rates for in/out dates
  - handler: SearchServer.Nearby in services/search/server.go:128; request: NearbyRequest{lat, lon, inDate, outDate} (search.proto); response: SearchResult{hotelIds []string}
  - passes through: SearchServer, obs (shared)
  - uses: hotel geo gRPC (vps2:8083) (call), hotel rate gRPC (vps2:8084) (call)
- **health** `hotel-search:route:health` [obs/lifecycle.go:19]: gRPC health service registered on port 8082 by shared obs.ServeGRPC; used by Consul's check.
  - handler: grpc_health_v1 (obs.ServeGRPC, obs/lifecycle.go:19); used_by: consul gRPC health check every 5s

## Components
### client
- **geo client** `hotel-search:comp:geo-client` [services/search/server.go:95]: gRPC client to hotel geo: resolves nearby hotel ids by lat/lon.
  - client: geo.GeoClient via consul:// srv-geo; init: initGeoClient(services/search/server.go:95); lazy dial through dialer.Dial with otgrpc + round_robin balancer (WithBalancer when KnativeDns empty); method: Nearby(lat, lon) -> HotelIds
- **rate client** `hotel-search:comp:rate-client` [services/search/server.go:104]: gRPC client to hotel rate: gets rate plans for a set of hotels and dates.
  - client: rate.RateClient via consul:// srv-rate; init: initRateClient(services/search/server.go:104); method: GetRates(HotelIds, InDate, OutDate) -> RatePlans
- **registry client** `hotel-search:comp:registry` [registry/registry.go:77]: Consul agent client: registers srv-search with gRPC health check (5s/2s), deregisters on shutdown.
  - behavior: NewClient(addr) wraps consul.DefaultConfig; Register(name,id,ip,port): if ip empty falls back to first non-loopback IP (DSB_GRPC_NETWORK CIDR picks among several); check = GRPC ip:port interval 5s timeout 2s, DeregisterCriticalServiceAfter 30m. Deregister on SIGTERM.; class: registry.Clien…
  - uses: consul agent (vps1:8500) (call)

### middleware
- **obs (shared)** `hotel-search:comp:obs` [obs/interceptors.go:40]: Shared package: interceptors, health, graceful shutdown, metrics.
  - behavior: ServerInterceptor: in-flight gauge, panic recovery, per-method request count + duration histogram, error log on non-OK (method + code). Chain: otgrpc tracing first, then obs. obs also provides ServeGRPC/health, ClientInterceptor, metrics endpoint. No per-service code change.
  - uses: jaeger agent (mon:6831/udp) (publish)
  - writes to: journal

### service_class
- **SearchServer** `hotel-search:comp:SearchServer` [services/search/server.go:28]: gRPC server struct: consul registration, listen, geo + rate client holders, Nearby handler.
  - class: search.Server; behavior: Run(): uuid, keepalive 120s (PermitWithoutStream), optional TLS (tls.GetServerOpt), registers srv-search in consul, inits geo + rate clients, then obs.ServeGRPC with deregister hook; graceful stop 5s on SIGTERM

## Resources
### config_file
- **config.json** `hotel-search:setting:config` [cmd/search/main.go:24]: Main config file: port, IP, knative DNS, consul + jaeger addresses.
  - keys_used_by_search: SearchPort (8082), SearchIP, KnativeDomainName (empty -> round_robin consul resolver; non-empty -> knative DNS), consulAddress, jaegerAddress; path: /etc/hotel/config.json (live, root-only; values unverified) / repo config.json is the docker-compose default; read_by: cmd/search/…

### external_api
- **consul agent (vps1:8500)** `hotel-search:api:consul` [cmd/search/main.go:54]: Consul registration endpoint for service discovery.
  - answers: calls; host: vps1:8500 (10.97.0.126); protocol: HTTP (consul agent API); target_service: consul; uses: register srv-search at start (gRPC health check 5s/2s, deregister after 30m critical), deregister on SIGTERM; also consul:// resolution for geo/rate clients; address from consulAddress in …
- **hotel geo gRPC (vps2:8083)** `hotel-search:api:geo` [services/search/server.go:135]: gRPC call to hotel geo: nearby hotel ids by lat/lon.
  - answers: calls; host: vps2:8083 (10.97.0.232), consul service srv-geo; protocol: gRPC; target_service: hotel geo; timeout: no explicit deadline in search; grpc keepalive 120s; default sample ratio 0.01 tracing; uses: Nearby(lat, lon) -> HotelIds, first call in Search/Nearby; evidence: services/searc…
- **hotel rate gRPC (vps2:8084)** `hotel-search:api:rate` [services/search/server.go:148]: gRPC call to hotel rate: rate plans for hotels + dates.
  - answers: calls; host: vps2:8084 (10.97.0.232), consul service srv-rate; protocol: gRPC; target_service: hotel rate; timeout: no explicit deadline in search; grpc keepalive 120s; uses: GetRates(HotelIds, InDate, OutDate) -> RatePlans, second call in Search/Nearby; evidence: services/search/server.go:…
- **jaeger agent (mon:6831/udp)** `hotel-search:api:jaeger` [tracing/tracer.go:18]: Jaeger agent reporter for distributed tracing.
  - answers: calls; host: mon:6831/udp (10.97.0.215); protocol: UDP (thrift, jaeger agent reporter); target_service: jaeger; uses: spans for server + client interceptors; probabilistic sampler default 0.01 (JAEGER_SAMPLE_RATIO), buffer flush 1s; address from jaegerAddress in /etc/hotel/config.json (live…

### log_source
- **journal** `hotel-search:log:journal` [obs/metrics.go:88]: journald log via zerolog to stdout; default info level.
  - format: zerolog ConsoleWriter to stdout (RFC3339, no color), captured by journald; level: default info (LOG_LEVEL unset); trace shows per-hotel detail in Nearby; error logs request failures via obs.ServerInterceptor (method + code); path: journalctl -u hotel@search; what: startup, config read, consu…

### setting
- **search.env** `hotel-search:setting:env` [tune/setting.go:32]: Per-service env file: LOG_LEVEL, GC, METRICS_PORT, TLS, JAEGER_SAMPLE_RATIO.
  - env_file: /etc/hotel/search.env (EnvironmentFile=/etc/hotel/%i.env; file not read - secret-like, values unverified); keys: LOG_LEVEL (tune: default info when unset; trace enables the log.Trace lines in Nearby), GC (debug.SetGCPercent, default 100), METRICS_PORT (obs, 9082; no metrics listener when u…

## Dependencies
### framework
- **grpc** `hotel-search:dep:grpc` [go.mod:19]: gRPC framework (server, keepalive, health, dialer).
  - declared: v1.56.3; running: built from this repo (unverified exact)

### library
- **consul-api** `hotel-search:dep:consul-api` [go.mod:10]: Consul API client (register/deregister + lookup).
  - declared: api v1.26.1 (replace hashicorp/consul v1.15.7); running: built from this repo (unverified exact)
- **grpc-consul-resolver** `hotel-search:dep:consul-resolver` [go.mod:11]: gRPC consul:// resolver for geo/rate client discovery.
  - declared: v1.5.3; running: built from this repo (unverified exact)
- **opentracing/jaeger** `hotel-search:dep:tracing` [go.mod:13]: OpenTracing + Jaeger client (client/server span interceptors).
  - declared: opentracing-go v1.2.0, uber/jaeger-client-go v2.30.0, grpc-opentracing v0.0.0-20180507; running: built from this repo (unverified exact)
- **prometheus client** `hotel-search:dep:prometheus` [go.mod:14]: Prometheus client (metrics on :9082/metrics).
  - declared: v1.17.0; running: built from this repo (unverified exact)
- **zerolog** `hotel-search:dep:zerolog` [go.mod:15]: Structured logging.
  - declared: v1.31.0; running: built from this repo (unverified exact)

# Service hotel user (Level 2)

gRPC login/credential check: frontend sends username+password, returns bool correct. Backed by user-db.user loaded into memory at startup.

- code_folder: cmd/user, services/user; deploy_path: /opt/hotel/current/bin/user (systemd unit hotel@user on vps2); entry_point: no (gRPC only); grpc_port: 8086; metrics_port: 9086; language: Go (gRPC); runs_on: vps2; config: /etc/hotel/config.json, /etc/hotel/user.env, /etc/systemd/system/hotel@.serv…

## Entry points
### backend_route
- **User/CheckUser** `hotel-user:route:User/CheckUser` [services/user/server.go:90]: gRPC RPC: verifies username+password, returns {correct: bool}.
  - method: POST /user.User/CheckUser; handler: Server.CheckUser (services/user/server.go:90); request: {username, password}; response: {correct: bool}; logic: sha256(request.password) then exact-match against in-memory map s.users[username]; returns false if username unknown. No per-request DB access.;…
  - passes through: user.Server, obs.ServerInterceptor
- **grpc health** `hotel-user:route:health` [obs/lifecycle.go:19]: Standard gRPC health service (obs.ServeGRPC); consul 5s GRPC check.
  - method: POST /grpc.health.v1.Health/Check; handler: health.NewServer (obs/lifecycle.go ServeGRPC); serving_status: set to SERVING on start; shut down on SIGTERM before deregister; consul_check: GRPC every 5s, timeout 2s, deregister after 30m (registry/registry.go:90)
  - passes through: obs.ServerInterceptor

## Components
### client
- **registry.Client** `hotel-user:comp:registry-Client` [registry/registry.go:13]: Consul client: registers srv-user (GRPC check 5s) and deregisters on stop.
  - file: registry/registry.go:13; role: register/srv-user with GRPC 5s check; deregister on stop; used_by: Server.Run / Shutdown
  - uses: Consul agent (8500) (call)

### middleware
- **obs.ServerInterceptor** `hotel-user:comp:obs-ServerInterceptor` [obs/interceptors.go:40]: Shared gRPC interceptor: metrics + panic recovery + failure logging.
  - coverage: covers all gRPC entry points (CheckUser, health); file: obs/interceptors.go:40; role: recovers panics, counts/times requests (grpc_server_requests_total, grpc_server_request_duration_seconds, requests_in_flight), logs failed requests
  - uses: Jaeger agent (6831/udp) (call)

### service_class
- **user.Server** `hotel-user:comp:Server` [services/user/server.go:27]: The gRPC server: runs Run(), CheckUser, loadUsers; holds in-memory user map.
  - class: Server; file: services/user/server.go:27; role: gRPC server: loads users into memory, registers srv-user in consul, serves CheckUser + health, graceful stop on SIGTERM
  - uses: Consul agent (8500) (call), MongoDB user (27022) (call), user-db.user (write)

## Resources
### config_file
- **config.json** `hotel-user:cfg:config.json` [cmd/user/main.go:24]: Main JSON config ($HOTEL_CONFIG=/etc/hotel/config.json); supplies UserPort/UserIP/UserMongoAddress/consul/jaeger.
  - keys: UserPort, UserIP, UserMongoAddress, consulAddress, jaegerAddress; path: /etc/hotel/config.json; note: shared config; values unverified (root:hotel 640, no access). Per code: UserPort=8086, UserMongoAddress points to vps3:27022 (user-db)
- **user.env** `hotel-user:cfg:user.env` [/etc/systemd/system/hotel@.service]: Per-service env file (EnvironmentFile=/etc/hotel/%i.env); sets LOG_LEVEL/GC/METRICS_PORT etc.
  - env_vars: LOG_LEVEL, GC, MEMC_TIMEOUT, METRICS_PORT, JAEGER_SAMPLE_RATIO, TLS (per user.env, 80 bytes); note: values unverified (secret file, no access); path: /etc/hotel/user.env (EnvironmentFile in hotel@.service)

### external_api
- **Consul agent (8500)** `hotel-user:api:consul` [registry/registry.go:77]: Consul agent: service registration for srv-user.
  - commands: agent service register/deregister; host: 127.0.0.1:8500 (consul on vps1, per config consulAddress); target_service: consul
- **Jaeger agent (6831/udp)** `hotel-user:api:jaeger` [tracing/tracer.go]: Jaeger agent — trace spans over UDP (address from config jaegerAddress).
  - commands: udp spans; host: config key jaegerAddress (value unverified; jaeger runs on mon:6831/udp); target_service: jaeger
- **MongoDB user (27022)** `hotel-user:api:mongo-user` [cmd/user/db.go:39]: MongoDB user-db on vps3:27022 — only touched at startup (seed + load).
  - commands: insert (seed), count, create index, find at startup; host: vps3:27022; target_service: mongodb (x8) — user instance; usage: startup connect + seed (cmd/user/db.go); startup full Find (server.go:109)

### log_source
- **journald hotel@user** `hotel-user:log:journal` [obs/metrics.go:88]: All logs via zerolog -> stdout -> journald (unit hotel@user).
  - command: journalctl -u hotel@user; format: zerolog console (RFC3339 timestamp, svc=user, caller) to stdout -> journald; level: LOG_LEVEL from /etc/hotel/user.env (default info per tune/setting.go); records: startup config/db/consul/jaeger init; request failures via obs.ServerInterceptor (method+code…

### setting
- **GC** `hotel-user:setting:GC` [tune/setting.go:22]: Go GC percent (default 100).
  - default: 100; location: tune/setting.go:22 setGCPercent; env GC; effect: runtime debug.SetGCPercent
- **JAEGER_SAMPLE_RATIO** `hotel-user:setting:JAEGER_SAMPLE_RATIO` [tracing/tracer.go:19]: Jaeger sampling ratio (default 0.01).
  - default: 0.01; location: tracing/tracer.go:19; env JAEGER_SAMPLE_RATIO; effect: jaeger span sampling ratio
- **LOG_LEVEL** `hotel-user:setting:LOG_LEVEL` [tune/setting.go:32]: zerolog level (ERROR/WARNING/INFO/TRACE/DEBUG); default info.
  - default: info; location: tune/setting.go:32 setLogLevel; env LOG_LEVEL (user.env); effect: zerolog global level; obs levelHook counts messages at/above this level
- **METRICS_PORT** `hotel-user:setting:METRICS_PORT` [obs/metrics.go:92]: Prometheus /metrics listener port (9086 in prod).
  - default: none (no metrics listener); location: obs/metrics.go:92; env METRICS_PORT (user.env; =9086 per L1/prometheus target); effect: starts /metrics HTTP listener on the port
- **TLS** `hotel-user:setting:TLS` [tls/options.go:56]: Optional gRPC TLS (may be off in prod).
  - default: off; location: tls/options.go:56 checkTLS; env TLS; effect: adds grpc TLS ServerOption if enabled

### table
- **user-db.user** `hotel-user:table:user-db.user` [cmd/user/db.go:49]: MongoDB collection holding test user credentials (username, sha256 password); loaded into memory at startup.
  - fields: username, password (sha256 hex); host: vps3:27022; index: username (ascending, created by SeedOnce); reads: loadUsers (services/user/server.go:109) at startup only; writes: initializeDatabase + obs.SeedOnce (cmd/user/db.go:19, obs/seed.go:15) — inserts 501 Cornell_0..500 docs when collection…

## Dependencies
### library
- **github.com/grpc-ecosystem/grpc-opentracing** `hotel-user:dep:grpc-opentracing` [go.mod:8]: otgrpc.OpenTracingServerInterceptor — injects tracing into every RPC.
  - declared: v0.0.0-20180507213350; role: grpc-opentracing server interceptor (tracing first in chain); running: unverified
- **github.com/hashicorp/consul/api** `hotel-user:dep:consul-api` [go.mod:10]: Consul client API (registry.Client).
  - declared: v1.26.1; role: consul agent service register/deregister; running: unverified
- **github.com/opentracing/opentracing-go** `hotel-user:dep:opentracing` [go.mod:13]: OpenTracing interface (used by otgrpc).
  - declared: v1.2.0; role: opentracing abstraction (otgrpc interceptor); running: unverified
- **github.com/prometheus/client_golang** `hotel-user:dep:prometheus` [go.mod:14]: Prometheus client (obs metrics).
  - declared: v1.17.0; role: prometheus metrics client (/metrics on METRICS_PORT); running: unverified
- **github.com/rs/zerolog** `hotel-user:dep:zerolog` [go.mod:15]: zerolog — all log output.
  - declared: v1.31.0; role: structured logging (zerolog -> stdout/journald); running: unverified
- **github.com/uber/jaeger-client-go** `hotel-user:dep:jaeger` [go.mod:16]: Jaeger client (tracing.Init).
  - declared: v2.30.0+incompatible; role: jaeger tracer (spans -> agent UDP); running: unverified
- **go.mongodb.org/mongo-driver** `hotel-user:dep:mongo-driver` [go.mod:17]: MongoDB driver — the only data-store access (startup seed + load).
  - declared: v1.12.2; role: MongoDB driver (user-db connect/seed/find); running: unverified
- **google.golang.org/grpc** `hotel-user:dep:grpc` [go.mod:19]: gRPC framework (server, keepalive, health).
  - declared: v1.56.3; role: gRPC server framework; running: unverified

# Service memcached (x4) (Level 2)

- code_folder: none (third-party); deploy_path: /usr/bin/memcached + /etc/memcached-<name>.conf + systemd template memcached@.service on vps2; entry_point: yes (4 TCP listeners 0.0.0.0:11211-11214); language: C (memcached); logs: ["journalctl -u memcached@rate (and profile/reserve/review)"]; note: 4 i…

## Entry points
### listener
- **memcached profile listener (:11212)** `memcached:listener:11212` [/etc/memcached-profile.conf]: TCP :11212 on 0.0.0.0 — profile cache
  - bind: 0.0.0.0 (all interfaces); client: hotel profile; config: /etc/memcached-profile.conf; unit: memcached@profile
- **memcached rate listener (:11211)** `memcached:listener:11211` [/etc/memcached-rate.conf]: TCP :11211 on 0.0.0.0 — rate cache
  - bind: 0.0.0.0 (all interfaces); client: hotel rate; config: /etc/memcached-rate.conf; unit: memcached@rate
- **memcached reserve listener (:11213)** `memcached:listener:11213` [/etc/memcached-reserve.conf]: TCP :11213 on 0.0.0.0 — reservation cache
  - bind: 0.0.0.0 (all interfaces); client: hotel reservation; config: /etc/memcached-reserve.conf; unit: memcached@reserve
- **memcached review listener (:11214)** `memcached:listener:11214` [/etc/memcached-review.conf]: TCP :11214 on 0.0.0.0 — review cache
  - bind: 0.0.0.0 (all interfaces); client: hotel review; config: /etc/memcached-review.conf; unit: memcached@review

## Resources
### config_file
- **memcached config files** `memcached:res:config` [/etc/memcached-rate.conf]: Four one-flag-per-line files, one per instance
  - files: ["/etc/memcached-rate.conf (-p 11211)", "/etc/memcached-profile.conf (-p 11212)", "/etc/memcached-reserve.conf (-p 11213)", "/etc/memcached-review.conf (-p 11214)"]; note: no includes; template unit parses with grep -v '^#' | tr '\n' ' ' and execs memcached; unit: memcached@.service ExecStart…

### log_source
- **journald (memcached@*.service)** `memcached:log:journal` [/etc/systemd/system/memcached@.service]: journalctl -u memcached@<name>: startup lines only (no -v flags), default logging
  - command: journalctl -u memcached@rate / -u memcached@profile / -u memcached@reserve / -u memcached@review; custom: default; format: memcached startup/status lines to stderr (pid, listening addr, version); no per-request logging exists in memcached; no -v/-vv flags set, so no stats dumps either; what…

### setting
- **binary protocol disabled (non-default)** `memcached:set:no-binary` [/etc/memcached-rate.conf]: -U 0 on all 4 instances
  - default: binary protocol enabled on the same port; file: all four /etc/memcached-*.conf (-U 0); meaning: text (ASCII) protocol only
- **bind 0.0.0.0 (non-default)** `memcached:set:bind-any` [/etc/memcached-rate.conf]: -l 0.0.0.0 on all 4 instances; default would be localhost-only
  - default: 127.0.0.1; file: all four /etc/memcached-*.conf (-l 0.0.0.0); meaning: all caches are reachable from any interface (used by vps2 services; no auth layer in memcached itself)
- **memory size (non-default on 3 of 4)** `memcached:set:memory` [/etc/memcached-rate.conf]: -m 128 for rate/profile/reserve, -m 64 for review
  - default: 64 MB; file: -m 128 in rate/profile/reserve confs; -m 64 in review conf; meaning: review cache has half the memory of the others
- **process settings (t/c/u)** `memcached:set:process` [/etc/memcached-rate.conf]: -t 2 threads, -c 1024 conns (default), -u memcache user, no -d (foreground under systemd)
  - default: default: 0 (let memcached decide); 1024 connections is the built-in default; user default is the package default (nobody); file: all four /etc/memcached-*.conf; meaning: foreground under systemd, no pid file, no unix socket

# Service mongodb (x8) (Level 2)

- code_folder: none (third-party); deploy_path: /usr/bin/mongod + /etc/mongod-<name>.conf (managed copies from /etc/hotel-infra/mongod via infra-sync) + systemd template mongod@.service on vps3; entry_point: yes (8 TCP listeners 0.0.0.0:27017-27024); language: C++ (MongoDB); version: 8.0.38; logs: ["j…

## Entry points
### listener
- **mongod attractions listener (:27024)** `mongodb:listener:27024` [/etc/mongod-attractions.conf]: MongoDB 8.0.38 on :27024, bind 0.0.0.0 — attractions db
  - bind: 0.0.0.0 (all interfaces); dbPath: /var/lib/mongodb-attractions; config: /etc/mongod-attractions.conf; unit: mongod@attractions; auth: enabled; wt_cache: 100M
- **mongod geo listener (:27017)** `mongodb:listener:27017` [/etc/mongod-geo.conf]: MongoDB 8.0.38 on :27017, bind 0.0.0.0 — geo db
  - bind: 0.0.0.0 (all interfaces); dbPath: /var/lib/mongodb-geo; config: /etc/mongod-geo.conf; unit: mongod@geo; auth: enabled; wt_cache: 100M
- **mongod profile listener (:27018)** `mongodb:listener:27018` [/etc/mongod-profile.conf]: MongoDB 8.0.38 on :27018, bind 0.0.0.0 — profile db
  - bind: 0.0.0.0 (all interfaces); dbPath: /var/lib/mongodb-profile; config: /etc/mongod-profile.conf; unit: mongod@profile; auth: enabled; wt_cache: 100M
- **mongod rate listener (:27019)** `mongodb:listener:27019` [/etc/mongod-rate.conf]: MongoDB 8.0.38 on :27019, bind 0.0.0.0 — rate db
  - bind: 0.0.0.0 (all interfaces); dbPath: /var/lib/mongodb-rate; config: /etc/mongod-rate.conf; unit: mongod@rate; auth: enabled; wt_cache: 100M
- **mongod recommendation listener (:27020)** `mongodb:listener:27020` [/etc/mongod-recommendation.conf]: MongoDB 8.0.38 on :27020, bind 0.0.0.0 — recommendation db
  - bind: 0.0.0.0 (all interfaces); dbPath: /var/lib/mongodb-recommendation; config: /etc/mongod-recommendation.conf; unit: mongod@recommendation; auth: enabled; wt_cache: 100M
- **mongod reservation listener (:27021)** `mongodb:listener:27021` [/etc/mongod-reservation.conf]: MongoDB 8.0.38 on :27021, bind 0.0.0.0 — reservation db (largest, 24M)
  - bind: 0.0.0.0 (all interfaces); dbPath: /var/lib/mongodb-reservation; config: /etc/mongod-reservation.conf; unit: mongod@reservation; auth: enabled; wt_cache: 100M
- **mongod review listener (:27023)** `mongodb:listener:27023` [/etc/mongod-review.conf]: MongoDB 8.0.38 on :27023, bind 0.0.0.0 — review db
  - bind: 0.0.0.0 (all interfaces); dbPath: /var/lib/mongodb-review; config: /etc/mongod-review.conf; unit: mongod@review; auth: enabled; wt_cache: 100M
- **mongod user listener (:27022)** `mongodb:listener:27022` [/etc/mongod-user.conf]: MongoDB 8.0.38 on :27022, bind 0.0.0.0 — user db
  - bind: 0.0.0.0 (all interfaces); dbPath: /var/lib/mongodb-user; config: /etc/mongod-user.conf; unit: mongod@user; auth: enabled; wt_cache: 100M

## Resources
### config_file
- **deployed mongod configs (/etc/mongod-<name>.conf)** `mongodb:config:deployed` [/etc/mongod-geo.conf]: 8 per-instance mongod configs, synced from /etc/hotel-infra/mongod/ by the infra-sync job; no includes
  - files: /etc/mongod-{geo,profile,rate,recommendation,reservation,user,review,attractions}.conf; source_dir: /etc/hotel-infra/mongod/; sync: infra-sync job every 10 min copies changed conf to /etc/mongod-<name>.conf and restarts mongod@<name>; no_includes: true; uniform: all 8 identical except dbPath …

### data_dir
- **dbPath data dirs (/var/lib/mongodb-<name>)** `mongodb:data:dbpath` [/etc/mongod-geo.conf]: 8 WiredTiger data dirs, one per instance; reservation is largest (~24M), others ~500K
  - pattern: /var/lib/mongodb-<name>; engine: WiredTiger (cache_size 100M each); largest: reservation (~24M); typical: ~500K; journal: each dir has journal/ + diagnostic.data/

# Service nginx exporter (Level 2)

Prometheus exporter (v1.5.3) scraping nginx stub_status on vps1 loopback :8080; serves nginx_* metrics on :9113, scraped by prometheus job nginx.

- code_folder: none (third-party); config: /etc/systemd/system/nginx_exporter.service (all flags in one ExecStart line; no drop-in dirs, no separate config file); deploy_path: /usr/local/bin/nginx-prometheus-exporter (goreleaser build, installed 2026-12-02), systemd unit nginx_exporter on vps1; entry_…

## Entry points
### listener
- **metrics listener :9113** `nginx-exporter:listener:9113` [/etc/systemd/system/nginx_exporter.service (vps1)]: Prometheus metrics endpoint, --web.listen-address=:9113.
  - bind: 0.0.0.0:9113 (all interfaces; verified via ss); path: /metrics; scraped_by: prometheus job nginx (target vps1:9113, health=up)
  - passes through: stub_status scrape client

## Components
### client
- **stub_status scrape client** `nginx-exporter:comp:stub-status-scrape` [/etc/systemd/system/nginx_exporter.service (vps1)]: HTTP client fetching nginx stub_status page and parsing it into Prometheus metrics.
  - flags: --nginx.scrape-uri=http://127.0.0.1:8080/nginx_status; target: nginx loopback stub_status (127.0.0.1:8080/nginx_status); what_it_produces: nginx_http_requests_total, nginx_connections_active/idle/reading/writing, and stub_status gauges

## Resources
### config_file
- **systemd unit nginx_exporter.service** `nginx-exporter:config:unit` [/etc/systemd/system/nginx_exporter.service (vps1)]: Full effective config: custom unit with all flags inline; no drop-in directories exist.
  - includes: none (single file; no include mechanism, no EnvironmentFile); path: /etc/systemd/system/nginx_exporter.service; sets: User=nginx_exporter; ExecStart with both flags; Restart=on-failure; After=nginx.service

### log_source
- **journald unit log** `nginx-exporter:log:journal` [/etc/systemd/system/nginx_exporter.service (vps1)]: stdout of the exporter captured by journald under unit nginx_exporter.
  - command: journalctl -u nginx_exporter; format: journald plain text (exporter stdout); what: startup line with flags, scrape errors when nginx stub_status is unreachable; silent on success (typical prometheus exporter behavior); when: default (no logging flags in unit; --log.* flags not set, so expor…

### setting
- **nginx.scrape-uri** `nginx-exporter:setting:scrape-uri` [/etc/systemd/system/nginx_exporter.service (vps1); default verified in exporter.go v1.5.3]: URL of the nginx stub_status page to scrape; only non-default flag in effect.
  - default: http://127.0.0.1:8080/stub_status (verified in exporter.go v1.5.3); set_in: ExecStart, /etc/systemd/system/nginx_exporter.service; value: http://127.0.0.1:8080/nginx_status — non-default path (nginx_status, not stub_status); matches the location name in sites-enabled/hotel
- **web.listen-address** `nginx-exporter:setting:listen-address` [/etc/systemd/system/nginx_exporter.service (vps1); default verified in exporter.go v1.5.3]: Metrics listen address :9113; explicitly set in unit, value matches the 1.5.3 default.
  - default: :9113 (kingpinflag.AddFlags default in exporter.go v1.5.3); set_in: ExecStart, /etc/systemd/system/nginx_exporter.service; value: :9113 — equals the program default; explicit but non-changing

## Dependencies
### library
- **nginx-prometheus-exporter 1.5.3** `nginx-exporter:dep:nginx-prometheus-exporter` [/usr/local/bin/nginx-prometheus-exporter (vps1, --version output)]: The exporter binary itself, single dependency (self-contained Go release binary).
  - build_date: 2026-08-14; go_version: go1.26.6; revision: 9956da7073198e272ff915c5e06c360290c50b6b; running_version: 1.5.3; source: goreleaser release binary at /usr/local/bin/nginx-prometheus-exporter (14.6 MB, installed 2026-12-02); version: 1.5.3 (branch main)

# Service node exporter (Level 2)

Third-party host metrics exporter (node_exporter 1.7.0) on all 4 hosts, :9100; scraped by prometheus job 'node'.

- code_folder: none (third-party); config: /etc/default/prometheus-node-exporter (ARGS: --collector.systemd --collector.systemd.enable-restarts-metrics --collector.processes); unit /usr/lib/systemd/system/prometheus-node-exporter.service (stock, no drop-ins); deploy_path: prometheus-node-exporter on a…

## Entry points
### listener
- **metrics listener :9100** `node-exporter:listener:9100` [/usr/lib/systemd/system/prometheus-node-exporter.service]: HTTP :9100 /metrics on all 4 hosts; node_exporter default listen address, verified live with ss.
  - hosts: ["mon", "vps1", "vps2", "vps3"]; path: /metrics (default --web.telemetry-path); port: 9100; bind: *:9100 (verified via ss on all 4 hosts); served_by: node_exporter HTTP server (stock, no --web.* flags)

## Resources
### config_file
- **env file /etc/default/prometheus-node-exporter** `node-exporter:config:env` [/etc/default/prometheus-node-exporter]: Full effective flags for the exporter: systemd collector + restarts-metrics + processes collector.
  - includes: none; path: /etc/default/prometheus-node-exporter; value: ARGS="--collector.systemd --collector.systemd.enable-restarts-metrics --collector.processes" (identical on all 4 hosts)
- **systemd unit prometheus-node-exporter** `node-exporter:config:unit` [/usr/lib/systemd/system/prometheus-node-exporter.service]: Stock Ubuntu package unit (identical on all 4 hosts); runs binary as user prometheus with $ARGS from env file.
  - includes: none; no drop-ins (systemctl cat shows only this file); path: /usr/lib/systemd/system/prometheus-node-exporter.service; user: prometheus; notes: ExecStart=/usr/bin/prometheus-node-exporter $ARGS; EnvironmentFile=/etc/default/prometheus-node-exporter; Restart=on-failure

### log_source
- **journald unit log** `node-exporter:log:journal` [/usr/lib/systemd/system/prometheus-node-exporter.service]: stdout/stderr to journald at promslog defaults (info, logfmt); only notable entries on collector failures.
  - command: journalctl -u prometheus-node-exporter; format: logfmt (promslog default); level: info (default; no --log.* flags set); what: startup line (version), collector registration, scrape/collector errors; silent at steady state; default_or_custom: default (stock unit, no log flags)

### setting
- **processes collector enabled (non-default)** `node-exporter:setting:processes` [/etc/default/prometheus-node-exporter]: Process-level metrics (num procs, CPU per process) — disabled by default in 1.7.0, explicitly enabled here.
  - default_in_1.7.0: disabled (verified: binary --help on vps1, version 1.7.0-1ubuntu0.3); set_by: /etc/default/prometheus-node-exporter (all 4 hosts); name: --collector.processes
- **systemd restarts metrics enabled** `node-exporter:setting:restarts` [/etc/default/prometheus-node-exporter]: Adds systemd_service_restart_total / unit restart counts to the (default-on) systemd collector.
  - default_in_1.7.0: off (flag only shown as available; --collector.systemd itself is enabled by default); set_by: /etc/default/prometheus-node-exporter (all 4 hosts); name: --collector.systemd.enable-restarts-metrics

## Dependencies
### library
- **prometheus/node_exporter 1.7.0** `node-exporter:dep:node_exporter` [/usr/bin/prometheus-node-exporter]: Go binary from the Ubuntu 24.04 package; version 1.7.0 revision 1.7.0-1ubuntu0.3.
  - binary: /usr/bin/prometheus-node-exporter; package: Ubuntu node_exporter 1.7.0-1ubuntu0.3 (verified via --version on vps1; identical package on all 4 hosts); declared_version: 1.7.0; running_version: 1.7.0; mismatch: no

# Service vpsmon (Level 2)

VPS Monitor (v0.1.0): memory agent, React dashboard + MCP server on 127.0.0.1:8080; reads all 4 VPSes via read-only SSH (Jev-gated), queries prometheus, LLM=Qwen3.8-27B via OpenRouter; state in /var/lib/vpsmon (sqlite + git repo copy); alertmanager webhooks it at /api/alertmanager; no metrics of its own.

- access_mode: read_only; code_folder: none (third-party); config: /etc/vpsmon/config.yaml (single file, no includes; master.key = encryption key, not config); config_dir: /etc/vpsmon (config.yaml + master.key only); data_dir: /var/lib/vpsmon (vpsmon.db sqlite, repo/ git copy of /srv/hotel, secrets.en…

## Entry points
### backend_route
- **/mcp (MCP server endpoint)** `vpsmon:route:/mcp` [/opt/vpsmon/venv/lib/python3.12/site-packages/vpsmon/main.py:98]: MCP server endpoint exposing vpsmon tools (graph, ssh_read, prometheus query, suggestions) over HTTP.
  - auth: token auth; notes: ASGI middleware in main.py routes /mcp* to the MCP server; MCP is how external agents (e.g. this Memory Agent) call vpsmon tools
- **POST /api/alertmanager (alert webhook intake)** `vpsmon:route:/api/alertmanager` [/opt/vpsmon/venv/lib/python3.12/site-packages/vpsmon/api/monitor_routes.py:122]: Webhook endpoint meant to receive alertmanager alerts (token-authorized) and trigger investigations; currently untriggered because alertmanager runs unconfigured (no routes/receivers loaded)
  - handler: api/monitor_routes.py:122; method: POST; note: intake.token_ok(authorization header); token generated via /api/alertmanager/token, encrypted in secrets.enc; path: /api/alertmanager; triggered_by: NONE in practice: alertmanager runs with zero flags (no config loaded, no receivers), so no ale…

### frontend_page
- **/ (React dashboard)** `vpsmon:route:/` [/opt/vpsmon/venv/lib/python3.12/site-packages/vpsmon/main.py:78]: Embedded React dashboard: setup wizard, graph browser, investigations, log suggestions.
  - component: React SPA served from site-packages vpsmon/static; /assets mounted as StaticFiles (main.py:78); url: /

### listener
- **vpsmon dashboard/MCP listener (127.0.0.1:8080)** `vpsmon:listener:8080` [/etc/vpsmon/config.yaml]: HTTP dashboard + MCP server, loopback-only.
  - bind: 127.0.0.1 only (loopback); live: verified with ss -tlnp on mon: 127.0.0.1:8080 LISTEN; purpose: dashboard + MCP server (per unit Description); set_by: /etc/vpsmon/config.yaml server.host/server.port

## Resources
### config_file
- **/etc/vpsmon/config.yaml** `vpsmon:config:config.yaml`: Full effective config (no include mechanism): vps list, llm, jev, limits, prometheus_url, repo, ssh, agent, monitor, server blocks.
  - includes: none - single file; /etc/vpsmon also holds master.key (encryption key for secrets.enc, not config); path: /etc/vpsmon/config.yaml

### database
- **vpsmon.db (SQLite state)** `vpsmon:db:vpsmon.db`: SQLite state DB: graph, summaries, investigations, users, suggestions.
  - contents: knowledge graph, summaries, investigations, log suggestions, users/auth (verified in api/routes.py + db.py); path: /var/lib/vpsmon/vpsmon.db

### file_store
- **repo copy (git)** `vpsmon:data:repo`: Local git copy of the monitored codebase (/srv/hotel) + suggestion patches dir.
  - contents: git clone of the repo under monitoring (codebase_path /srv/hotel on vps1), snapshots per commit; patches/ holds unapplied suggestion patches; memory/ holds summary files (empty at check time - summaries live in DB); path: /var/lib/vpsmon/repo (git copy of /srv/hotel)
- **secrets.enc (encrypted secrets store)** `vpsmon:file:secrets.enc`: Encrypted store for all secrets (LLM/JEV API keys, SSH keys, alertmanager token); key in /etc/vpsmon/master.key.
  - contents: encrypted secrets: llm_api_key, jev_token, ssh keys, alertmanager token (per config comment: secrets NOT in config.yaml); path: /var/lib/vpsmon/secrets.enc; key: master.key in /etc/vpsmon (masked)

### log_source
- **journald (stdout/stderr)** `vpsmon:log:journal`: Default logging: basicConfig INFO + uvicorn info to journald; no log file configured (default).
  - format: plain text '%(asctime)s %(levelname)s %(name)s: %(message)s'; note: no log file, no rotation - stdout/stderr only; path: journalctl -u vpsmon

### setting
- **jev (command safety gate)** `vpsmon:setting:jev`: Jev model checks each server command for read-only/harmfulness with explicit thresholds.
  - file: /etc/vpsmon/config.yaml (jev block); name: jev.enabled/url/model/thresholds; note: Jev safety API gates ssh_read/write commands; api.typesafe.ai model jev-latest; check_all_reads false, max_attempts 3
- **llm (model + OpenRouter)** `vpsmon:setting:llm`: LLM config: Qwen3.8-27B via OpenRouter, no fallbacks; env LITELLM_LOCAL_MODEL_COST_MAP=True in unit.
  - file: /etc/vpsmon/config.yaml (llm block); name: llm.model/base_url/providers/allow_fallbacks; note: model openai/qwen/qwen3.8-27b via openrouter.ai; api key from secrets.enc (masked)

# Service nginx (Level 2)

- code_folder: none (third-party); deploy_path: apt: /etc/nginx, unit nginx.service + nginx_exporter.service on vps1; entry_point: yes (public entry on 10.97.0.126:80); kind_note: reverse proxy + static status; language: nginx/1.24.0 (Ubuntu); logs: ["/var/log/nginx/hotel_access.log (custom format 'ho…

## Entry points
### listener
- **loopback status listener 127.0.0.1:8080** `nginx:listener:127.0.0.1:8080` [/etc/nginx/sites-enabled/hotel:32]: Loopback-only vhost serving stub_status at /nginx_status for the nginx-prometheus-exporter; access_log off, no auth (loopback-only is the protection)
  - bind: 127.0.0.1:8080; verified_live: ss -tlnp shows 127.0.0.1:8080 (vps1); paths: {"/nginx_status": "stub_status (nginx built-in module, on)"}; access_log: off (explicit); scraped_by: nginx-prometheus-exporter --nginx.scrape-uri=http://127.0.0.1:8080/nginx_status (nginx_exporter.service); auth: none…
- **public listener 0.0.0.0:80 (default_server)** `nginx:listener:80` [/etc/nginx/sites-enabled/hotel:10]: Public HTTP entry on vps1; single hotel vhost (server_name _) proxies everything to hotel frontend, except /partner/ which is dead
  - bind: 0.0.0.0:80; default_server: true; server_name: _; verified_live: ss -tlnp shows 0.0.0.0:80 (vps1); access_log: /var/log/nginx/hotel_access.log (custom format hotel); error_log: /var/log/nginx/hotel_error.log warn; callers: ["hotel-traffic generator on mon (HOTEL_URL=http://vps1)", "blackbox ex…

## Components
### route_rule
- **location / (reverse proxy to frontend)** `nginx:route:/` [/etc/nginx/sites-enabled/hotel:20]: Catches all requests on :80 and proxies HTTP/1.1 keepalive to hotel frontend :5000
  - location: /; proxy_pass: http://hotel_frontend; proxy_http_version: 1.1; headers: {"Connection": "\"\" (keepalive)", "Host": "$host", "X-Forwarded-For": "$proxy_add_x_forwarded_for"}; timeouts: {"proxy_connect_timeout": "3s", "proxy_read_timeout": "30s", "proxy_send_timeout": "60s (default, not set)…
- **location /nginx_status (stub_status)** `nginx:route:/nginx_status` [/etc/nginx/sites-enabled/hotel:34]: stub_status on loopback :8080; feeds nginx-prometheus-exporter (job=nginx in Prometheus)
  - location: /nginx_status; directive: stub_status (built-in, on); consumed_by: nginx-prometheus-exporter :9113 (unit nginx_exporter); prometheus_job: nginx, instance vps1:9113, health=up (verified in prometheus targets)
- **location /partner/ (broken partner probe target)** `nginx:route:/partner/` [/etc/nginx/sites-enabled/hotel:15]: Proxies to 127.0.0.1:9300 on vps1 where nothing listens (verified via ss) -> expected 502; blackbox probe partner-availability targets this path
  - location: /partner/; proxy_pass: http://127.0.0.1:9300; proxy_connect_timeout: 2s; target_state: UNVERIFIED-BROKEN: ss on vps1 shows no listener on :9300 (traffic gen's :9300 runs on mon, not vps1); requests should fail with connection refused -> 502 (status code not observed); monitored_by: blackbo…

### upstream
- **upstream hotel_frontend (127.0.0.1:5000)** `nginx:upstream:hotel_frontend` [/etc/nginx/sites-enabled/hotel:4]: Single-server upstream to hotel frontend :5000 with keepalive 32
  - servers: ["127.0.0.1:5000"]; keepalive: 32; target: svc:hotel-frontend (proc:hotel-frontend, unit hotel@frontend on vps1); frontend_alive: verified: *:5000 listening on vps1

## Resources
### config_file
- **/etc/nginx/nginx.conf (main config)** `nginx:cfg:nginx.conf` [/etc/nginx/nginx.conf:1]: Ubuntu-default main config; all virtual hosts come from sites-enabled; effective config fully enumerated (no other active includes)
  - path: /etc/nginx/nginx.conf; version: nginx/1.24.0 (Ubuntu); includes: ["/etc/nginx/modules-enabled/*.conf (dir EMPTY - no dynamic modules enabled)", "/etc/nginx/mime.types", "/etc/nginx/conf.d/*.conf (dir EMPTY)", "/etc/nginx/sites-enabled/* (only file: hotel)"]; global_settings: {"user": "www-data…
- **/etc/nginx/sites-enabled/hotel (only enabled vhost)** `nginx:cfg:hotel` [/etc/nginx/sites-enabled/hotel:1]: Entire hotel vhost config: custom log format 'hotel', upstream, :80 proxy, /partner/ route, :8080 status vhost; no includes of its own
  - path: /etc/nginx/sites-enabled/hotel; content: ["log_format hotel: '$remote_addr [$time_iso8601] \"$request\" $status $body_bytes_sent rt=$request_time urt=$upstream_response_time us=$upstream_status ua=\"$http_user_agent\"'", "upstream hotel_frontend: 127.0.0.1:5000, keepalive 32", "server :80 defa…

### log_source
- **hotel access log (/var/log/nginx/hotel_access.log)** `nginx:log:hotel_access` [/etc/nginx/sites-enabled/hotel:1]: Custom 'hotel' format access log with request_time, upstream_response_time, upstream_status — non-default, the main edge log
  - custom_format: hotel; fields: ["$remote_addr", "$time_iso8601", "$request", "$status", "$body_bytes_sent", "rt=$request_time", "urt=$upstream_response_time", "us=$upstream_status", "$http_user_agent"]; format: custom 'hotel' (no $request_length, no $http_referer, no request_method/duration split bey…
- **hotel error log (/var/log/nginx/hotel_error.log, warn)** `nginx:log:hotel_error` [/etc/nginx/sites-enabled/hotel:12]: vhost error log at warn level (nginx default is error)
  - level: warn (non-default; default is error); log_source: /var/log/nginx/hotel_error.log; purpose: warn+ for the hotel :80 vhost only; global /var/log/nginx/error.log (error level) stays at 0 bytes because the only live server block overrides it; rotation: logrotate /etc/logrotate.d/nginx daily/14/co…

### setting
- **worker_processes auto** `nginx:set:worker_processes` [/etc/nginx/nginx.conf:5]: worker_processes auto (package default; vps1 has 2 CPUs)
  - directive: worker_processes auto;; effect: workers = CPU count (vps1 has 2) - reasonable, not a weak spot; non_default: false; set_in: /etc/nginx/nginx.conf

# Service alertmanager (Level 2)

Prometheus Alertmanager 0.26.0 on mon (port 9093). Runs with ZERO flags / NO config loaded (all defaults) -> Prometheus pushes alerts to it but NO notification routing/webhook occurs. The on-disk alertmanager.yml (vpsmon receiver) is not loaded, so the vpsmon alert intake is untriggered.

- code_folder: none (third-party); config_loaded: none - runs with ZERO flags (ARGS="" in /etc/default/prometheus-alertmanager, live cmdline = bare binary) -> full 0.26.0 defaults; config_not_loaded: /etc/prometheus/alertmanager.yml exists on disk (receiver vpsmon -> http://127.0.0.1:8080/api/alertman…

## Entry points
### listener
- **Cluster gossip listener :9094** `alertmanager:listener:9094`: HA cluster gossip port; open on 0.0.0.0 but no peers configured (standalone)
  - bind: 0.0.0.0:9094 (ss verified); default_flag: --cluster.listen-address (default, no override); peers: none configured
- **HTTP listener :9093** `alertmanager:listener:9093`: Web UI + REST API; Prometheus pushes alerts to it (v2 API); NO config loaded (all defaults) so no notification routing occurs
  - bind: 0.0.0.0:9093 (ss verified); callers: prometheus alerting only (pushes alerts to /api/v2/alerts); the on-disk alertmanager.yml would add a vpsmon webhook receiver, but that config is NOT loaded (zero flags), so no webhook traffic occurs; config_state: runs with ZERO flags (ARGS="" in /etc/defau…

## Resources
### config_file
- **Effective config: none (all defaults)** `alertmanager:config:active` [/etc/default/prometheus-alertmanager (mon)]: No config file loaded — systemd unit passes no flags (ARGS empty), so 0.26.0 built-in defaults apply
  - evidence: grep of /etc/default/prometheus-alertmanager -> ARGS=""; /proc/<pid>/cmdline -> only /usr/bin/prometheus-alertmanager; unit /usr/lib/systemd/system/prometheus-alertmanager.service has no override, no drop-in dir; consequence: default route: all alerts go to a built-in 'null' receiver — not…
- **Unused config /etc/prometheus/alertmanager.yml** `alertmanager:config:unused` [/etc/prometheus/alertmanager.yml (mon)]: On-disk config pointing at vpsmon webhook; present but never loaded by the running unit
  - route: receiver vpsmon; group_wait 30s; group_interval 5m; repeat_interval 4h; receiver: webhook url http://127.0.0.1:8080/api/alertmanager (vpsmon listens on 127.0.0.1:8080, ss verified), send_resolved true, authorization credentials_file [MASKED:secret]; templates_dir: /etc/prometheus/alertmanager…

### data_dir
- **State dir /var/lib/prometheus/alertmanager** `alertmanager:data:state`: nflog + silences state files (small, ~2.5 KB total)
  - contents: nflog (174 B), silences (2375 B), owned prometheus:prometheus, mtime Dec 3 10:07; note: process cwd not readable (Permission denied) so this being the LIVE storage path is inferred from ownership/mtime — unverified

### log_source
- **File log (dormant)** `alertmanager:log:file`: /var/log/prometheus/prometheus-alertmanager.log — logrotate configured but file does not exist (init.d-only path; systemd run uses journal)
  - path: /var/log/prometheus/prometheus-alertmanager.log (absent; /var/log/prometheus/ empty); rotation: /etc/logrotate.d/prometheus-alertmanager: weekly, rotate 10, copytruncate, compress, delaycompress, notifempty, missingok; custom: custom rotation file shipped by package; log file itself not in use…
- **Journal log** `alertmanager:log:journal`: systemd journal, unit prometheus-alertmanager (StandardOutput=journal)
  - path: journalctl -u prometheus-alertmanager; format: alertmanager Go logger lines (level=.. msg=..); custom: default

# Service blackbox exporter (Level 2)

Synthetic probe exporter on mon; prometheus job 'blackbox' drives /probe against the vps1 edge (5 probes)

- code_folder: none (third-party); deploy_path: systemd unit prometheus-blackbox-exporter.service on mon (/usr/bin/prometheus-blackbox-exporter, user prometheus, EnvironmentFile /etc/default/prometheus-blackbox-exporter); entry_point: yes (metrics + /probe :9115); language: Go; version: 0.24.0-2ubuntu…

## Entry points
### listener
- **listener :9115** `blackbox:listener:9115` [/usr/lib/systemd/system/prometheus-blackbox-exporter.service]: HTTP endpoint: /probe runs synthetic checks (module/target as query params), /metrics serves self metrics
  - port: 9115; bind: 0.0.0.0:9115 (verified via ss on mon); paths: ["/probe - driven by prometheus job 'blackbox' (file_sd /etc/prometheus/file_sd/probes.yml, relabel __address__ to localhost:9115)", "/metrics - scraped by prometheus job 'exporters'"]; user: prometheus

## Resources
### config_file
- **blackbox.yml (probe modules)** `blackbox:config:modules` [/etc/prometheus/blackbox.yml]: The complete config file; blackbox YAML has no include mechanism, so nothing else is loaded
  - path: /etc/prometheus/blackbox.yml; includes: none - blackbox exporter config format has no include directive; single file is the full effective config; modules: ["http_2xx", "tcp_connect"]; how_passed: ARGS=--config.file in /etc/default/prometheus-blackbox-exporter (systemd EnvironmentFile)
- **probes.yml (probe targets)** `blackbox:config:probes` [/etc/prometheus/file_sd/probes.yml]: file_sd target list owned by prometheus job 'blackbox'; lists the 5 probes blackbox performs
  - path: /etc/prometheus/file_sd/probes.yml; owner: prometheus job 'blackbox' (metrics_path /probe, relabel module/target + replacement localhost:9115) - not the blackbox binary itself; probes: [{"probe": "home", "target": "http://vps1/", "module": "http_2xx"}, {"probe": "search", "target": "http://vps…

### log_source
- **journald log** `blackbox:log:journal` [/usr/lib/systemd/system/prometheus-blackbox-exporter.service]: stdout captured by systemd (journald); no file logging, all defaults
  - command: journalctl -u prometheus-blackbox-exporter; format: Go log lines at default info level (no --log.level/--log.file flags in /etc/default/prometheus-blackbox-exporter); custom: default - package default unit, unmodified logging; records: startup/config errors, failed probe configuration, scra…

### setting
- **module http_2xx** `blackbox:module:http_2xx` [/etc/prometheus/blackbox.yml]: HTTP probe module: accept only status 200 and a non-empty body, 5s timeout
  - prober: http; timeout: 5s; valid_status_codes: [200]; fail_if_body_not_matches_regexp: [".+"]; file: /etc/prometheus/blackbox.yml
- **module tcp_connect** `blackbox:module:tcp_connect` [/etc/prometheus/blackbox.yml]: Plain TCP connect probe module, 3s timeout
  - prober: tcp; timeout: 3s; file: /etc/prometheus/blackbox.yml

## Dependencies
### extension
- **blackbox_exporter 0.24.0 (Ubuntu package)** `blackbox:dep:version`: Distro-packaged binary /usr/bin/prometheus-blackbox-exporter
  - version: 0.24.0-2ubuntu0.3 (branch debian/sid); build: go1.22.2, 2025-07-18; verified_via: /usr/bin/prometheus-blackbox-exporter --version on mon

# Service consul (Level 2)

- code_folder: none (third-party); deploy_path: /etc/consul.d (consul.hcl, consul.env); data dir /opt/consul; unit consul.service on vps1; entry_point: yes (registration+discovery, HTTP :8500, serf 8300/8301/8302, DNS 8600); language: Go (HashiCorp Consul); logs: ["journalctl -u consul"]; note: datace…

## Entry points
### listener
- **consul agent HTTP/DNS API (:8500)** `consul:listener:8500` [/etc/consul.d/consul.hcl (on vps1)]: Consul HTTP API + DNS, bound 0.0.0.0:8500; used by all hotel services for registration and discovery, and by consul CLI
  - binds: 0.0.0.0:8500 (HTTP/DNS API); evidence: ss -tlnp on vps1; file_that_sets: /etc/consul.d/consul.hcl client_addr=0.0.0.0
- **consul built-in Web UI (:8600)** `consul:listener:8600` [/etc/consul.d/consul.hcl (on vps1)]: Built-in Consul UI, enabled via ui_config; bound to 0.0.0.0 (client_addr), reachable on the private interface
  - binds: 0.0.0.0:8600; evidence: ss -tlnp on vps1; ui_config.enabled=true in consul.hcl
- **consul serf/server gossip (:8300-8302)** `consul:listener:8300` [/etc/consul.d/consul.hcl (on vps1)]: Internal gossip and raft transport on the private interface; single-node cluster (bootstrap_expect=1) so unused by peers
  - binds: 10.97.0.126:8300-8302 TCP/UDP (serf + server RPC); evidence: ss -tlnp on vps1; bind_addr from HCL

## Resources
### config_file
- **consul.hcl (main agent config)** `consul:cfg:consul.hcl` [/etc/consul.d/consul.hcl (on vps1)]: Single-node server: datacenter=hotel, bootstrap_expect=1, client_addr=0.0.0.0, UI enabled, log_level=INFO, prometheus_retention_time=60s, disable_hostname=true
  - includes: no include/include_dir lines; config-dir=/etc/consul.d/ loaded via -config-dir flag; consul.env (0 bytes) loaded as EnvironmentFile by consul.service; path: /etc/consul.d/consul.hcl (on vps1)

### data_dir
- **consul data dir (/opt/consul)** `consul:data:data_dir` [/etc/consul.d/consul.hcl (on vps1)]: Raft state, serf, checks and services KV state; set by data_dir in consul.hcl
  - contents: raft/ (snapshots+logs), serf/, checks/, services/ (KV + state), node-id, server_metadata.json, checkpoint-signature; path: /opt/consul

### log_source
- **consul agent log (journald)** `consul:log:journal` [/usr/lib/systemd/system/consul.service (on vps1)]: Agent logs go to journald at INFO level; read via journalctl -u consul
  - format: syslog/journald, level INFO (log_level=INFO in consul.hcl, which is also the built-in default); path: journalctl -u consul (on vps1); rotated_by: journald (system-wide, program-consul does not manage its own file)

### setting
- **agent topology settings** `consul:set:agent` [/etc/consul.d/consul.hcl (on vps1)]: Single-node raft server in datacenter 'hotel' (bootstrap_expect=1); no ACL or auto-encryption configured
  - set_in: /etc/consul.d/consul.hcl; values: datacenter=hotel, server=true, bootstrap_expect=1, data_dir=/opt/consul, log_level=INFO; bind_addr auto-detected private IPv4; no ACLs/auto_encrypt set
- **telemetry settings** `consul:set:telemetry` [/etc/consul.d/consul.hcl (on vps1)]: Telemetry block: 60s prometheus retention and hostname label disabled
  - set_in: /etc/consul.d/consul.hcl; values: prometheus_retention_time=60s, disable_hostname=true (drops the 'host' label from metrics)

# Service jaeger (Level 2)

- code_folder: none (third-party); deploy_path: /usr/local/bin/jaeger (OTel-collector-based binary) + /etc/jaeger/config.yaml, unit jaeger.service on mon, MemoryMax=400M; entry_point: yes (OTLP gRPC :4317, OTLP http :4318, query UI :16686, health :13133, prometheus metrics :8888); language: Go; versio…

## Entry points
### listener
- **Health check (13133)** `jaeger:listener:13133` [/etc/jaeger/config.yaml (mon)]: healthcheckv2 endpoint on 0.0.0.0:13133 (use_v2)
  - bound: 0.0.0.0:13133; set_by: config.yaml extensions.healthcheckv2.http.endpoint; use_v2: true
- **OTLP HTTP receiver (4318)** `jaeger:listener:4318` [/etc/jaeger/config.yaml (mon)]: OTLP HTTP on 0.0.0.0:4318; configured, unused by hotel services today
  - protocol: otlp http; bound: 0.0.0.0:4318; set_by: config.yaml receivers.otlp.protocols.http; usage: configured but unused by hotel services
- **OTLP gRPC receiver (4317)** `jaeger:listener:4317` [/etc/jaeger/config.yaml (mon)]: OTLP gRPC on 0.0.0.0:4317; configured, unused by hotel services today
  - protocol: otlp grpc; bound: 0.0.0.0:4317; set_by: config.yaml receivers.otlp.protocols.grpc; usage: configured but unused by hotel services (repo uses jaeger-client-go only)
- **Query UI/API (16686)** `jaeger:listener:16686` [/etc/jaeger/config.yaml (mon)]: Jaeger query HTTP API + UI on 0.0.0.0:16686, reads from in-memory backend
  - bound: 0.0.0.0:16686; set_by: config.yaml extensions.jaeger_query.http.endpoint; purpose: jaeger query HTTP API + UI
- **jaeger thrift UDP receiver (6831)** `jaeger:listener:6831/udp` [/etc/jaeger/config.yaml (mon)]: UDP 6831 thrift_compact receiver; the only ingestion path hotel services actually use (jaeger-client-go reporter, address mon:6831)
  - protocol: jaeger.thrift_compact (UDP, fire-and-forget); set_by: /etc/jaeger/config.yaml receivers.jaeger.protocols.thrift_compact; bound: 0.0.0.0:6831; bound_evidence: verified in config on mon

## Resources
### config_file
- **config.yaml** `jaeger:config:/etc/jaeger/config.yaml` [/etc/jaeger/config.yaml (mon)]: Single self-contained config; no includes; entire effective config (verified on mon)
  - includes: none (single self-contained file); path: /etc/jaeger/config.yaml; loaded_by: jaeger.service ExecStart --config; structure: otel-collector style: receivers otlp+jaeger, batch processor, jaeger_storage_exporter->mem backend, extensions jaeger_query+healthcheckv2, telemetry metrics basic on :…

### database
- **In-memory trace storage (mem)** `jaeger:db:memory` [/etc/jaeger/config.yaml (mon)]: Ephemeral in-memory backend, max 20000 traces; no persistence, no data dir on disk
  - capacity: max_traces 20000 (config.yaml extensions.jaeger_storage.backends.mem.memory); durability: none - all traces lost on restart or when evicted; weak_spot: MemoryMax=400M in jaeger.service + 20k cap under 15 RPS load from hotel-traffic

# Service prometheus (Level 2)

Central TSDB + scrape orchestrator (v2.45.3, mon, :9090): 12 jobs at 5s, 27 alert rules, pushes alerts to alertmanager :9093; retention 7d, lifecycle API on.

- code_folder: none (third-party); config_files: ["unit /usr/lib/systemd/system/prometheus.service (no drop-ins)", "EnvironmentFile /etc/default/prometheus: ARGS=--storage.tsdb.retention.time=7d --web.enable-lifecycle", "main config /etc/prometheus/prometheus.yml (12 scrape jobs, no include mechanism;…

## Entry points
### listener
- **prometheus HTTP listener :9090** `prometheus:listener:9090` [/etc/systemd/system/prometheus.service (default --web.listen-address *:9090)]: Prometheus web/API/metrics endpoint on 0.0.0.0:9090 (default address, no flags).
  - covers: HTTP API (/api/v1/*), web UI (/), /metrics self-metrics, /-/healthy /-/ready; no auth flags in effective config; port: 9090; verified: ss -tlnp on mon

## Resources
### config_file
- **/etc/default/prometheus (EnvironmentFile)** `prometheus:cfg:default` [/etc/default/prometheus]: EnvironmentFile: ARGS='--storage.tsdb.retention.time=7d --web.enable-lifecycle'.
  - file: /etc/default/prometheus; sets: ARGS with the two non-default flags: retention 7d, lifecycle API; verified byte content (single line, no other flags) and live process cmdline /proc/21940/cmdline
- **alerts.yml (recording/alert rules)** `prometheus:rules:alerts` [/etc/prometheus/rules/alerts.yml]: 27 alert rules in 9 groups covering hosts, systemd units, hotel app (error/latency/panics), probes, datastores and alertmanager delivery.
  - file: /etc/prometheus/rules/alerts.yml (loaded via rule_files: /etc/prometheus/rules/*.yml); groups: hosts (TargetDown, HostMemoryLow, OOMKillDetected, HostDiskFull, HostHighCPU, ClockSkew), units (ServiceDown, ServiceRestarting), app (HighErrorRate grpc+http, HighLatency grpc+http, ErrorLogBurst, P…
- **probes.yml (file_sd)** `prometheus:cfg:probes` [/etc/prometheus/file_sd/probes.yml]: 5 blackbox probe targets (3 http_2xx on vps1 edge, 1 consul tcp, 1 dead partner probe), fed to job blackbox.
  - file: /etc/prometheus/file_sd/probes.yml; probes: ["home http://vps1/ (http_2xx)", "search http://vps1/hotels?... (http_2xx)", "recommendations http://vps1/recommendations?... (http_2xx)", "consul vps1:8500 (tcp_connect)", "partner-availability http://vps1/partner/availability (http_2xx) - targets t…
- **prometheus.service unit** `prometheus:cfg:unit` [/usr/lib/systemd/system/prometheus.service]: systemd unit (stock Ubuntu 24.04): starts prometheus with $ARGS from /etc/default/prometheus, user prometheus.
  - file: /usr/lib/systemd/system/prometheus.service (stock, no drop-ins per systemctl show DropInPaths=); sets: User=prometheus, EnvironmentFile, ExecStart=/usr/bin/prometheus $ARGS, Restart=on-abnormal, hardened (NoNewPrivileges, ProtectSystem=full, etc.)
- **prometheus.yml** `prometheus:cfg:prometheus.yml` [/etc/prometheus/prometheus.yml]: Main config (mon): global 5s intervals, 12 scrape jobs, rule_files glob, alertmanager localhost:9093.
  - file: /etc/prometheus/prometheus.yml; includes: none - prometheus config format has no include mechanism; this single file is the full effective scrape config (verified: file list of /etc/prometheus); jobs: ["node", "hotel", "consul", "nginx", "memcached", "mongodb", "blackbox", "traffic", "jaeger",…

### data_dir
- **TSDB data dir** `prometheus:data:tsdb` [/var/lib/prometheus (mon)]: TSDB at /var/lib/prometheus/metrics2 (255M, WAL active); same dir also holds alertmanager and node-exporter state.
  - note: no --storage.tsdb.path flag in effective cmdline; subfolder origin unverified; du: metrics2 255M at 2026-12-03 11:31, wal 2 segments, queries.active present; path: /var/lib/prometheus (active TSDB in /var/lib/prometheus/metrics2); size: 255M metrics2 of 11G disk (41% used on mon)

### log_source
- **journald stdout** `prometheus:log:journal` [prometheus.service (mon)]: Logs to journald at built-in defaults (no log flags, no file) - standard for this Ubuntu package.
  - default_or_custom: default - no --log.level/--log.format flags in effective cmdline, stock unit, no log file configured; journald rotates per its journal settings; format: logfmt, level info (promslog defaults for this version); path_or_command: journalctl -u prometheus; records: scrape failures, co…

### setting
- **5s scrape/evaluation intervals** `prometheus:setting:intervals-5s` [/etc/prometheus/prometheus.yml]: Scrape and rule evaluation every 5s (default is 15s); drives the TargetDown for:1m alerts.
  - default: 15s for both; name: global.scrape_interval=5s, global.evaluation_interval=5s; where_set: /etc/prometheus/prometheus.yml (top of file)
- **retention 7d** `prometheus:setting:retention-7d` [/etc/default/prometheus]: TSDB retention 7 days (non-default), set via unit EnvironmentFile.
  - default: retention unset (keeps until disk full / 15d in some builds); 7d is non-default; name: --storage.tsdb.retention.time=7d; where_set: /etc/default/prometheus ARGS (unit EnvironmentFile); verified in live cmdline
- **web.enable-lifecycle** `prometheus:setting:web-lifecycle` [/etc/default/prometheus]: Lifecycle API enabled (reload/shutdown endpoints on :9090, unauthenticated).
  - default: off; name: --web.enable-lifecycle; where_set: /etc/default/prometheus ARGS; enables POST /-/reload and /-/shutdown on :9090 (no auth); where_set_note: verified in live cmdline /proc/21940/cmdline

# Service hotel report (Level 2)

oneshot report job (every 30 min) joining reservations with hotel profiles into a daily gzip CSV

- code_folder: cmd/report; deploy_path: /opt/hotel/current/bin/report (systemd unit hotel-report.service, Type=oneshot, User=hotel, OOMScoreAdjust=-500, drop-in batch.conf on vps2); entry_point: no (no listener; oneshot timer job); language: Go; trigger: hotel-report.timer OnCalendar=*:05,35 Persisten…

## Entry points
### scheduled_job
- **occupancy report run (oneshot)** `hotel-report:job:run` [cmd/report/main.go:76]: systemd timer fires hotel-report.service (Type=oneshot) every 30 min; builds one CSV.gz per day from reservations joined with hotel profiles
  - trigger: hotel-report.timer OnCalendar=*:05,35 Persistent=true (verified active on vps2); command: /opt/hotel/current/bin/report; tasks: ["single task: load all hotels from profile-db, stream reservation-db.reservation sorted by _id in REPORT_BATCH_SIZE batches, join in memory, write occupancy-YYYY-…
  - passes through: CSV.gz writer (flush), profile loader, batched reservation cursor

## Components
### module
- **CSV.gz writer (flush)** `hotel-report:comp:csv-writer` [cmd/report/main.go:113]: writes rows (gzip CSV, 8 columns) in batches to occupancy-YYYY-MM-DD.csv.gz.tmp, then atomic rename to final name
  - columns: hotel_id, hotel_name, hotel_summary, city, customer, in_date, out_date, rooms; behavior: gzip.NewWriter + csv.NewWriter over the .tmp file; flush() called per batch and once at end (main.go:130-139,155); w.Write/w.Flush return values are IGNORED (main.go:132-134) - a write/flush error is si…
  - uses: /var/lib/hotel-report (write)
- **batched reservation cursor** `hotel-report:comp:reservation-cursor` [cmd/report/main.go:122]: streams reservation-db.reservation sorted by _id with BatchSize=REPORT_BATCH_SIZE; decode errors are logged and the doc skipped
  - behavior: options.Find().SetBatchSize(batch).SetSort({_id:1}) at main.go:122; cur.Next loop main.go:140; Decode error -> log.Error 'skip reservation' + continue (main.go:142-145); cursor error at end -> log.Fatal (main.go:152)
  - uses: reservation-db.reservation (read)
- **obs (shared)** `hotel-report:comp:obs` [obs/metrics.go:86]: shared obs package: zerolog setup + metrics; report uses obs.Init, obs.ConfigPath, obs.ClientOptions (mongo command-latency monitor)
  - used_from_report: ["obs.Init(\"report\") at main.go:77 (sets svc=report logger; /metrics listener only if METRICS_PORT set - it is NOT set for this unit, so no listener)", "obs.ConfigPath() at main.go:80 ($HOTEL_CONFIG)", "obs.ClientOptions() at obs/seed.go:44 (ApplyURI + MongoMonitor command metric…
- **profile loader** `hotel-report:comp:profile-loader` [cmd/report/main.go:100]: loads all hotels from profile-db.hotels into an in-memory map[string]profile keyed by hotel id; logs count
  - behavior: Find({}) over all docs, Decode errors silently skip the doc (main.go:107), log.Info 'loaded N hotel profiles' at main.go:111
  - uses: profile-db.hotels (read)

## Resources
### external_api
- **mongod@profile (vps3:27018)** `hotel-report:api:profile-mongo` [cmd/report/main.go:95]: mongo connection for hotel profiles
  - answers: calls; host: vps3:27018; protocol: mongo wire protocol; purpose: read profile-db.hotels (full scan, in-memory map); target_service: mongodb (x8) / mongod@profile; verified: L1 node + report connects to cfg[ReportProfileMongoAddress] main.go:95
- **mongod@reservation (vps3:27021)** `hotel-report:api:reservation-mongo` [cmd/report/main.go:94]: mongo connection for reservations
  - answers: calls; host: vps3:27021; protocol: mongo wire protocol; purpose: read reservation-db.reservation (full scan, batched cursor); target_service: mongodb (x8) / mongod@reservation; verified: L1 node + report connects to cfg[ReportReserveMongoAddress] main.go:94

### file_store
- **/var/lib/hotel-report** `hotel-report:fs:report-dir` [cmd/report/main.go:113]: output directory for the daily occupancy CSV.gz files
  - file_pattern: occupancy-YYYY-MM-DD.csv.gz (UTC date), written as .tmp then renamed; re-runs same day overwrite the day's file; ~13 MB gz each observed; functions: ["os.Create .tmp in cmd/report/main.go:114", "gzip+csv writes in flush() main.go:130-139", "os.Rename main.go:160"]; retention: no rotati…

### log_source
- **journal (hotel-report)** `hotel-report:log:journald` [obs/metrics.go:88]: logs go to stdout -> journald; no file log
  - command: journalctl -u hotel-report --since '30 min ago'; format: zerolog console (RFC3339, no color, svc=report) via systemd stdout capture; records: profile count, per-batch progress with running total, skipped reservation docs (with decode error), fatal errors; final line 'report <path>: N reserv…

### setting
- **HOTEL_CONFIG -> /etc/hotel/report.json** `hotel-report:setting:hotel-config` [cmd/report/main.go:80]: service config file: the two Report* mongo addresses (values not verified - root-only)
  - keys_used: ["ReportReserveMongoAddress", "ReportProfileMongoAddress"]; read_by: obs.ConfigPath() (obs/lifecycle.go:65): $HOTEL_CONFIG, else config.json in cwd; set_in: /etc/hotel/report.json on vps2 (root-only, 600 - values masked/unreadable for monitor user; the two Report* keys hold full mongodb:/…
- **METRICS_PORT (unset)** `hotel-report:setting:metrics-port` [obs/metrics.go:92]: metrics listener is OFF for the report job
  - default: unset -> no /metrics listener (obs/metrics.go:92-95); unit does not set it; consequence: no Prometheus target for the report job; prometheus job 'hotel' (mon /etc/prometheus/prometheus.yml lines 21-32) lists vps2:9081-9089 only; note: job runs briefly twice an hour; systemd unit Result is t…
- **REPORT_BATCH_SIZE** `hotel-report:setting:report-batch-size` [cmd/report/main.go:88]: reservations per batch (env; non-numeric value is fatal)
  - default_in_code: 20000 (main.go:88); effect: cursor BatchSize and in-memory rows buffer size before flush (main.go:122,148); live_value: 10000 via /etc/systemd/system/hotel-report.service.d/batch.conf (verified with systemctl show)
- **REPORT_DIR** `hotel-report:setting:report-dir` [cmd/report/main.go:89]: output directory for occupancy CSV.gz (env)
  - default_in_code: /var/lib/hotel-report (main.go:90); live_value: /var/lib/hotel-report (unit Environment; dir exists, owned by hotel); note: output files carry UTC date
- **no other outside calls** `hotel-report:calls:none-other` [cmd/report/main.go:6]: only outside calls are the two mongo reads; no consul, no jaeger, no HTTP
  - answers: calls; checked: read cmd/report/main.go in full; imports only stdlib (gzip, csv, json, os, path, time) + obs + zerolog + mongo-driver; no HTTP client, no gRPC, no consul, no jaeger init in this binary (jaeger/consul code exists in obs/registry for other services only)

### table
- **profile-db.hotels** `hotel-report:table:hotels` [cmd/report/main.go:101]: all hotel profiles, read-only full scan loaded into memory at start
  - columns_read: ["_id", "id", "name", "phoneNumber", "description", "address.streetNumber", "address.streetName", "address.city", "address.state", "address.country", "address.postalCode"]; functions: ["Find({}) in cmd/report/main.go:101-110 (profile-loader)"]; instance: mongod@profile on vps3, port 27…
- **reservation-db.reservation** `hotel-report:table:reservation` [cmd/report/main.go:123]: all reservations, read-only full scan in _id order
  - columns_read: ["_id", "hotelId", "customerName", "inDate", "outDate", "number"]; functions: ["batched Find sorted by _id in cmd/report/main.go:122-151 (reservation-cursor)"]; instance: mongod@reservation on vps3, port 27021 (dbPath /var/lib/mongodb-reservation); live_example: two CSV.gz files (~13 M…

## Dependencies
### library
- **github.com/rs/zerolog** `hotel-report:dep:zerolog` [go.mod:15]: structured logging to stdout
  - declared_version: v1.31.0; running_version: compiled into binary; role: console writer to stdout (RFC3339 time, no color, svc=report field); zerolog level defaults to Info (no LOG_LEVEL handling in this binary)
- **go.mongodb.org/mongo-driver** `hotel-report:dep:mongo-driver` [go.mod:17]: MongoDB driver (direct dependency)
  - declared_version: v1.12.2; running_version: compiled into /opt/hotel/current/bin/report (shared repo build; go.mod single version); role: the only database access; Connect/Find/cursor; obs.ClientOptions adds a CommandMonitor for latency metrics

# Service hotel traffic generator (Level 2)

Background load generator on mon: 8 threads drive a DeathStarBench mixed workload (search/recommend/login/reserve + web noise) at 15 RPS against http://vps1, plus login->search->reserve journeys every 10 s; counts every action, failure and latency in memory and serves it at :9300/metrics for Prometheus job 'traffic'.

- code_folder: none (third-party); deploy_path: /opt/hotel-traffic/hotel-traffic.py (python3, standalone file on mon, not in repo), unit hotel-traffic.service, user traffic, Restart=on-failure; language: Python 3 (stdlib only); runs_on: mon; entry_point: yes (metrics listener :9300; generates load, no…

## Entry points
### listener
- **metrics listener :9300** `hotel-traffic:listener:9300` [/opt/hotel-traffic/hotel-traffic.py:192]: ThreadingHTTPServer on 0.0.0.0:9300; GET /metrics returns Prometheus text format, all other paths 404
  - bind: 0.0.0.0; port: 9300; port_env: METRICS_PORT; handler: Metrics (BaseHTTPRequestHandler), class at line 161, serve_forever at line 192; paths: {"/metrics": "200 text/plain Prometheus counters (sim_actions_total, sim_action_failures_total, sim_action_latency_seconds_sum)", "other": "404"}; access…

## Components
### module
- **HTTP call + counter** `hotel-traffic:comp:call` [/opt/hotel-traffic/hotel-traffic.py:35]: builds URL, times the request (TIMEOUT=10s), records action count, latency sum, and failure reason in memory
  - records: ["actions[action] -> count", "latency_sum[action] -> sum of seconds", "failures[(action,reason)] -> count"]; failure_reasons: http_<code> (e.g. http_404/http_500), timeout, connectionrefused, urlopenerror (type(e).__name__.lower()); storage: in-memory only (no file/DB), exposed via /metrics…
- **mixed workload dispatcher** `hotel-traffic:comp:mixed` [/opt/hotel-traffic/hotel-traffic.py:121]: per-visitor pick: 60% search, 39% recommend, 0.5% login, 0.5% reserve, +3% abandoned +2% bot noise
  - called_by: each of WORKERS=8 worker threads; gap = WORKERS/RATE s between actions (line 143); sub_actions: {"search": "GET /hotels (inDate/outDate/lat/lon)", "recommend": "GET /recommendations (require=dis|rate|price, lat/lon)", "login": "POST /user (Cornell_i / i*10)", "reserve": "POST /reservation…
  - uses: hotel frontend (load target) (call)
- **user journeys thread** `hotel-traffic:comp:journeys` [/opt/hotel-traffic/hotel-traffic.py:152]: every JOURNEY_EVERY_S (10s default): login → search → reserve (search/reserve skipped if login fails)
  - loop: sleep JOURNEY_EVERY_S, then login; if login ok: search then reserve; default: JOURNEY_EVERY_S=10 (not overridden in unit); actions: ["login→POST /user", "search→GET /hotels", "reserve→POST /reservation"]
  - uses: hotel frontend (load target) (call)

## Resources
### config_file
- **hotel-traffic.service (systemd unit)** `hotel-traffic:cfg:service` [/etc/systemd/system/hotel-traffic.service:1]: systemd unit; the only config file (no includes, no drop-ins, no EnvironmentFile)
  - path: /etc/systemd/system/hotel-traffic.service; user: traffic; restart: on-failure; execstart: /usr/bin/python3 /opt/hotel-traffic/hotel-traffic.py; env: ["HOTEL_URL=http://vps1", "TRAFFIC_RPS=15", "METRICS_PORT=9300"]; includes: none (verified: no .d/ drop-in dir, no EnvironmentFile, After=network…

### external_api
- **hotel frontend (load target)** `hotel-traffic:api:frontend` [/opt/hotel-traffic/hotel-traffic.py:14]: the HTTP API the generator load-tests; BASE http://vps1 → nginx:80 → frontend:5000
  - host: vps1; target_service: hotel frontend; via: nginx:80 (forwarded to frontend:5000); env: HOTEL_URL; paths_hit: ["/hotels", "/recommendations", "/user", "/reservation", "/wp-login.php", "/.env", "/admin", "/xmlrpc.php", "/robots.txt", "/favicon.ico"]; user_agents: hotel-traffic/1.0 (mixed workloa…

### log_source
- **journald (hotel-traffic)** `hotel-traffic:log:journald` [/etc/systemd/system/hotel-traffic.service]: only log sink; captures stderr (crash tracebacks) + systemd start/stop; silent in normal operation
  - command: journalctl -u hotel-traffic; format: journald plain (no structured app logging); default_or_custom: default — systemd routes stdout/stderr to journald; the script prints nothing and suppresses the HTTP access log (log_message no-op, line 184), so normal operation produces no log lines; note…

### setting
- **HOTEL_URL** `hotel-traffic:set:HOTEL_URL` [/etc/systemd/system/hotel-traffic.service:9]: base URL the generator load-tests; http://vps1 (port 80 = nginx, forwarded to frontend:5000)
  - set_in: hotel-traffic.service [Service] Environment; value: http://vps1 (non-secret); code_default: http://vps1; effect: BASE for every generated request (line 14)
- **METRICS_PORT** `hotel-traffic:set:METRICS_PORT` [/etc/systemd/system/hotel-traffic.service:11]: port for the in-process /metrics listener
  - set_in: hotel-traffic.service [Service] Environment; value: 9300 (non-secret); code_default: 9300; effect: ThreadingHTTPServer bind (line 192)
- **TRAFFIC_RPS** `hotel-traffic:set:TRAFFIC_RPS` [/etc/systemd/system/hotel-traffic.service:10]: target sustained request rate (requests/sec) across all workers
  - set_in: hotel-traffic.service [Service] Environment; value: 15 (non-secret); code_default: 15; effect: RATE (line 15); each worker sleeps WORKERS/RATE s between actions


## Log suggestions

# Log suggestions

## #9 Add error context logs to /hotels, /recommendations, /review, /reservation gRPC failure paths (code, blocked)
- service: hotel frontend
- why: The gRPC failure paths in /hotels (search.Nearby), /recommendations (recommendation.GetRecommendations), /review (review.GetReviews) and /reservation (reservation.MakeReservation) return the raw error to the client without any log line, so in journalctl a Monitoring Agent sees only obsHTTP's generic "request failed" line with no indication of which backend RPC failed, the hotel id, or the trace id. Adding one error log per failure path (route, hotelId where available, trace id, error text) lets root cause be found directly. Pure log additions, no control-flow change: /review logs the error before the existing (unchanged) code continues and panics on the nil response as today. Note for the developer (not changed): /restaurants, /museums, /cinema dereference the gRPC response before checking err, which panics on RPC failure (recovered to 500 by obs.HTTP).

```diff
diff --git a/services/frontend/server.go b/services/frontend/server.go
--- a/services/frontend/server.go
+++ b/services/frontend/server.go
@@ -242,6 +242,7 @@
 		OutDate: outDate,
 	})
 	if err != nil {
+		log.Error().Str("route", "/hotels").Str("trace", obs.TraceID(ctx)).Msgf("search.Nearby failed: %v", err)
 		http.Error(w, err.Error(), http.StatusInternalServerError)
 		return
 	}
@@ -337,6 +338,7 @@
 		Lon:     float64(lon),
 	})
 	if err != nil {
+		log.Error().Str("route", "/recommendations").Str("trace", obs.TraceID(ctx)).Msgf("recommendation.GetRecommendations failed: %v", err)
 		http.Error(w, err.Error(), http.StatusInternalServerError)
 		return
 	}
@@ -399,6 +401,9 @@
 	revInput := review.Request{HotelId: hotelId}
 
 	revResp, err := s.reviewClient.GetReviews(ctx, &revInput)
+	if err != nil {
+		log.Error().Str("route", "/review").Str("hotelId", hotelId).Msgf("review.GetReviews failed: %v", err)
+	}
 
 	str = "Have reviews = " + strconv.Itoa(len(revResp.Reviews))
 	if len(revResp.Reviews) == 0 {
@@ -693,6 +698,7 @@
 		RoomNumber:   int32(numberOfRoom),
 	})
 	if err != nil {
+		log.Error().Str("route", "/reservation").Str("hotelId", hotelId).Msgf("reservation.MakeReservation failed: %v", err)
 		http.Error(w, err.Error(), http.StatusInternalServerError)
 		return
 	}
```

Blocked: Blocked by Jev:
- may change program behavior (yes = 0.71, limit 0.5)

## #1 Log the actual MongoDB error in GetProfiles cache-miss path (code, proposed)
- service: hotel profile
- why: GetProfiles reads a hotel from profile-db only when memcached misses. On any FindOne failure it calls log.Error().Msgf("Failed get hotels data: ", err) — the format string has no verb, so the `err` argument is dropped and the log line carries no error detail. This hides whether the miss-path failure was a connection timeout, an auth error, or a genuine not-found, which is exactly what's needed to diagnose intermittent profile lookups returning empty/null hotels after a cache miss. The metric mongo_op_duration_seconds (outcome=error) counts the failure but gives no cause. Logging the error plus the hotelId, and distinguishing not-found (mongo.ErrNoDocuments), makes the root cause visible in the journal.

```diff
diff --git a/services/profile/server.go b/services/profile/server.go
--- a/services/profile/server.go
+++ b/services/profile/server.go
@@ -138,7 +138,11 @@
 				mongoSpan.Finish()
 
 				if err != nil {
-					log.Error().Msgf("Failed get hotels data: ", err)
+					if err == mongo.ErrNoDocuments {
+						log.Warn().Str("hotelId", hotelId).Msg("no hotel document found in mongo (cache miss path)")
+					} else {
+						log.Error().Str("hotelId", hotelId).Err(err).Msg("failed to read hotel from mongo (cache miss path)")
+					}
 				}
 
 				mutex.Lock()
```

## #2 Emit the dropped Find error text on the GetRates cache-miss path (code, proposed)
- service: hotel rate
- why: On the GetRates cache-miss path the Find error is logged with `Msgf("Failed get rate data: ", err)` where the %s verb has no argument, so the actual error text is dropped from the journal. When rates come back incomplete after a memcached miss, the log cannot say why. This is a log-string-only change (the err variable and control flow are unchanged) that records the real error plus the hotel id, helping diagnose intermittent incomplete rate results.

```diff
diff --git a/services/rate/server.go b/services/rate/server.go
--- a/services/rate/server.go
+++ b/services/rate/server.go
@@ -146,7 +146,7 @@
 				collection := s.MongoClient.Database("rate-db").Collection("inventory")
 				curr, err := collection.Find(context.TODO(), bson.D{})
 				if err != nil {
-					log.Error().Msgf("Failed get rate data: ", err)
+					log.Error().Str("hotelId", id).Msgf("Failed get rate data (Find): %s", err)
 				}
 
 				tmpRatePlans := make(RatePlans, 0)
```

## #3 Log real error text and loaded count in loadRecommendations (startup mongo read) (code, proposed)
- service: hotel recommendation
- why: Purely additive log output, no control-flow change: both existing Msgf calls use the format string 'Failed get hotels data: ' which has no format verb, so the error value they pass is silently dropped from the journal; this fixes the format verb to %v so the actual mongo error text is logged. It also logs the number of hotels loaded into the in-memory map at startup. If the startup Find fails, the service keeps running and answers every GetRecommendations with an empty HotelIds list; with the error text logged, 'empty recommendations' incidents become traceable to the mongo read in `journalctl -u hotel@recommendation`.

```diff
diff --git a/services/recommendation/server.go b/services/recommendation/server.go
--- a/services/recommendation/server.go
+++ b/services/recommendation/server.go
@@ -115,14 +115,15 @@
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
+		log.Error().Msgf("Failed get hotels data (Find error re-logged after All): %v", err)
 	}
+	log.Info().Msgf("Loaded %d hotels into recommendation cache", len(hotels))
 
 	profiles := make(map[string]Hotel)
 	for _, hotel := range hotels {
```

## #4 Add log lines for ignored CSV write/flush errors and early profile-cursor stop in report job (code, proposed)
- service: hotel report
- why: Purely additive logging, no behavior change: flush() ignores csv.Writer.Write and w.Error (lines 132-134) and the profile cursor never checks cur.Err (lines 105-110), so a disk/gzip failure mid-run ends with exit 0 and a truncated occupancy-YYYY-MM-DD.csv.gz that is only visible as a short row count; reservations for hotelIds missing from profile-db produce silently empty hotel columns (line 146). These error/warn lines let the Monitoring Agent diagnose corrupt or incomplete reports and missing-profile data from journalctl -u hotel-report.

```diff
diff --git a/cmd/report/main.go b/cmd/report/main.go
--- a/cmd/report/main.go
+++ b/cmd/report/main.go
@@ -108,6 +108,9 @@
 			profiles[p.Id] = p
 		}
 	}
+	if err := cur.Err(); err != nil {
+		log.Error().Msgf("reading profiles stopped early: %v", err)
+	}
 	log.Info().Msgf("loaded %d hotel profiles", len(profiles))
 
 	name := filepath.Join(dir, "occupancy-"+time.Now().UTC().Format("2006-01-02")+".csv.gz")
@@ -129,9 +132,14 @@
 	rows := make([]row, 0, batch)
 	flush := func() {
 		for _, r := range rows {
-			w.Write([]string{r.R.HotelId, r.P.Name, r.Summary, r.P.Address.City, r.R.CustomerName, r.R.InDate, r.R.OutDate, strconv.Itoa(r.R.Number)})
+			if err := w.Write([]string{r.R.HotelId, r.P.Name, r.Summary, r.P.Address.City, r.R.CustomerName, r.R.InDate, r.R.OutDate, strconv.Itoa(r.R.Number)}); err != nil {
+				log.Error().Msgf("write report row failed: %v", err)
+			}
 		}
 		w.Flush()
+		if err := w.Error(); err != nil {
+			log.Error().Msgf("flush report failed, output may be truncated: %v", err)
+		}
 		total += len(rows)
 		batches++
 		log.Info().Msgf("batch %d done, %d reservations so far", batches, total)
@@ -144,6 +152,9 @@
 			continue
 		}
 		p := profiles[r.HotelId]
+		if p.Id == "" {
+			log.Warn().Msgf("reservation without profile, hotel columns empty: hotelId=%s", r.HotelId)
+		}
 		rows = append(rows, row{R: r, P: p, Summary: fmt.Sprintf("%s, %s %s, %s %s, %s. %s", p.Name, p.Address.StreetNumber, p.Address.StreetName, p.Address.City, p.Address.PostalCode, p.PhoneNumber, p.Description)})
 		if len(rows) >= batch {
 			flush()
```

## #5 Log the dropped mongo Find/decode errors with hotelId/date context in MakeReservation and CheckAvailability (code, proposed)
- service: hotel reservation
- why: Both RPCs log mongo Find/decode errors with Msgf format strings that contain no %v and pass the error only as a positional arg, so zerolog drops the actual error text (same defect class as the hotel rate service). The error is only relevant on the cache-miss path (MakeReservation per-night count query, CheckAvailability capacity + per-night queries); when it fires the operator sees "Failed get reservation data: " with no cause and no hotel/date context, making it impossible to tell whether it was a connectivity issue, a wrong filter, or a decode failure. Adding %v plus hotelId/date context makes intermittent booking or availability failures diagnosable from journalctl -u hotel@reservation.

```diff
diff --git a/services/reservation/server.go b/services/reservation/server.go
--- a/services/reservation/server.go
+++ b/services/reservation/server.go
@@ -135,7 +135,7 @@
 			filter := bson.D{{"hotelId", hotelId}, {"inDate", indate}, {"outDate", outdate}}
 			curr, err := resCollection.Find(context.TODO(), filter)
 			if err != nil {
-				log.Error().Msgf("Failed get reservation data: ", err)
+				log.Error().Str("hotelId", hotelId).Str("inDate", indate).Str("outDate", outdate).Msgf("Failed get reservation data: %v", err)
 			}
 			curr.All(context.TODO(), &reserve)
 			if err != nil {
@@ -270,11 +270,11 @@
 		capMongoSpan.SetTag("span.kind", "client")
 		curr, err := numCollection.Find(context.TODO(), bson.D{{"$in", queryMissKeys}})
 		if err != nil {
-			log.Error().Msgf("Failed get reservation number data: ", err)
+			log.Error().Strs("queryMissKeys", queryMissKeys).Msgf("Failed get reservation number data: %v", err)
 		}
 		curr.All(context.TODO(), &nums)
 		if err != nil {
-			log.Error().Msgf("Failed get reservation number data: ", err)
+			log.Error().Strs("queryMissKeys", queryMissKeys).Msgf("Failed decode reservation number data: %v", err)
 		}
 		capMongoSpan.Finish()
 		if err != nil {
@@ -368,7 +368,7 @@
 					reserveMongoSpan.SetTag("span.kind", "client")
 					curr, err := resCollection.Find(context.TODO(), filter)
 					if err != nil {
-						log.Error().Msgf("Failed get reservation data: ", err)
+						log.Error().Str("hotelId", queryItem["hotelId"]).Str("startDate", queryItem["startDate"]).Str("endDate", queryItem["endDate"]).Msgf("Failed get reservation data: %v", err)
 					}
 					curr.All(context.TODO(), &reserve)
 					if err != nil {
```

## #6 review: include error text in GetReviews error logs (Msgf missing %v) (code, proposed)
- service: hotel review
- why: Three log.Error().Msgf calls in GetReviews pass err as an argument but the format string has no %v, so the actual error text (mongo Find failure, decode failure, json.Marshal failure) never reaches the journal - only a fixed label. Fixing the format strings to include the error and the hotelId (log-only change, no control flow change) helps diagnose intermittent empty/wrong review lists via journalctl -u hotel@review. Note: the cursor's All() return value is still discarded (separate issue, not touched here).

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
+				log.Error().Msgf("Failed get hotels data for hotel [%v]: %v", hotelId, err)
 			}
 
 			for _, reviewHelper := range reviewHelpers {
@@ -156,7 +156,7 @@
 
 			reviewJson, err := json.Marshal(reviews)
 			if err != nil {
-				log.Error().Msgf("Failed to marshal hotel [id: %v] with err:", hotelId, err)
+				log.Error().Msgf("Failed to marshal reviews for hotel [id: %v]: %v", hotelId, err)
 			}
 			memcStr := string(reviewJson)
```

## #7 Log root-cause error and request context in Search/Nearby on geo/rate failures (code, proposed)
- service: hotel search
- why: Nearby returns the raw downstream error to the caller and logs nothing at the failure site, so the only journal line is the shared interceptor's generic 'request failed' (method + code) with no error text, no hotel-ids and no lat/lon/dates. This makes it impossible to tell whether a failed search came from geo.Nearby (vps2:8083) or rate.GetRates (vps2:8084), or why (timeout, empty id list). Logging the cause plus the request context at both return sites lets the Monitoring Agent pinpoint the failing downstream call per request.

```diff
diff --git a/services/search/server.go b/services/search/server.go
--- a/services/search/server.go
+++ b/services/search/server.go
@@ -137,6 +137,12 @@
 		Lon: req.Lon,
 	})
 	if err != nil {
+		log.Error().
+			Str("lat", fmt.Sprintf("%f", req.Lat)).
+			Str("lon", fmt.Sprintf("%f", req.Lon)).
+			Str("inDate", req.InDate).
+			Str("outDate", req.OutDate).
+			Msgf("geo.Nearby failed: %v", err)
 		return nil, err
 	}
 
@@ -151,6 +157,11 @@
 		OutDate:  req.OutDate,
 	})
 	if err != nil {
+		log.Error().
+			Int("hotelCount", len(nearby.HotelIds)).
+			Str("inDate", req.InDate).
+			Str("outDate", req.OutDate).
+			Msgf("rate.GetRates failed: %v", err)
 		return nil, err
 	}
```

## #8 Fix dropped error text in loadUsers mongo error logs (code, proposed)
- service: hotel user
- why: loadUsers (services/user/server.go:109) logs startup mongo errors with `Msgf("Failed get users data: ", err)` — the format string has no %v, so the actual error (connection, auth, or decode failure) is silently dropped from the log. The user service loads its in-memory credential map ONLY at startup, so a failed/empty load directly degrades every login (CheckUser) request; without the error text the root cause of "logins suddenly fail" cannot be diagnosed. This is the same missing-%v bug already flagged in reservation (suggestion 5) and review (suggestion 6).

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
+		log.Error().Msgf("Failed get users data: %v", err)
 	}
 
 	res := make(map[string]string)
```
