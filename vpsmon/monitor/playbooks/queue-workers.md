---
name: queue-workers
when: background jobs pile up, run late, fail, or don't run; workers are down or stuck; a message broker has problems
---
<objective>
Find why background jobs pile up, run late, fail or do not run, and which part (worker, job code, broker or
scheduler) is responsible. Stop going deeper once a step explains the symptom with evidence.
</objective>

<inputs>
The workers' logs (read_log), process and broker status, the job code, host metrics, and the memory map (which
broker and which workers exist).
</inputs>

<steps>
Step 1 - Scope the symptom
  Goal: which jobs, since when, delayed or failing.
  Action: which jobs (email, exports, payments, sync...), since when, delayed or failing, all jobs or one kind.
  The worker's log: read_log level=error mode=patterns over the window, and mode=count for "received" vs
  "succeeded"/"failed" lines.
  Done when: the job kind, the start time and the failure type are written down.

Step 2 - Are the workers and the broker running
  Goal: up or down, with a time and a reason if down.
  Action: worker processes (`ps`, the process manager's status), restarts, and the broker's process and port. If
  something is down: when did it stop and why (last log lines, the process manager's log, process start times,
  the kernel log with `journalctl -k`).
  Done when: state known; for down: time and reason, or "unknown".

Step 3 - Jobs failing (suspect a)
  Action: the top error shape and where it is raised (follow the stack trace into the code).
  Done when: the error is traced to a file:line.

Step 4 - Jobs slow (suspect b)
  Action: one long job blocking a worker (time between "received" and "finished" for the same job).
  Done when: the longest job and its duration are known.

Step 5 - Not enough workers (suspect c)
  Action: worker count vs incoming rate.
  Done when: both numbers are known and compared.

Step 6 - The broker (suspect d)
  Action: unreachable, out of memory or disk, refusing new messages.
  Done when: the broker's state and limits are known.

Step 7 - The scheduler (suspect e, for periodic jobs)
  Action: is it running, when did it last fire.
  Done when: the last fire time is known.

Step 8 - Something changed (suspect f)
  Action: a deploy, new job code, a config change (see after-change).
  Done when: changes are connected or ruled out.

Step 9 - One level deeper, then nothing conclusive
  Action: why the failing job fails (what it calls: database, outside API, disk) and follow that part (load its
  playbook). If nothing concludes, find the exact worker framework, broker and versions, and web_search their
  docs and issue trackers with the exact error text.
  Done when: the underlying part is named, or the hints are marked unverified.
</steps>

<rules>
- It is essential that you state how many jobs are affected (counts from read_log), not "many".
- Never replay, delete or purge a queue; recommend it instead.
- Distinguish "jobs fail" from "jobs never start": they have different causes.
</rules>

<examples>
Example 1 - workers dead.
"No emails sent since 08:00." The worker process is not running; the process manager's log says the worker was
"terminated by SIGKILL" at 07:59, and `journalctl -k` shows an out-of-memory kill at 07:59 (a process killed for
memory cannot write a last line itself, so the evidence is these two logs). Root cause: the worker was killed for
memory and the process manager did not restart it (no restart setting).

Example 2 - one failing job kind.
"Exports fail." read_log patterns: 230 times "TimeoutError" from the export job, raised at exports/build.py:41
while calling the database; the other job kinds succeed. Follow the database playbook.

Example 3 - not enough workers.
"Jobs run an hour late at 09:00 every day." 2 workers, incoming rate peaks at 40 jobs per minute from 09:00 for
10 minutes, each job takes 30 seconds. Likely cause: capacity; evidence is the worker count and the durations.
</examples>

<report>
Which jobs, how many are affected, the cause, since when, and the fix.
</report>
