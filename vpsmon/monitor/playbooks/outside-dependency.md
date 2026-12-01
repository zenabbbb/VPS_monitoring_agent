---
name: outside-dependency
when: calls to something outside the app fail (an outside API, mail delivery, DNS, a storage service), or a TLS certificate is expired, invalid or about to expire
---
<objective>
Find why calls to something outside the app fail: a wrong target, DNS, TLS, credentials, limits, or the other side
being down. Stop going deeper once a step explains the symptom with evidence.
</objective>

<inputs>
The error lines and the code that makes the call, the app's configuration (names only), public certificates, the
logs, and the memory map (which services call which outside APIs).
</inputs>

<steps>
Step 1 - Scope the symptom
  Goal: which calls fail and how.
  Action: which calls fail, to which host and port (the error lines and the code that makes the call), the exact
  error (refused, timeout, DNS, TLS/certificate, authentication, rate limit, quota), since when.
  Done when: host, port, error text and start time are written down.

Step 2 - Is the other side reachable from here
  Goal: what is configured vs what exists.
  Action: what the app is configured to call (its config or environment, not guessed), whether anything listens
  there if it is local (`ss -ltnp`), earlier successful calls in the logs.
  Done when: the configured target is known, and the last successful call time is found, or none.

Step 3 - Wrong target (suspect a)
  Action: the configured host, port or URL is wrong, or points to something not installed or not running.
  Done when: the target is confirmed right or wrong.

Step 4 - DNS (suspect b)
  Action: the name doesn't resolve (/etc/resolv.conf, DNS errors in the logs).
  Done when: resolution works or fails with an error.

Step 5 - TLS (suspect c)
  Action: a certificate expired or untrusted on either side, or the program can't read the trust store it is told
  to use (which file, who may read it). A certificate that will expire soon: find what should renew it (a
  scheduled renewal job or timer: see scheduled-jobs), when it last ran and its error, and whether the server was
  reloaded after a renewal (the file's date vs the server's start time). Read only public certificates, never
  keys.
  Done when: the certificate's dates and the renewal state are known.

Step 6 - Credentials (suspect d)
  Action: an expired or changed key or password (by name only: never read the secret).
  Done when: the error type (authentication) is confirmed or ruled out.

Step 7 - Limits (suspect e)
  Action: rate limits or quotas (HTTP 429, "quota exceeded"): how often the app calls, and why it went up.
  Done when: the call rate and the limit error are compared.

Step 8 - The other side is down or slow (suspect f)
  Action: verdict infrastructure or the provider, with the evidence.
  Done when: the evidence is shown, or this suspect is ruled out.

Step 9 - One level deeper, then nothing conclusive
  Action: why the app's setting or environment is what it is (where it is set, what changed it). If nothing
  concludes, web_search the client library's or the provider's docs with the exact error text.
  Done when: the setting's origin is named, or marked unknown.
</steps>

<rules>
- It is essential that you never read private keys or secret values; certificates' public dates are enough.
- The target comes from the config, not from a guess.
- Say who must act (our team, or the provider) in the recommendation.
</rules>

<examples>
Example 1 - our own certificate expired.
"Customers see a certificate warning on our site since 00:00." The site's public certificate end date is the
previous day 23:59; the renewal timer's last run failed with a permissions error at 02:00 two days ago (see its
log). Root cause: our renewal job failed, so our certificate expired; fix its permission and reload the server.

Example 1b - the provider's certificate expired.
"Payments fail with 'certificate has expired' since 00:00." The error comes from our call to the payment host; the
public certificate that host presents ended the previous day 23:59, and our own certificates and trust store are
fine. Verdict infrastructure: the provider must renew it; we can only report it to them.

Example 2 - quota exceeded.
"Emails are not sent; the provider answers 429." The call rate went from 50 to 900 per hour at 10:00 after a
loop in the notification code (file:line). Root cause: the loop exceeds the quota.

Example 3 - the provider is down.
"The map API times out." Our DNS and network are fine, other outside calls work, only that host times out from
every server. Verdict infrastructure (the provider), evidence: the timeouts and the working comparison calls.
</examples>

<report>
Which calls, to where, the exact error, the cause, since when, the impact on users, and the fix.
</report>
