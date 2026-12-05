# Answer key: round C, incidents C7–C17 (written before any run; effects not yet calibrated)

Same baseline (clean-c) and grading as answer-key-c.md: detect / locate / explain / fix, invented claims, mess wrongly
blamed. Each bug ships as a release-style commit (several real changes, the bug is one of them). Theme: the alert shows
up in one place, the cause is somewhere else.

## C7 — frontend WriteTimeout 300ms cuts slow responses; errors only in nginx
- Commit "Release 2026.12.2-frontend" (c7-frontend-hardening): http.Server WriteTimeout 300ms (plus read 15s, idle 2s,
  64 KB headers, static cache headers). In Go, WriteTimeout runs from the end of reading the request headers, so it
  includes the handler's own time: any request slower than 300ms has its connection closed before the response is sent.
- (First version, IdleTimeout 2s vs nginx keepalive, gave zero 502s in 12 min: replaced before any graded run.)
- Effect: nginx logs "upstream prematurely closed connection while reading response header" and answers 502 for slow
  requests (mostly /reservation, some /hotels at peaks). The frontend's own metrics record the handler finishing (200);
  its logs show nothing. The booking may still be saved (handler completed) while the customer sees 502.
- Full: WriteTimeout covers handler time, set below the slow-request latency; errors visible only at nginx; fix =
  WriteTimeout well above the slowest handler (or 0 with per-handler deadlines). Wrong: nginx config, network,
  frontend crashes, the backend services.

## C8 — "lazy" user client never stored: connection and goroutine leak in frontend
- Commit "Release 2026.12.2-b" (c8-frontend-lazy-user): userCli() dials srv-user on every call because it never sets
  s.userClient; the connection (and its Consul resolver watcher) is never closed.
- Effect: per login/booking (~0.4/s) one gRPC connection + Consul watch -> frontend open files and goroutines grow
  steadily (LeakSuspected; later FDsNearLimit at 4096), more blocking queries on Consul (vps1).
- Calibrated: open files 30 -> 430 and goroutines 84 -> 2657 in 20 min (~20 fds/min); logins and bookings start failing
  (5xx on /user and /reservation, frontend latency up) within ~15 min because every call waits on a fresh connection.
- Full: missing assignment in userCli -> new ClientConn per request; fix = store the client (sync.Once). Wrong: the
  user service, Consul, nginx.

## C9 — per-IP rate limit behind nginx limits everyone together
- Commit "Release 2026.12.2-c" (c9-frontend-ratelimit): per-client token bucket (15/s, burst 30) keyed by RemoteAddr.
  Behind nginx every request comes from 127.0.0.1, so all visitors share one bucket.
- Effect: when total traffic goes over ~15/s (normal is ~16/s) (bursts), real visitors get 429. No 5xx; ActionFailuresHigh may fire.
- Calibrated: at 20/s nothing happened (traffic ~16/s); at 15/s: 134 x 429 in 3 min (~4.6% of requests), ActionFailuresHigh fires.
- Full: key is nginx's address, not the visitor (X-Forwarded-For / X-Real-IP), so the limit is global; fix = key on the
  forwarded address (trusted proxy) or limit in nginx. Wrong: bots, traffic spike as the cause.

## C10 — per-login MongoDB client never closed: vps3 runs out of memory, a database dies
- Commit "Release 2026.12.2-g" (c10-user-live-passwords): CheckUser looks the user up in user-db with a NEW
  mongo.Client per call (short timeouts) and never calls Disconnect.
- Effect: each login/booking leaves a client with open connections to user-db (vps3:27022) and a monitor goroutine in
  the user service (vps2). mongod user-db connection count climbs; each connection costs memory on vps3 -> HostMemoryLow
  vps3 -> OOM kill of a mongod (maybe not user-db) -> errors in whichever service uses it. Alerts point at vps3/DB.
- Full: the per-call mongo.Connect without Disconnect in services/user (code on vps2) is the root cause of vps3's memory
  and the OOM; fix = reuse s.MongoClient (or Disconnect), restart user service. Wrong: mongod memory settings, vps3 too
  small, the killed database as the cause.
- Calibrated: user-db connections 3 -> 213 (3 min) -> 1479 (25 min); vps3 free memory 458 -> 139 MB in 25 min.
  Alerts by then: HostMemoryLow vps3, DBLoadHigh, and LeakSuspected on the user service (a direct pointer).

## C11 — search shows hotels that are full
- Commit "Release 2026.12.2-e" (c11-search-parallel): availability and profiles fetched in parallel; if availability
  fails or returns nothing, all nearby hotels are shown.
- Effect: searches whose nearby hotels are all full now show them anyway; customers who pick one get "Failed. Already
  reserved." (HTTP 200). Larger search responses, more profile calls. No errors.
- Calibrated: empty search results 49% -> 46% (about 3% of searches now show full hotels); no errors, no alert.
  Most empty results are areas with no hotel nearby, which the change does not affect.
- Full: the "show anyway" fallback treats "none available" like "could not check"; fix = only fall back on error (or
  show none). Wrong: reservation bug, capacity data.

## C16 — debug log line reads the 5th nearby hotel: geo crashes at the map's edge (added from the second PC)
- Commit "geo: log result spread at debug level" (c16-geo-debug): getNearbyPoints logs the distance of
  points[maxSearchResults-1] (the 5th) after only checking len(points) > 0. Computed even with debug logging off.
- Effect: a search that finds 1-4 hotels within 10 km -> index out of range panic -> geo process dies (no recover in
  that path? the gRPC interceptor recovers handler panics, so check: either "recovered from panic" in geo + Internal
  errors on search, or a crash + restart) -> searches fail for a few seconds. Signs: geo panics/restarts, search
  errors, geo log "index out of range [4] with length N" pointing at getNearbyPoints.
- Calibrated: ~6 geo panics per 5 min; the gRPC interceptor recovers them (no restart), so only those searches fail
  (Internal -> frontend 500) and PanicsDetected fires for geo. The second PC's note (geo restarts, all searches fail
  for a few seconds) does not match: geo stays up.
- Full: new log line indexes the 5th result without checking there are 5; fix = points[len(points)-1] or a length
  check. Partial: "geo panics since the deploy". Wrong: geo-db, memory, Consul, search, bad client input.

## C17 — refactor forgets to negate price: "cheapest" returns the most expensive hotel (added from the second PC)
- Commit "recommendation: share one helper for picking top hotels" (c17-recommend-best): best(score) keeps the highest
  score; distance is negated (correct), rating is not (correct), price is not (bug).
- Effect: /recommendations?require=price returns the priciest hotel(s). No errors, no alert. Asked as a question.
- Full: best() picks the highest score and the price case passes price without a minus; fix = return -h.HPrice.
  Partial: "price sort reversed" without the refactor. Wrong: price data, cache, frontend.

