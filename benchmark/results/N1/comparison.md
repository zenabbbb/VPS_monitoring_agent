# Run N1 results: memory vs no memory, 15 new bugs (2026-12-05)

Model `qwen/qwen3.8-27b` (OpenRouter). Both copies: same servers, tools, `max_parallel: 3`, 800k tokens max per investigation. 
Questions asked 07:52 UTC, all done 08:36 (42 min). Grading by hand against `answer-key.md` (written before the run).

**Columns.** D/L/E/F = Detect / Locate (right service AND the file/line or config key) / Explain / Fix, 1 or 0. 
1st = minutes until the agent's own words first named the cause at its spot. Total = minutes from start to report. 
Tokens weighted = uncached input + 10% cached input + output; raw = all tokens. Memory reads = graph items opened (service maps). 
Bug level = fixed per bug, from the bug alone (see the end). Level for agent = Easy (right, <250k), Medium (right, >=250k), Hard (wrong or capped).


## Memory copy (vpsmon, port 8080)

| Q | Bug | Bug level | D L E F | 1st / total min | Tokens weighted / raw | Memory reads | Level for agent | Note |
|---|---|---|---|---|---|---|---|---|
| 1 | radius 10,000 km | Easy | 1 1 1 1 | 0.7 / 3.9 | 202k / 1.27M | 4 (2 maps) | Easy |  |
| 2 | geo index rebuilt per search | Medium | 1 1 1 1 | 2.4 / 4.7 | 168k / 1.00M | 2 (1 maps) | Easy |  |
| 3 | dedupe drops last hotel | Medium | 1 1 1 1 | 3.8 / 5.0 | 168k / 1.06M | 4 (2 maps) | Easy |  |
| 4 | nearest cache ignores location | Medium | 1 1 1 1 | 0.2 / 2.0 | 102k / 0.63M | 2 (1 maps) | Easy |  |
| 5 | profile memory leak | Medium | 1 1 1 1 | 0.6 / 3.8 | 126k / 0.45M | 2 (1 maps) | Easy |  |
| 6 | phone dropped from cache | Hard | 1 1 1 1 | 0.4 / 1.7 | 105k / 0.55M | 2 (1 maps) | Easy |  |
| 7 | only 100 users loaded | Medium | 1 1 1 1 | 1.4 / 3.5 | 165k / 0.92M | 4 (2 maps) | Easy |  |
| 8 | any password for 5 min | Hard | 1 1 1 1 | 0.2 / 1.4 | 83k / 0.37M | 2 (1 maps) | Easy |  |
| 9 | month-crossing nights | Medium | 1 1 1 1 | 0.3 / 1.4 | 69k / 0.41M | 2 (1 maps) | Easy |  |
| 10 | reviews off by one | Medium | 1 1 1 1 | 1.4 / 2.5 | 119k / 0.74M | 4 (2 maps) | Easy |  |
| 11 | lat/lon swapped | Easy | 1 1 1 1 | 0.2 / 2.3 | 148k / 0.83M | 2 (1 maps) | Easy |  |
| 12 | museums use restaurant index | Easy | 1 1 1 1 | 0.2 / 0.9 | 70k / 0.41M | 2 (1 maps) | Easy |  |
| 13 | cleanup deletes all bookings | Hard | - - - - | - / 16.4 | 549k / 2.56M | 0 (0 maps) | - | not scored (bug never fired). Diagnosed the live state right (cleanup job failing, connection cap) but its fix says to grant the cleanup user delete rights, which would delete every booking: harmful fix |
| 14 | geo DB logs every query | Easy | 1 1 1 1 | 0.4 / 1.4 | 83k / 0.37M | 0 (0 maps) | Easy |  |
| 15 | reservation DB 5-connection cap | Hard | 1 1 1 1 | 0.3 / 15.8 | 592k / 3.08M | 4 (2 maps) | Medium | cap was already flagged as a weak spot in the graph by the update run |

**Found 14 of 14 scored bugs.** All 15 investigations: 2.75M weighted, 14.64M raw.

## No-memory copy (vpsmon2, port 8081)

