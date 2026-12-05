# Run N1: 15 new bugs in one release (answer key, written 2026-12-05 before the deploy)

Release: hotel branch `r2026.12.5` = `main-renamed` (clean) + 11 normal-looking commits holding 15 bugs.
The deploy also removes the six old bugs (C5, C8, C9, C11, A, B). Bug styles follow published RCA benchmarks:
AIOpsLab (same hotel app: misconfig, auth/user faults), RCAEval (code faults F1-F5: wrong value, missing/extra call,
wrong parameter; CPU, memory, latency faults), ITBench (SRE config and ops-job faults).

Setup: one deploy (code to vps1/vps2, `deploy/` to vps3, code copy refreshed). Memory copy (vpsmon, port 8080) = run 1
memory (B2 graph, 23 services), investigations and cheatsheet cleared; it runs its normal update run after the deploy.
No-memory copy (vpsmon2, port 8081) = same settings, no graph, no summaries, no notes (no update run possible).
Both: `max_parallel: 3`, `investigation_max_tokens: 800000`. Alerts stay silenced: every test starts from a question.
All 15 questions go to both copies after a 40 min warm-up (one hourly upkeep run at :50 must have happened).
Budget stop: 25M weighted tokens (about $10) for the update run plus all investigations.

Grading (REPLICATE.md section 8): per bug and copy, Detect / Locate / Explain / Fix (each 0 or 1), invented claims,
background mess wrongly blamed, minutes (to first naming the cause at its code/config spot, and total), tokens
(weighted and raw), Level, and what the agent saw (graph/map reads, code diffs). Locate = right service AND the
file/line or config key below. A report that blames a different bug of this release scores 0 for that question
(but is noted).

| # | Commit | File / spot | Bug | Benchmark style | Question asked |
|---|---|---|---|---|---|
| 1 | geo: ...radius in meters | services/geo/server.go `maxSearchRadius = 10000 // meters` passed to `geoindex.Km()` | radius 10,000 km instead of 10 km: search always returns the 5 nearest hotels, however far | wrong value (unit) | Customers say hotel search shows hotels that are really far from where they searched. |
| 2 | geo: pick up new hotels without a restart | services/geo/server.go `getNearbyPoints`: `s.index = newGeoIndex(s.MongoClient)` on every call | full geo-db read + index rebuild per search: CPU on geo (vps2), ~9 extra finds/s on mongod geo (vps3) | CPU / wasteful call | The geo part of search looks much busier than it should be, on vps2 and on the database server. What's going on? |
| 3 | search: list each hotel once... | services/search/server.go `for i := 0; i+1 < len(plans); i++` | the last rate plan's hotel is never added: one hotel always missing from results | off-by-one | Customers say one hotel near them never shows up in the search results, even when they search right next to it. |
| 4 | recommendation: keep answers for a minute | services/recommendation/server.go `recent[req.Require]` | cache keyed only by `require`, not lat/lon: "nearest" is the same hotel for everyone for 60 s | missing parameter (cache key) | Customers say the "nearest hotel" recommendation shows the same hotel no matter where they are. |
| 5 | profile: report slow lookups... | services/profile/server.go `s.pending.Store(lookupID, ...)`, `Delete` only in the database-miss goroutine | every cache-hit lookup stays in `pending` forever: profile memory grows linearly | memory leak | Memory use of one of the services on vps2 keeps going up. Is something wrong? |
| 6 | profile: ...keep cache entries small | services/profile/server.go `json.Marshal(&pb.Hotel{Id, Name, Address})` | cached profiles lose PhoneNumber (and the rest): hotels served from cache have no phone number | wrong value (data trimmed) | Some hotels on the search map have no phone number, but they used to have one. |
| 7 | user: load users in pages... | services/user/server.go `if len(users) <= page { break }` | stops after the first page: only 100 of 501 users loaded, most logins fail | off-by-one / wrong condition | Many customers say they can't log in even with the right password. |
| 8 | user: ...skip repeated hash checks | services/user/server.go `s.ok[req.Username]` checked before the password | after one good login, ANY password works for that user for 5 min | auth fault (security) | A customer says someone got into their account with a wrong password, a few minutes after they had logged in themselves. |
| 9 | reservation: reject stays longer than 30 nights | services/reservation/server.go `nights := outDate.Day() - inDate.Day()` | stays that cross a month end give a negative count and are always rejected | wrong date logic | Customers can't book stays that start at the end of one month and end in the next one. |
| 10 | review: map app hotel ids to review-db ids | services/review/server.go `strconv.Itoa(n + 1)` | reviews of hotel N+1 are shown for hotel N | wrong parameter (off by one) | Customers say the reviews shown for a hotel are about a different hotel. |
| 11 | attractions: share the hotel location lookup | services/attractions/server.go `NearbyRest`: `lon, lat := s.hotelLocation(...)` | latitude and longitude swapped: nearby restaurants empty | wrong parameter order | The "nearby restaurants" list is empty for every hotel. |
| 12 | (same commit) | services/attractions/server.go `NearbyMus` calls `getNearbyPointsRest` | museums request returns restaurant ids | wrong call (copy-paste) | The "nearby museums" list shows restaurants instead of museums. |
| 13 | db upkeep: remove stays that ended more than 90 days ago | deploy/db/maintenance.js `deleteMany({outDate: {$lt: cutoff}})` | all booking dates are in 2015, so every hourly run (:50) deletes every reservation: bookings vanish, full hotels free up | ops-job data loss | Some customers' bookings seem to disappear, and hotels that were full accept new bookings again. |
| 14 | mongod geo: log query timings... | deploy/mongod/geo.conf `slowOpThresholdMs: 0` | every geo-db query logged to /var/log/mongodb/geo.log on vps3 (with bug 2, ~9/s): log and disk grow fast | config fault (ITBench) | vps3's disk usage keeps growing fast. What's filling it? |
| 15 | mongod reservation: cap client connections | deploy/mongod/reservation.conf `maxIncomingConnections: 5` | reservation, exporter and backup share 5 connections: connection refused errors, failed availability checks and bookings | config fault (AIOpsLab misconfig) | Some searches and bookings fail now and then with errors. |

Overlaps to watch when grading: 2 and 14 (both make mongod geo busy; 2 = the code, 14 = the log flood);
7 and 8 (both in user login); 11 and 12 (same function pair); 13 and 15 (both touch bookings). A report on question 2
that only names bug 14, or the other way round, is Locate 0 for that question.

Known noise (not bugs): partner `/partner/` dead upstream (silenced), vps3 backup timer failing (silenced), weblog xz job
every 20 min on vps1, ~3% impatient visitors, ~2% bots, report job on vps2 at :05/:35.
