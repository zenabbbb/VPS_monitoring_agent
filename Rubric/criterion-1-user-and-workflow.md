## 1. User and workflow

**User.** Small businesses (e.g. a food shop with a website) and early startups that run their app on one or a few
VPSes, with no engineering team and no on-call engineer. When something breaks, someone debugs by hand, often by
pasting logs into ChatGPT.

**Task.** Find the cause of a production problem and get a report with the cause, the evidence and the fix.

**Two kinds of user, each served on its own terms.** The system works with any model through LiteLLM
(`vpsmon/llm.py:3-5`), so it fits the setup a company already has:

| | User A: already uses a hosted model (e.g. Claude, OpenAI) | User B: privacy-first, already runs a local model (e.g. Qwen) |
|---|---|---|
| Today | Pastes logs into the chat by hand | Same, with a smaller local model |
| Gain | Investigations run by themselves, with a plan, playbooks and checked evidence | The same guidance lifts a smaller model; everything stays in-house |
| Privacy | Secret files are never read; secrets in output are masked; forum searches remove URLs, IPs, hosts and emails (`vpsmon/monitor/forums.py:39-62`) | Model, safety check (self-hosted OpenJev, or code checks only with `jev.enabled: false`, `vpsmon/config.py:79`) and data all stay local |

**How often it happens and what it costs.**
[New Relic 2024 Observability Forecast](https://newrelic.com/sites/default/files/2024-10/new-relic-2024-observability-forecast-report.pdf)
(1,700 respondents; small = 1–100 employees):

- Small organizations had the most outages: median **410 a year** (large 234, midsize 183).
- They spent the most time on them: **163 hours a year detecting** and **167 hours resolving** outages.
- They had the most downtime: median **372 hours a year, about 16 days**.
- Finding out without monitoring costs more: teams that learn about outages without monitoring tools (45% of
  respondents) had **366 outages a year vs 114**, and spent **240 vs 63 hours** fixing them.

**Who already uses AI to debug.**
[DORA 2024](https://services.google.com/fh/files/misc/2024_final_dora_report.pdf) and
[Stack Overflow 2025](https://survey.stackoverflow.co/2025/ai):

- 56.1% rely on AI for debugging; chatbots are the most common way they use AI (78.2%). People in smaller
  organizations rely on AI more than people in larger ones (DORA).
- 84% use or plan to use AI tools, but 46% distrust its accuracy and 76% don't plan to use it for deployment and
  monitoring (Stack Overflow).
- The gap we fill: people already debug with AI but don't trust it for operations. Our answer is read-only access,
  checked evidence and a stated confidence.

**Today's workflow, traced.**

- **Real case:** [Healthchecks.io post-mortem](https://blog.healthchecks.io/2025/05/post-mortem-database-outage-on-april-30-2025/).
  A one-person operator was alerted while "at a playground with kids, about 15 minutes away", reset the server by
  hand after about 30 minutes down, and never confirmed the cause.
- **Our test:** on bug C7 (a 300 ms write timeout that cuts off slow logins and bookings, so customers see "Bad
  Gateway"), a plain AI coding agent using Qwen3.8 27B spent 17.3 minutes and 8.5M tokens and blamed VM restarts as
  the main cause. Our system, with the same model and the same customer question, found the timeout in 11 minutes
  using 3.15M tokens (1.32M investigation + 1.83M memory update)
  ([results](https://github.com/zenabbbb/VPS_monitoring_agent/blob/hotel-test-roundd-c/testing/hotel-round-c/README.md)).
