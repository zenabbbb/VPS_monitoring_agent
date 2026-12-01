---
name: database
when: a database is unreachable, refuses connections, is slow, times out, locks, returns errors, or a replica lags behind
---
<objective>
Find why a database fails its callers, one level down (what filled the connections or the disk, which query is
slow and who runs it). Stop going deeper once a step explains the symptom with evidence, but rule out the next
suspect or two before you conclude.
</objective>

<inputs>
The callers' error lines, the database's own log, host metrics (promql), the code that runs the queries, and the
memory map (which services use it, and whether it has replicas).
</inputs>

<steps>
Step 1 - Scope the symptom
  Goal: the exact failure and who sees it.
  Action: which callers fail, the exact error they get (timeout, connection refused, authentication, too many
  connections, lock wait, read-only, disk full), since when (read_log mode=count on the callers' logs), and
  whether all queries fail or only some.
  Done when: callers, error text, start time and the scope (all or some queries) are written down.

Step 2 - Is it running and reachable
  Goal: up or down, with a time and a reason if down.
  Action: its process, its port or socket (`ss -ltnp`), its own log around the start time. If it is down: find
  when it stopped (its last log lines, process start times, the callers' first errors) and why (a crash, killed
  for memory in `journalctl -k`, stopped by someone or by a restart).
  Done when: state known; for down: time and reason, or "unknown".

Step 3 - Connections (suspect a)
  Action: how many are open vs its limit; on the app side, pool size x processes.
  Done when: open count, limit and the app-side maximum are known.

Step 4 - Resources under it (suspect b)
  Action: free disk space and disk speed, memory, CPU of its host (see host-resources).
  Done when: each resource has a value.

Step 5 - Slow work and locks (suspect c)
  Action: long-running queries or transactions, lock waits, a heavy job running at that time (migration, backup,
  index build, maintenance).
  Done when: the longest-running work and its owner are named, or none exists.

Step 6 - Credentials and config (suspect d)
  Action: a changed password, user, host, port or setting on both sides (file dates; names only, never secrets).
  Done when: the settings on both sides are compared.

Step 7 - Something changed (suspect e)
  Action: deploys, migrations, upgrades, config edits (see after-change).
  Done when: changes are connected to the failure or ruled out.

Step 8 - Replicas (suspect f, only if there are any)
  Action: a replica behind or not following its primary: the lag over time, the network between them, disk and IO
  on the replica, a long query on the replica blocking replay, and whether the primary keeps data around for a
  replica that is gone (which can fill the primary's disk).
  Done when: the lag and its reason are known, or there are no replicas.

Step 9 - One level deeper (five whys)
  Action: what made connections pile up, what filled the disk, which query is slow and who runs it.
  Done when: the next "why" has no evidence.

Step 10 - Nothing conclusive
  Action: find the exact product and version (the memory map, its --version), read its own log for errors you
  don't understand, and web_search its documentation and forums with the exact error text. Use what you find as
  places to look, then confirm them here.
  Done when: hints are confirmed or marked unverified.
</steps>

<rules>
- It is essential that you use read-only queries only, and never read table contents with personal data.
- Check the product's live values before saying a setting is on, off or at its default.
- Name the code that runs a slow query (file:line) when you can find it.
</rules>

<examples>
Example 1 - lock from a migration.
"Writes time out since 14:08." The callers log "lock wait timeout"; a migration started at 14:05 holds a lock on
the orders table (long transaction, owner = the migration user); git_log shows the migration in the 14:00
snapshot. Root cause: the migration's lock.

Example 2 - disk full on the primary.
"The database refuses writes at 02:40." Its log: "no space left on device". `df` shows the data disk at 100%; a
replica that went away at 21:00 left the primary keeping a growing log for it (it grows from 21:00). Root cause:
the abandoned replica's retained data filled the disk.

Example 3 - not enough evidence.
"Occasional slow queries." No slow-query log, connections low, host normal. Report: insufficient_evidence with the
values you read; recommend turning on a slow-query log.
</examples>

<report>
What fails, the evidence, the cause one level down, since when, and the fix.
</report>
