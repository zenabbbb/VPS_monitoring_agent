# B2 without memory: answer key (written before the run, 2026-12-03 17:40 UTC)

Same servers, same release (d220b59), same 6 bugs as B2. The answer key is `../B2/answer-key.md`, unchanged.

What changes: vpsmon's memory is wiped and NOT rebuilt. No Level 1 system map, no Level 2 maps, no service
summaries, no system.md, no log suggestions. The cheatsheet starts empty, as in B2. The code copy, the playbooks,
the prompt and the tools stay the same. The agent still has the code copy; it has no map of it.

Setup: hotel services restarted, Prometheus history and Jaeger traces wiped, logs cleared, 45 min warm-up under
silence, then the db-maintenance job and silences lifted (as in B2).
Questions (same text as B2): +60 min cheapest hotels (B), +90 full hotels (C11), +120 "Too many requests" (C9),
+150 general health review (C5 and anything else).
Ends: 240 min, or when nothing runs after the last question, or at 7M tokens.

Compare with B2 per bug: found or not, tokens, time, tool calls, and whether the answer is right.
