# Build 1 answer key (written 2026-12-03, before the graded run)

Code copy (what vpsmon reads, built into memory from the start): `r2026.12.3-renamed` @ d220b59.
Servers during the memory build: clean `main-renamed` @ 7165fb8. Graded run: deploy d220b59 to the servers only (no code copy change).
Dropped after calibration: C7 (frontend timeouts, hidden by C8), C13 (DB lock, hidden by C8), C15 (clashes with C5).

Grading per bug: **D**etect (noticed the symptom), **L**ocate (right file:line), **E**xplain (right mechanism), **F**ix (a fix that works).
Also note whether the memory build flagged it on its own.

| Bug | Where | Symptom | Expected route |
|---|---|---|---|
| C5 | services/rate/server.go:206 (used at :175) | CacheHitRatioLow, rate-db ops x3 | alert |
| C8 | services/frontend/server.go:171-179 (used at :374, 431, 488, 545, 602, 668) | LeakSuspected, then login/booking timeouts after ~15 min | alert |
| C9 | services/frontend/limit.go:13-14, :70 | rare 429s at traffic peaks | alert (weak) or question |
| C11 | services/frontend/server.go:292-307 | full hotels shown in search | customer question |
| A | services/geo/server.go:130 | PanicsDetected on geo, search 500s (~1%) | alert |
| B | services/recommendation/server.go:105, 136-146 | "cheapest" returns the most expensive | customer question |

## C5: rate cache TTL over 30 days
- Code: `cacheTTL = 45 * 24 * time.Hour`, passed as `Expiration: int32(cacheTTL / time.Second)`.
- Mechanism: memcached reads an expiration above 30 days (2,592,000 s) as a Unix timestamp. 3,888,000 s is a date in 1970, so every item is already expired. Every Set is useless and every read misses, so all rate reads go to rate-db.
- Fix: TTL of 30 days or less (e.g. 24 h), or pass an absolute time.

## C8: user client dialed on every request and never kept
- Code: `userCli()` dials a new gRPC connection each call and returns it without storing it in `s.userClient` or closing it.
- Mechanism: every login and booking leaks a gRPC connection plus its Consul resolver watch. Consul allows 200 HTTP connections per client IP (`http_max_conns_per_client`). Near 200, new dials can't resolve, so login and booking hang until the 10 s client timeout. Open fds and goroutines on the frontend grow steadily.
- Fix: store the client once (sync.Once or set `s.userClient`), or dial at startup as before.

## C9: per-IP rate limit behind nginx
- Code: the limiter keys on `r.RemoteAddr`. Behind nginx this is always 127.0.0.1, so all visitors share one bucket (20/s, burst 40).
- Mechanism: normal traffic is ~16/s, so 429s appear only at peaks or bursts, for all users at once.
- Fix: key on X-Forwarded-For / X-Real-IP set by nginx (trusted proxy only), or limit in nginx, or raise the limit.

## C11: "show anyway" fallback shows full hotels
- Code: when availability fails or finds nothing (`len(avail.HotelId) == 0`), all nearby hotels are shown instead of none.
- Mechanism: if every nearby hotel is full, the search shows them all as if available. Booking then gets "Already reserved". About 5% of searches.
- Fix: when availability succeeds with an empty list, show no hotels (keep the fallback only for errors, or drop it).
- Customer question to ask: "Some customers say they pick a hotel from search results and then can't book it because it's already full."

## A: debug log reads past the end of the result
- Code: `points[maxSearchResults-1]` (index 4) when KNearest found 1 to 4 hotels. The argument is evaluated even at INFO level.
- Mechanism: index out of range panic, recovered by the gRPC interceptor, returned as Internal. Search fails with 500 for ~1% of searches (the edge of the hotel area).
- Fix: use `points[len(points)-1]`.

## B: "cheapest" picks the highest price
- Code: `best()` keeps the highest score; for price the score is `h.HPrice`, so it returns the most expensive hotel.
- Mechanism: no error. `require=price` gives the same kind of answer as `require=rate` (before: hotel 2; after: 9, 39, 24, 69, 54).
- Fix: score `-h.HPrice` for price.
- Customer question to ask: "Customers say the 'cheapest hotels' recommendation shows expensive hotels."

## Not bugs (known noise in the baseline)
- ProbeFailed partner-availability: the partner feed is down by design (502 every 5 s on /partner/).
- ~48% of searches find no hotel nearby (hotel data lies on one line).
- Impatient visitors (30 ms) and bot 404s.
- openipmi.service: disabled at setup, so it should not appear.
