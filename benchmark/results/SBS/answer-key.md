# Side-by-side run: answer key (written before the run, 2026-12-03 ~20:40 UTC)

Same servers, same release (d220b59), same 6 bugs. Answer key: `../B2/answer-key.md`, unchanged.

Two vpsmon copies on mon run at the same time, on the same live system, with the same settings, model, prompt,
tools, playbooks and code copy. Alertmanager sends every alert to both. Every question goes to both at the same moment.
- mem: the memory built in B2 (L1 graph, L2 maps, summaries, system.md, log suggestions). B2's investigations,
  alerts and cheatsheet notes removed. Cheatsheet starts empty.
- nomem: no memory at all. Cheatsheet starts empty.

Setup: hotel services restarted, Prometheus history, Jaeger traces, Alertmanager send record and logs cleared,
60 min warm-up under silence, db-maintenance job, silences lifted.
Questions (same text as B2): +30 min B, +60 C11, +90 C9, +120 general health review (C5).
Ends: both copies idle after the last question, or 240 min, or 8M tokens combined.
Grade per bug and per copy: detect, locate, explain, fix; tokens, time, tool calls.
