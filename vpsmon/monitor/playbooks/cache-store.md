---
name: cache-store
when: a cache or key-value store (sessions, cache, locks, queues kept in memory) is down, full, refuses clients, or is slow
---
<objective>
Find why the cache or key-value store fails its clients, and which app or kind of key causes it. Stop going
deeper once a step explains the symptom with evidence.
</objective>

<inputs>
The callers' error lines, the store's own log (if it keeps one), its status through allowed read-only commands, the
host metrics (promql), and the memory map (what the apps keep there).
</inputs>

<steps>
Step 1 - Scope the symptom
  Goal: the exact failure and who is affected.
  Action: which apps fail and the exact error (connection refused, timeout, out of memory, read-only, too many
  clients), since when, and what the apps keep there (sessions, cache, locks, a job queue: the memory map and the
  apps' settings say).
  Done when: failing apps, error text and start time are written down.

Step 2 - Is it running and reachable
  Goal: up or down, with a time and a reason if down.
  Action: process, port or socket (`ss -ltnp`), its log if it keeps one. If it is down: when did it stop (the apps'
  first connection errors, its last log line, process start times) and why (a crash, an out-of-memory kill in
  `journalctl -k`, stopped by someone).
  Done when: you have the up/down state, and for down: the time and the reason, or "unknown".

Step 3 - Memory (suspect a)
  Action: its memory limit vs its use; what happens at the limit (evicting keys vs refusing writes).
  Done when: limit, use and the limit behaviour are known.

Step 4 - Clients (suspect b)
  Action: connections vs its limit; clients that never disconnect.
  Done when: the connection count and limit are known.

Step 5 - Saving to disk (suspect c)
  Action: if it persists data, did the last save fail (disk full, permissions)? Some stores refuse writes until a
  save works.
  Done when: the last save result is known, or the store does not persist.

Step 6 - One slow operation (suspect d)
  Action: stores that serve one request at a time are blocked by one slow command: look for it in its status.
  Done when: a blocking operation is found or ruled out.

Step 7 - Something changed (suspect e)
  Action: a restart, a config change, a new app version using it differently (see after-change).
  Done when: changes are connected or ruled out.

Step 8 - One level deeper
  Goal: which app or which kind of key filled it or holds the connections.
  Action: a queue nobody reads, keys that never expire.
  Done when: the heavy app or key pattern is named.

Step 9 - Nothing conclusive
  Action: find the exact product and version, use its own read-only status commands (its docs say which), and
  web_search its docs and forums with the exact error text.
  Done when: hints are confirmed here or marked unverified.
</steps>

<rules>
- It is essential that you read the live values (its status commands) instead of assuming defaults.
- Never read the stored values themselves: they can hold sessions and secrets. Count and size are enough.
- If nothing shows why it stopped, write "unknown".
</rules>

<examples>
Example 1 - memory full, writes refused.
"Logins fail from 09:10: apps log 'out of memory, writes refused'." The store's memory use equals its limit and
its eviction setting is "refuse writes". One key pattern (a job queue) holds most of the memory because a worker
stopped consuming at 08:50. Root cause: the unread queue filled the memory.

Example 2 - store was killed.
"Connection refused from 03:02." Process not running; `journalctl -k` shows an out-of-memory kill at 03:01; process
start time shows it came back at 03:04. Cause: the host ran out of memory; which process took it needs
host-resources.

Example 3 - not enough evidence.
"Slow responses at times." Connections and memory are normal, no slow command seen, no log. Report:
insufficient_evidence with the values you read; recommend turning on its slow-command log.
</examples>

<report>
What fails, the evidence, the cause, since when, which app is affected, and the fix.
</report>
