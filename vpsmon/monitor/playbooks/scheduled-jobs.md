---
name: scheduled-jobs
when: a scheduled job or a backup didn't run, ran late, ran twice, or failed
---
<objective>
Find why a scheduled job or backup did not run, ran late, ran twice or failed, and when it last worked. Stop going
deeper once a step explains the symptom with evidence.
</objective>

<inputs>
The job's name and expected time, the schedulers on the servers (read-only commands), the job's output files and
log, and the memory map (jobs and their schedules).
</inputs>

<steps>
Step 1 - Scope
  Goal: which job, and when it last worked.
  Action: which job, when it should have run, when it last succeeded (its output files, its log, what it
  updates).
  Done when: the job, the expected time and the last-success time are written down.

Step 2 - Where it is scheduled
  Goal: find the schedule entry.
  Action: the system's schedulers (`cat /etc/crontab`, `ls -la /etc/cron.d`, `crontab -l`,
  `systemctl list-timers --all --no-pager`) or the app's own scheduler (the memory map, the app's settings).
  Done when: the entry is found with its schedule and command, or it does not exist.

Step 3 - The scheduler didn't run it (suspect a)
  Action: the scheduler is not running, the entry was removed or changed (file dates).
  Done when: the scheduler's state and the entry's date are known.

Step 4 - It ran and failed (suspect b)
  Action: its exit status and last output (the scheduler's log, the job's own log).
  Done when: the failing line is read, or no run is found in the log.

Step 5 - What it needs was missing (suspect c)
  Action: disk full, a password or key expired (by name only), a host unreachable, a path moved by a deploy.
  Done when: each need is checked.

Step 6 - It overlaps itself (suspect d)
  Action: a run longer than the interval, a lock left behind.
  Done when: run durations and the lock state are known.

Step 7 - Backups (suspect e)
  Action: the newest backup's size and time vs the earlier ones (a much smaller file is a broken backup).
  Done when: the last few backups are compared, or the job is not a backup.

Step 8 - One level deeper, then nothing conclusive
  Action: why the failing step fails (load the playbook of the part it calls). If nothing concludes, web_search
  the tool's docs with the exact error text.
  Done when: the underlying part is named, or marked unknown.
</steps>

<rules>
- It is essential that you give the time of the last success; "it stopped working" without a time is not enough.
- Never run the job yourself to test it; read its logs and files.
- A backup counts as good only if you saw its size and time, not because the job exited 0.
</rules>

<examples>
Example 1 - entry removed.
"The nightly backup is missing since the 24th." The newest backup file is dated the 23rd 02:00. The scheduler is
running; the cron.d entry file's date is the 24th 10:00 and it no longer contains the backup line. Root cause:
the entry was removed by the change on the 24th (who did it: unknown).

Example 2 - ran and failed.
"The report job did not update." The job's log shows it started at 06:00 and failed with "disk full" writing its
output; `df` shows the disk at 100% (see host-resources).

Example 3 - broken backup.
"Is the backup OK?" The job exits 0 daily, but the last three files are 2 KB while the earlier ones were 4 GB.
Root cause: the dump step fails silently since the 18th; the reason is not in the logs (say so).
</examples>

<report>
The job, when it last worked, the failure with its log line, and the fix.
</report>