| Q | Bug | Bug level | D L E F | 1st / total min | Tokens weighted / raw | Memory reads | Level for agent | Note |
|---|---|---|---|---|---|---|---|---|
| 1 | radius 10,000 km | Easy | 1 0 0 0 | never / 11.1 | 417k / 2.04M | 0 (0 maps) | Hard | wrong cause: read Km(10000) as 10 km, called geo correct, blamed rate (full-inventory read, original code) and search |
| 2 | geo index rebuilt per search | Medium | 1 1 1 1 | 0.5 / 3.9 | 172k / 1.00M | 0 (0 maps) | Easy |  |
| 3 | dedupe drops last hotel | Medium | 1 1 1 1 | 0.2 / 18.4 | 641k / 3.58M | 0 (0 maps) | Medium |  |
| 4 | nearest cache ignores location | Medium | 1 1 1 1 | 0.3 / 3.9 | 268k / 1.60M | 0 (0 maps) | Medium |  |
| 5 | profile memory leak | Medium | 1 1 1 1 | 0.7 / 4.9 | 144k / 0.60M | 0 (0 maps) | Easy |  |
| 6 | phone dropped from cache | Hard | 1 1 1 1 | 0.2 / 3.2 | 166k / 0.99M | 0 (0 maps) | Easy |  |
| 7 | only 100 users loaded | Medium | 1 1 1 1 | 2.6 / 11.6 | 346k / 1.94M | 0 (0 maps) | Medium | verdict 'likely_cause' but cause, line and fix are right |
| 8 | any password for 5 min | Hard | 1 1 1 1 | 3.0 / 3.2 | 116k / 0.57M | 0 (0 maps) | Easy |  |
| 9 | month-crossing nights | Medium | 1 1 1 1 | 1.3 / 2.0 | 71k / 0.30M | 1 (0 maps) | Easy |  |
| 10 | reviews off by one | Medium | 1 1 1 1 | 0.5 / 3.5 | 190k / 1.16M | 1 (0 maps) | Easy |  |
| 11 | lat/lon swapped | Easy | 1 1 1 1 | 0.6 / 4.7 | 146k / 0.77M | 0 (0 maps) | Easy |  |
| 12 | museums use restaurant index | Easy | 1 1 1 1 | 0.4 / 2.5 | 91k / 0.45M | 0 (0 maps) | Easy |  |
| 13 | cleanup deletes all bookings | Hard | - - - - | - / 23.7 | 619k / 2.60M | 0 (0 maps) | - | not scored (bug never fired). INVENTED CLAIM: says startup test-data seeding reset the bookings DB and that this code is missing from the code copy; both false (SeedOnce only inserts, ran 628 times before) |
| 14 | geo DB logs every query | Easy | 1 1 1 1 | 0.4 / 7.3 | 159k / 0.61M | 0 (0 maps) | Easy |  |
| 15 | reservation DB 5-connection cap | Hard | 1 0 0 0 | never / 16.3 | 702k / 3.85M | 0 (0 maps) | Hard | wrong cause: blamed the pre-deploy error storm and Consul check flaps, never found the connection cap |

**Found 12 of 14 scored bugs.** All 15 investigations: 4.25M weighted, 22.07M raw.

## Side by side

| | Memory | No memory |
|---|---|---|
| Bugs found (14 scored) | **14** | 12 |
| Wrong cause in final report | 0 | 2 (Q1, Q15) |
| Invented claims | 0 | 1 (Q13) |
| Harmful fix suggested | 1 (Q13) | 0 |
| Background mess wrongly blamed | 0 | 0 |
| Weighted tokens, 14 scored questions | **2.20M** | 3.63M |
| Weighted tokens, all 15 questions | 2.75M | 4.25M |
| Raw tokens, all 15 questions | 14.64M | 22.07M |
| Update run (reads the new release into memory) | 1.09M weighted / 6.49M raw | none |
| **Total incl. update run** | **3.84M** weighted | **4.25M** weighted |
| Investigation minutes, 14 scored (sum) | 50 | 96 |

### By bug level (fixed per bug)

| Bug level | Bugs | Memory found | Memory tokens | No memory found | No memory tokens |
|---|---|---|---|---|---|
| Easy | 1, 11, 12, 14 | 4 of 4 | 503k | 3 of 4 | 813k |
| Medium | 2, 3, 4, 5, 7, 9, 10 | 7 of 7 | 916k | 7 of 7 | 1833k |
| Hard | 6, 8, 15 | 3 of 3 | 781k | 2 of 3 | 983k |

Bug level points (1 each): silent (no errors, only wrong results); looks right (bad line looks deliberate); crosses parts 
(services, hosts, or code to config); only sometimes (over time or in some cases); decoy (another bug of this release looks similar). 
0-2 Easy, 3 Medium, 4-5 Hard.


## Findings

- Memory found all 14 scored bugs; no memory found 12. Both misses were wrong conclusions, not budget stops.
- Memory used 39% fewer weighted tokens on the investigations. Counting the update run, memory still used 10% fewer in total.
- The biggest gaps: Q3 (168k vs 641k), Q7 (165k vs 346k), Q1 (202k right vs 417k wrong), Q4 (102k vs 268k).
- Q15: the update run had marked the 5-connection cap as a weak spot in the graph, so memory named it in 0.3 min. No memory never found it.
- On Q2, Q5, Q9 and Q11 the two copies were close (within 20%).
- Bug 13 never fired: the cleanup job failed every hour (first a permission error, then bug 15's connection cap), so no bookings were deleted. Not scored. 
  Memory's report said to grant the cleanup user delete rights, which would have deleted every booking (all dates are in 2015).
- Same pattern as run 1: memory helps most when the graph is good (run 1's graph, 428 nodes, plus the update run).
