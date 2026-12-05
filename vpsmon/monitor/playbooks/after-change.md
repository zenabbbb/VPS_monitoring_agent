---
name: after-change
when: the problem started right after a deploy, a config change, a package update, a migration or a restart
---
<objective>
Decide whether a change caused the problem. Find the change nearest to the first error, connect it to the failing
code path, and either prove it or rule it out.
</objective>

<inputs>
The symptom start time from the trigger, the failing path (error line or stack trace), the code copy (git_log /
git_diff), the servers (file dates, process start times), and the logs (read_log).
</inputs>

<steps>
Step 1 - List the changes near the start time
  Goal: a complete list of candidates, newest first.
  Action: code (git_log on the code copy, git_diff between the snapshots around the start), config files
  (`find <config folders> -newermt '<time>' -type f`, `stat -c '%y %n' <file>`, and a backup or earlier copy to
  compare with, if one exists), packages (their install times), restarts (process start times, the process
  manager's log).
  Done when: every change in the window is listed with its time and where it is.

Step 2 - Find when the errors really start
  Goal: the exact first-error time.
  Action: read_log mode=count over a wide window around the symptom, so the first bucket with errors is visible.
  Done when: you can say "the first error is at HH:MM".

Step 3 - Check the timing
  Goal: keep only the changes that can be the cause.
  Action: a change can only be the cause if it comes just before or with the first error. Compare each candidate's
  time with the first-error time.
  Done when: each candidate is marked "before the errors" or "after the errors".

Step 4 - Connect the change to the failure
  Goal: show that the failing path touches what changed.
  Action: take the failing path (from the stack trace or log line) and check whether it uses the changed code, a
  changed setting, a new dependency version, or a migrated table.
  Done when: each remaining candidate is linked to the failing path with a file:line or a setting name, or is
  dropped.

Step 5 - Rule out or go deeper
  Goal: a verdict on the change.
  Action: rule the change out when the errors started before it or the failing path does not touch it. For a new
  dependency version, web_search its changelog and issue tracker with the version and the error text (a hint to
  check here, never evidence).
  Done when: one change is shown as the cause, or all are ruled out with the reason.
</steps>

<rules>
- It is essential that a change is called the cause only if it comes before or with the first error AND the failing
  path touches it. Closeness in time alone is "possible", not "root_cause".
- Say "unknown" for a change time you could not read (do not estimate it).
- Use file dates and process start times as evidence; quote the line or value that shows them.
</rules>

<examples>
Example 1 - code deploy (cause found).
Symptom: 500 errors on /orders from 10:02. Changes: git_log shows a snapshot at 10:00 changing orders/service.py;
the first-error bucket is 10:02. The stack trace ends in orders/service.py line 88, inside the changed function,
which now reads a field the old rows do not have. Verdict: root_cause, with the diff hunk and the trace line.

Example 2 - config change (ruled out).
Symptom: slow pages from 16:40. A config file was edited at 18:05 (stat). Errors started 16:40, before the edit.
The edit is ruled out; go back to the app and its resources.

Example 3 - restart with no code change (cause unknown).
Symptom: queue stopped at 03:15. The only change is a restart at 03:14 (process start time), no deploy, no config
edit. The process manager's log does not say who restarted it. Report: likely_cause "a restart", why it was
restarted = unknown.
</examples>

<report>
The change (what, where, when), the timing against the first error, the link to the failing path (file:line or
setting), why it causes the failure, and the fix or the rollback.
</report>
