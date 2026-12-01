---
name: host-resources
when: the server itself is short of something: CPU, memory, disk space, disk speed, network, file descriptors, a correct clock, or has hardware errors
---
<objective>
Find which resource is short on the server, who uses it, and what started it. Stop going deeper once a step
explains the symptom with evidence.
</objective>

<inputs>
The host metrics in Prometheus (CPU, load, memory, filesystems, disk IO, network, file descriptors, clock offset;
prometheus_query metric_names shows which exist), read-only commands through ssh_read, and the kernel log.
</inputs>

<steps>
Step 1 - Scope the symptom
  Goal: the resource, the server, and the time.
  Action: which resource, on which server, since when, sudden or slow growth (promql over the window).
  Done when: the resource, server, start time and shape of the curve are written down.

Step 2 - The current state
  Goal: the numbers right now.
  Action: `uptime`, `free -m`, `df -hP`, `df -iP`, `vmstat 1 5`, `ss -s`, `cat /proc/pressure/memory` and
  `cat /proc/pressure/io`, `timedatectl status`, and the kernel log (`journalctl -k`) for out-of-memory kills, IO
  and hardware errors.
  Done when: each resource has a current value.

Step 3 - One process takes it (suspect a)
  Action: top processes by CPU and memory (`ps --sort`), processes stuck on IO (state D).
  Done when: the top users are named with their numbers.

Step 4 - Something grows (suspect b)
  Action: logs or data filling a disk (`du`, the biggest files), memory growing (a leak), connections piling up.
  Done when: the growing thing is named with its size and growth rate, or none grows.

Step 5 - A heavy job at that time (suspect c)
  Action: backups, imports, maintenance, a traffic spike (see scheduled-jobs).
  Done when: jobs in the window are listed, or none ran.

Step 6 - Limits (suspect d)
  Action: per-process limits (open files, memory limits of the service or container).
  Done when: limits and use are compared.

Step 7 - The provider or hardware (suspect e)
  Action: CPU steal, slow disks with no load, kernel hardware errors, clock jumps after a pause. If shown: verdict
  infrastructure, with the numbers.
  Done when: the evidence is shown, or this suspect is ruled out.

Step 8 - One level deeper, then nothing conclusive
  Action: what started the growth or the job (a deploy, a stuck loop, a missing cleanup or rotation). If nothing
  concludes, web_search the kernel message or the error text.
  Done when: the start cause is named or marked unknown.
</steps>

<rules>
- It is essential that every number comes from a command or query in this investigation, with its time.
- Do not delete, kill or clean anything; recommend it instead.
- Distinguish "full" (100% used) from "nearly full": give the percentage and the free amount.
</rules>

<examples>
Example 1 - disk full from logs.
"Disk usage 100% on server 2 since 06:00." `df -hP` shows /var at 100%; `du` shows one app log of 38 GB, growing
since a deploy at 05:30 turned on debug logging; no rotation for that file. Root cause: debug logging with no
rotation.

Example 2 - one process takes all memory.
"Out of memory at 11:50." `journalctl -k` shows the kernel killed the worker; `ps` shows the worker's memory grew
from 400 MB to 6 GB since 09:00 (promql). Likely cause: a leak in the worker; the code spot is unknown.

Example 3 - provider issue.
"Everything on server 3 is slow, load is low." CPU steal is 40% (vmstat), no process is heavy, disk is idle.
Verdict infrastructure: the hosting provider's noisy neighbour; the evidence is the steal number.
</examples>

<report>
The resource, the numbers, who uses it, since when, the cause, and the fix (clean, limit, resize).
</report>
