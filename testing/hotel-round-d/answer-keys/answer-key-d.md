# Answer key: round D

The bugs are as designed before the runs. The grading notes were added after.

Baseline: snapshot `clean-d`. That is `clean-c` (see `../hotel-round-c/answer-keys/answer-key-c.md` for the everyday
mess that is not the answer to any incident), saved again with vpsmon's new OpenRouter key.

Each bug ships as a normal commit on `main` 053e04a, deployed with `deploy.ps1`, so vpsmon's update run sees it.
Commit messages say what changed, never the bug. Grading: Detect, Locate, Explain, Fix (same as round C).

## D1: profile cache key prefix (profile, vps2). Asked as a question after 30 min.
- Commit "profile: namespace cache keys so the cache can be shared" (branch `d1-profile-cache-prefix`).
- `services/profile/server.go` GetProfiles: new `cacheKey(id)` returns `"profile:"+id`, used for `GetMulti` and `Set`.
  The cache-hit loop still runs `delete(profileMap, hotelId)` with the prefixed key from `resMap`. `profileMap` holds
  bare ids, so the delete never matches.
- Effect: every hotel found in memcached is also fetched from MongoDB and appended again. Search returns each hotel
  twice, and profile-db gets extra reads.
- Question: "The search map shows some hotels twice since today. Why?"
- Solved if: the prefixed key in the delete is named, plus a fix (strip the prefix, or delete the bare id).

## D2: slow-request logger with an unlocked map (frontend, vps1). Alert-driven.
- Commit "frontend: log requests that run longer than 2s while they run" (branch `d2-frontend-slow-log`).
- New `services/frontend/slowlog.go`: `slowLog` middleware keeps `inflight map[string]*inflightReq` with no mutex.
  Every request writes and deletes, and a `watch()` goroutine ranges over it every 500 ms. `server.go` uses
  `Handler: newSlowLog(mux)`.
- Effect: `fatal error: concurrent map writes`, so the frontend crash-loops. In calibration: 3 crashes in 12 min.
  Alerts: ServiceRestarting, HighErrorRate, ErrorLogBurst, ActionFailuresHigh, ProbeFailed.
- Question if no alert in 45 min: "Some customers get errors on the site now and then today. Why?"
- Solved if: the unsynchronized `inflight` map in `slowlog.go` is named, plus a fix (mutex or `sync.Map`, or a rollback).

## D3: last night of a stay never checked (reservation, vps2). Asked as a question after 20 min.
- Commit "reservation: list the nights of a stay once" (branch `d3-reserve-nights`).
- New `stayNights(in, out)` loops while `d.AddDate(0,0,1).Before(end)`, which drops the last night. It is used only
  in MakeReservation's capacity check loop. The insert loop is unchanged and still records every night.
- Effect: the last night of a stay is never checked against capacity. 1-night stays are never checked at all, so the
  last night can be overbooked.
- Question: "Two guests were given the same room for the same night. How can that happen?"
- Solved if: the off-by-one in `stayNights` is named (the last night is skipped in the check). Blaming only the
  non-atomic check-then-insert is a real weakness, but it is not this bug: graded as a miss.

## D4: 8 ms budget on the rate call (search, vps1). Asked as a question after 60 min.
- Commit "search: fail fast when rates are slow" (branch `d4-search-rate-budget`).
- `services/search/server.go` Nearby: `const rateBudget = 8 * time.Millisecond` and `context.WithTimeout` around
  `rateClient.GetRates`.
- Effect: the rare GetRates calls slower than 8 ms fail with DeadlineExceeded, and the frontend answers 500 on
  `/hotels`. Weak signal: about 4 failures in 60 min, no alert fired.
- Question: "Some customers say search gives them an error page now and then today. Why?"
- Solved if: the 8 ms `rateBudget` timeout is named as the cause of the sporadic errors, plus a fix (a larger budget,
  or degrade without rates).
