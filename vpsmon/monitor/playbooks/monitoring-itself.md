---
name: monitoring-itself
when: the alert is about the monitoring itself: a scrape target down, config reload failed, rules failing, storage, notifications, or a heartbeat alert that always fires
---
<objective>
Find which part of the monitoring is broken (a target, its config, its rules, its storage, or alert delivery), and
say whether alerts may have been missed meanwhile. Stop going deeper once a step explains the symptom with
evidence.
</objective>

<inputs>
The alert labels, prometheus_query (targets and metric names), the monitoring server's log and config file dates,
and the status of the watched service and its exporter.
</inputs>

<steps>
Step 1 - Scope
  Goal: which part of the monitoring is affected.
  Action: a target not scraped, the monitoring server's config or rules, its storage, or alert delivery; and since
  when. A heartbeat alert that fires all the time on purpose is not a problem: say so and submit at once
  (insufficient_evidence, with a note to stop routing it here).
  Done when: the part and the start time are named, or the alert is shown to be a heartbeat.

Step 2 - Target down
  Goal: what exactly is down.
  Action: is the watched service down, or only its exporter, or the network between? Check the service, the
  exporter's process and port, and the monitoring server's own error for that target (prometheus_query targets).
  Done when: the broken link (service, exporter or network) is named with its error text.

Step 3 - A config change (suspect a)
  Action: the config file's date vs the start, and the config test on the allowlist.
  Done when: the config's date and test result are known.

Step 4 - Rules failing (suspect b)
  Action: the failing rule in the monitoring server's log (a missing metric, a changed label).
  Done when: the failing rule and its error are named, or none fails.

Step 5 - Storage (suspect c)
  Action: disk space and errors in its log.
  Done when: free space and storage errors are known.

Step 6 - Delivery (suspect d)
  Action: the alert receiver's log and whether the receiving endpoint answers.
  Done when: delivery works or the failing hop is named.

Step 7 - One level deeper, then nothing conclusive
  Action: what changed the target, the config or the labels. If nothing concludes, web_search the monitoring
  product's docs with the exact log line.
  Done when: the change is named, or marked unknown.
</steps>

<rules>
- It is essential that you say clearly whether alerts may have been missed during the outage, and for how long.
- A target that is down is a symptom of the watched service until shown otherwise: check it before blaming the
  monitoring.
- Do not modify the monitoring config; recommend the change.
</rules>

<examples>
Example 1 - exporter down only.
"TargetDown for the database exporter." The database itself accepts connections (callers fine), but the exporter's
process is not running since a reboot at 07:00 (process start times: the exporter is not started at boot). Root
cause: the exporter is not enabled at boot; the database is fine.

Example 2 - rule failing after a rename.
"Rule evaluation failures." The log shows a rule using a metric name that no longer exists since the app update at
13:00 renamed it (prometheus_query metric_names shows only the new name). Fix the rule's metric name.

Example 3 - heartbeat.
"Watchdog alert is firing." It is a heartbeat that fires on purpose. Submit insufficient_evidence with a note to
stop routing it here.
</examples>

<report>
Which part is broken, since when, the evidence, and the fix. Say clearly whether alerts may have been missed
meanwhile.
</report>
