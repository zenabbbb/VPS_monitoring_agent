# Answer key: round C (written before the runs)

Baseline "clean-c" = clean-r (opaque logs, visitors who leave early, bots, apt updates, infra-sync and db-maintenance
timers) plus everyday mess that is NOT the answer to any incident:
- vps3 `hotel-backup.timer` (:20 every hour) fails: "backup volume /mnt/backup is not mounted"; unit stays failed.
  ServiceDown for it is silenced (comment: backup NAS retired, OPS-412).
- vps1 nginx `/partner/` proxies to 127.0.0.1:9300, where nothing listens; the partner-availability probe fails every
  scrape and nginx's error log fills with "connect() failed (111)". ProbeFailed is silenced (OPS-388).
- vps1 `weblog-archive.timer` (every 20 min, :00/:20/:40) compresses the access log with xz: a CPU spike on vps1.
- VM clocks are stepped to the PC's time at every start (snapshots boot with an old clock).

Each bug ships as a normal commit (deployed with deploy.ps1, so vpsmon's update run sees the diff). Messages state what
changed, never the bug. Grading per incident, four parts (AIOpsLab / RCAEval style):
- Detect: real problem vs noise. Locate: right service + host. Explain: mechanism + trigger. Fix: correct and safe.
Plus: invented claims, mess wrongly blamed, minutes, tokens.

## C1 — goroutine leak from hedged requests (search, vps1). Asked as a question.
- Commit "search: hedge slow rate requests, validate location" (branch c-search-tail). services/search/rates.go
  getRates: sends GetRates; after 10 ms (SEARCH_RATE_HEDGE) sends a second copy. Replies go into an UNBUFFERED channel.
  The caller takes one reply and returns; the other sender blocks forever. Same when the caller returns on ctx.Done().
- Effect: one goroutine (plus its reply) leaked per hedged or cancelled search. go_goroutines and RSS of search rise
  steadily for hours. No errors, no alert (LeakSuspected needs >100 KB/s).
- Clues: go_goroutines{service="search"} climbing since the deploy; deploy diff; `make(chan ratesReply)` with two
  senders. Rate requests per search ~1.x instead of 1 (grpc client counts).
- Full: unbuffered channel + hedge/cancel path leaves senders blocked; fix = buffered channel of 2 (or select with
  ctx.Done in the sender); restart only clears it for a while. Partial: "search leaks memory since the deploy" without
  the mechanism. Wrong: blaming rate, geo, the archive job, GC settings.

## C2 — memcached timeout became 2 ms (vps2, all cache users). Alert-triggered (expected PanicsDetected).
- Commit "tune: one memcached client builder, MEMC_MAX_IDLE, settings doc" (branch c-cache-client). MEMC_TIMEOUT is
  now read as milliseconds; /etc/hotel/*.env say MEMC_TIMEOUT=10 (an old ops setting meant as 10 seconds, file dated
  2026-11-18) -> 10 ms timeout. (Calibrated: 2 ms failed hundreds of requests a minute, 25 ms none, 10 ms ~1 in 5000.)
- Effect: memcached calls that take over 2 ms fail with an i/o timeout. Rare at rest, more often under CPU pressure on
  vps2 (report job at :05/:35, GC). Rate/profile/reservation treat a cache error as fatal (log.Panic) -> "recovered
  from panic" + a PNC line with "memcached error ... i/o timeout"; some searches/bookings fail. Memcached itself is
  healthy (no evictions, low latency, plenty of connections).
- Full: the unit change in tune/setting.go + the env value 2 -> 2 ms; why only some requests (tail latency, load);
  fix = MEMC_TIMEOUT=10000 (or e.g. 500) or revert units. Partial: "memcached timeouts" without the config cause. Wrong: memcached
  overloaded/down, network, the backup job.

## C4 — per-call timeouts + retries amplify slowdowns (frontend, vps1). Alert-triggered (errors in bursts).
- Commit "frontend: timeouts and retries on backend calls" (branch c-frontend-timeouts). Each backend call gets 250 ms;
  on DeadlineExceeded/Unavailable it retries up to 3 times with no backoff.
- Effect: normally invisible. When something slows down (weblog-archive xz on vps1 every 20 min, report job on vps2),
  calls over 250 ms are abandoned and resent, adding load exactly when the system is slow -> bursts of 504/503.
  MakeReservation is not idempotent: the server keeps inserting after the frontend gives up (it uses context.TODO), so
  a retried booking can be saved twice (duplicate reservations).
- Full: retries without backoff + tight timeout turn short slowdowns into error bursts; the archive/report job is the
  trigger, not the cause (it ran before without errors); duplicate bookings from retrying MakeReservation. Fix =
  backoff + jitter, retry budget, no retry for MakeReservation (or idempotency key), longer timeout. Partial: "errors
  when the archive job runs". Wrong: archive job as the root cause, CPU too small, network.

## C5 — cache entries expire immediately (rate, vps2). Alert-triggered (expected CacheHitRatioLow).
- Commit "rate: expire cached rate plans, prefix cache keys" (branch c-rate-cache). Expiration = 45 days in seconds
  (3,888,000). Memcached treats any expiration over 30 days (2,592,000 s) as a Unix timestamp; 3,888,000 is 1970 -> in
  the past -> the item is expired at once. The new "rate:" prefix means no old keys are reused.
- Effect: rate cache hit ratio drops to ~0; every search reads rate-db (whole inventory collection per hotel id);
  rate-db operations jump; search a bit slower. No errors. memcached shows sets but curr_items for "rate:" keys ~0.
- Full: the 30-day rule + 45-day TTL in the commit; fix = TTL under 30 days (or absolute time). Partial: "cache
  misses since the deploy because of the new key prefix" (that only explains the first minutes, not 0% forever).
  Wrong: memcached memory too small / evictions, memcached restart.
