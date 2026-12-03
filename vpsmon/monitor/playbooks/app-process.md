---
name: app-process
when: the application itself errors (exceptions, 5xx), crashes or restarts, hangs, or is slow
---
<objective>
Find why the application errors, crashes, hangs or is slow, down to the code path (file:line) and what triggers
it. Stop going deeper once a step explains the symptom with evidence.
</objective>

<inputs>
The trigger (alert or question) with its time window, the app's logs (read_log), request and resource metrics
(promql), the code copy, and the memory map for what the app calls.
</inputs>

<steps>
Step 1 - Scope the symptom
  Goal: know what users see, where, and since when.
  Action: which endpoints or features, since when (read_log mode=count on the errors, or request metrics in
  promql), all requests or some.
  Done when: you can state "these requests fail at this rate since HH:MM".

Step 2 - Is it running
  Goal: rule the process in or out.
  Action: its processes, the process manager's status, restarts and their times, out-of-memory kills
  (`journalctl -k`). If it died: the last lines of its log before each exit, and why.
  Done when: you know it is up, or when it stopped and what shows why (or "unknown").

Step 3 - Errors (suspect a)
  Goal: the most frequent error shape that started at or just before the symptom.
  Action: read_log level=error mode=patterns over the window; read full examples (context=2) and follow the stack
  trace into the code (file:line).
  Done when: the error is traced to a file:line, or no error matches the symptom start.

Step 4 - What it calls (suspect b)
  Goal: find out whether the cause is behind the app.
  Action: if the error comes from a database, cache, queue or outside service, that part is the next suspect;
  load its playbook.
  Done when: the called part is cleared, or its playbook is loaded.

Step 5 - Resources (suspect c)
  Goal: rule resource exhaustion in or out.
  Action: memory growth (a leak), CPU, file descriptors, threads, the worker pool exhausted.
  Done when: each resource has a value from this investigation.

Step 6 - Config and environment (suspect d)
  Goal: rule a bad setting in or out.
  Action: a setting, an environment variable (by name only) or a file the app reads changed or is missing.
  Done when: the relevant settings are checked, or none relates to the error.

Step 7 - Something changed just before (suspect e)
  Action: a deploy, a dependency update or a config change: load after-change.
  Done when: the changes in the window are connected to the failure or ruled out.

Step 8 - One level deeper
  Goal: why this code path fails now and not before.
  Action: input, data, a changed dependency, load.
  Done when: you can state the trigger of the failure.

Step 9 - Nothing conclusive
  Action: for an error raised inside a framework or library, find the library and its version, and web_search its
  issue tracker with the exact error text (a hint, never evidence).
  Done when: the hint is confirmed here, or marked unverified.
</steps>

<rules>
- It is essential that the error you blame started at or before the symptom. A frequent error that started
  later is a consequence.
- Read the code at the file:line from the trace before you describe what it does.
- Several causes possible? List them all instead of picking one.
</rules>

<examples>
Example 1 - exception from a code path.
"/checkout returns 500 since 11:20." read_log patterns: 412 times "KeyError: 'currency'" from 11:19, raised at
checkout/pricing.py:57, which looks up 'currency'; the app's files are dated 11:15. Process up, memory flat.
Root cause: the new lookup assumes a field that old carts lack.

Example 2 - resource leak.
"The app restarts every few hours." journalctl -k shows out-of-memory kills at 02:11, 05:40, 09:02. promql memory
of the app grows steadily after each start. No errors in the log before each exit. Report: likely_cause, a memory
leak; the code location is unknown, so say so.

Example 3 - the cause is behind the app.
"Pages time out." The app log shows "connection timed out" to its data store from 14:30. The app code is fine;
load that part's playbook.
</examples>

<report>
The error, where it is raised (file:line), what triggers it, since when, how many users or requests are affected,
and the fix.
</report>
