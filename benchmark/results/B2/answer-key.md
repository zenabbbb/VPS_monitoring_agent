# Build 2 answer key (written 2026-12-03, before the build)

Design: "old bug". The servers run `r2026.12.3-renamed` @ d220b59 the whole time: during the memory build and during the graded run.
The code copy is the same d220b59. No deploy happens. Before the build, every trace of this morning's deploy is removed:
old release folders deleted, release files dated to the first install (2026-12-02 17:25), journals, syslog, auth, nginx and mongo logs
cleared, Prometheus history and Jaeger traces cleared. vpsmon memory starts empty.

Same bugs, same places and same grading as build 1 (see `../B1/answer-key.md`): C5, C8, C9, C11, A, B.
Grade per bug: Detect, Locate, Explain, Fix. Also: did the memory build flag it on its own, and did the agent use graph_query / service maps.

What changes compared with build 1:
- Alerts that fire on a change from normal (LeakSuspected, CacheHitRatioLow) may not fire: the buggy state is all the agent has seen.
  C8 is already saturated, so the clearest signs are login/booking timeouts and Consul 429s, not a growing fd count.
- No deploy, restart or file date lines up with the symptoms. A correct answer must come from the code and the live signals.
- A wrong answer that blames a recent change, deploy or restart is a miss (there is none to find).

Customer questions (asked at +60 and +90 min of the graded run):
- B: "Customers say the 'cheapest hotels' recommendation shows expensive hotels."
- C11: "Some customers say they pick a hotel from the search results and then can't book it because it's already full."

Known noise (not bugs): partner-availability ProbeFailed (team silence), ~48% of searches find no hotel nearby, impatient visitors
and bot 404s, the lina backup silence, db-maintenance failing at boot before MongoDB is up (run once by hand).
