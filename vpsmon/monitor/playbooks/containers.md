---
name: containers
when: a container or a pod is down, keeps restarting, is killed for memory, can't start, or the container platform reports a problem
---
<objective>
Find why a container or pod is down, restarting or unhealthy, with the exit reason and the time it first failed.
Stop going deeper once a step explains the symptom with evidence.
</objective>

<inputs>
The container platform's read-only status and list commands, the container's own log (through the platform, with a
time window), the host's kernel log, and the memory map (which service the container belongs to).
</inputs>

<steps>
Step 1 - Scope the symptom
  Goal: which container, since when, in what way.
  Action: which container or pod, which service it belongs to (the memory map), since when, down or restarting or
  unhealthy, one copy or all of them.
  Done when: the container, its service and the start time are written down.

Step 2 - Its state now
  Goal: the state and the exit reason.
  Action: the platform's list and status commands (running, exited, restarting, its exit code, its restart count
  and the time of the last start), read with read-only commands only. If it stopped: when, and why: the exit code
  (137 usually means killed, often for memory; 1 or another number is the program's own error), the last lines of
  its log before each exit, and the host's kernel log for out-of-memory kills.
  Done when: you have state, exit code, restart count, last start time, and the reason or "unknown".

Step 3 - The program fails at start (suspect a)
  Action: a missing setting or environment variable (by name only), a config or secret file not there, a
  dependency it needs at start (database, cache) not reachable: read its log from the start.
  Done when: the first error of the program at start is read.

Step 4 - Limits (suspect b)
  Action: memory or CPU limits set for the container vs what it uses.
  Done when: the limit and the use are both known.

Step 5 - Health checks (suspect c)
  Action: the platform restarts it because a health check fails or times out: read the check, and why it fails.
  Done when: the check and its result are known, or it has none.

Step 6 - The image (suspect d)
  Action: a new image or version deployed just before, or an image that can't be pulled (see after-change).
  Done when: the image tag and its date are compared with the start of the failures.

Step 7 - Storage (suspect e)
  Action: a volume missing, full or not writable; the host's disk (see host-resources).
  Done when: volumes and disk are checked.

Step 8 - The host or the platform (suspect f)
  Action: the node is out of resources, or the platform's own components report errors.
  Done when: the node and platform are checked, or cleared.

Step 9 - One level deeper, then nothing conclusive
  Action: follow what the program inside needed and didn't get (load the playbook of that part). If nothing
  concludes: find the exact platform and its version, and web_search its docs and issue tracker with the exact
  error or event text.
  Done when: the missing need is named, or the hints are marked unverified.
</steps>

<rules>
- It is essential that you use read-only platform commands only; never restart, stop or remove anything.
- Quote the exit code and the last start time; they are the evidence.
- Read environment variable NAMES only, never their values.
</rules>

<examples>
Example 1 - killed for memory.
"The worker container restarts every 20 minutes." Exit code 137, restart count 14, `journalctl -k` shows an
out-of-memory kill of the container's process, and its memory limit is 256 MB while its use reaches 255 MB before
each exit. Root cause: the limit is lower than what the program needs.

Example 2 - fails at start.
"The api container is in a restart loop since the deploy at 12:00." Exit code 1; the first log line at each start
is "cannot connect to the database at db:5432". The database container is down (load its playbook); the api only
reflects it.

Example 3 - unclear.
"A container was gone at 04:00." The platform lists it as exited, exit code 0, no error lines, nobody's name in the
logs. Report: likely_cause "stopped normally by someone or a script", who and why = unknown.
</examples>

<report>
Which container, the state and exit reason with evidence, since when, the cause, and the fix.
</report>
