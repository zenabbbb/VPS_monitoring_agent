---
name: web-proxy
when: the web server or reverse proxy returns errors (502, 503, 504, 4xx storms), times out, or doesn't answer
---
<objective>
Find why the web server or reverse proxy returns errors or does not answer, and which part behind it fails. Stop
going deeper once a step explains the symptom with evidence.
</objective>

<inputs>
The proxy's access and error logs (read_log), its process and ports, its config (read-only commands), and the
memory map (which upstream apps it forwards to).
</inputs>

<steps>
Step 1 - Scope the symptom
  Goal: the status codes, the rate, and the start.
  Action: status codes and their rate over the window (access log: read_log mode=count with pattern on the
  status), which paths and clients, since when.
  Done when: codes, rate, paths and the start time are written down.

Step 2 - Is it running and listening
  Goal: rule the proxy itself in or out.
  Action: its process, `ss -ltnp` for its ports, its config test (the config-test commands on the allowlist). If
  it is down: when and why it stopped.
  Done when: state known; for down: time and reason, or "unknown".

Step 3 - Read the status code (the code tells where to look)
  Goal: pick the right suspect.
  Action:
   a. 502 / connection refused to the upstream: the app behind it is down or on another port (its error log names
      the upstream address; is anything listening there?);
   b. 504 / upstream timed out: the app is too slow (see app-process);
   c. 500 from the app passed through: the app's own errors (see app-process);
   d. 503 / limits: rate limits, connection limits, the app's worker pool exhausted;
   e. TLS: certificate expired or wrong name (see outside-dependency);
   f. a config change: the config files' dates vs the start of the errors (see after-change).
  Done when: each suspect that fits the codes is checked, with its evidence.

Step 4 - One level deeper
  Goal: follow the request to the part that fails.
  Action: the upstream app, its database, a dependency; load that playbook.
  Done when: the failing part behind the proxy is named.

Step 5 - Nothing conclusive
  Action: find the exact server product and version, and web_search its docs with the exact error log line.
  Done when: the hint is confirmed here, or marked unverified.
</steps>

<rules>
- It is essential that you read the error log line for the failing request, not only the status code: it names
  the upstream and the reason.
- The proxy is often the messenger: confirm that the proxy itself is healthy before blaming it.
- Do not reload or restart the proxy; recommend the change.
</rules>

<examples>
Example 1 - upstream down (502).
"502 on every page since 09:15." The error log: "connect() failed (111: Connection refused) while connecting to
upstream 127.0.0.1:8000". `ss -ltnp` shows nothing listening on 8000; the app process is not running (see
app-process for why it stopped). Root cause: the app is down; the proxy is healthy.

Example 2 - slow upstream (504).
"504 on /reports." The access log shows 120 s on /reports only; the error log says "upstream timed out" from
13:10; the other paths are fast. The app's report endpoint is slow (follow app-process, then the database).

Example 3 - limits (503).
"503 storm from one client." 90% of the 503 responses come from one client address (access log count) hitting the
connection limit; the app itself is healthy. Cause: the client's request rate; recommend a rate limit or blocking
the address (decision for the team).
</examples>

<report>
The error and its rate, which requests, the part that fails behind it, since when, and the fix.
</report>
