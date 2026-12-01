"""read_log: the monitoring agent's log reader. The agent fills in fields; vpsmon builds the commands itself (each
still passes the allowlist and Jev through checked_run, and the output is masked).

- Size first: every answer starts with what the log is (size, last write, the times it covers, its time format).
- Time windows: journald and docker filter by time themselves; for plain files vpsmon reads the time on each line
  (logtime.py), finds the window by a byte-offset search, and reads at most CHUNK bytes of it (the newest part
  if the window is bigger).
- A big file with no window, filter or "last" is refused with its size, so the agent narrows the read.
- Lines without their own time (stack traces) belong to the timed line above them.
- Modes: lines (default), count (matches over time), patterns (similar lines grouped and counted), size.
- Output too long keeps its first lines and its end (the newest lines).
"""
from __future__ import annotations

import posixpath
import re
import shlex
from collections import Counter
from datetime import datetime, timedelta, timezone

from ..agent import tools as base
from ..graph import store
from ..ssh import cut_middle
from . import logtime as lt

CHUNK = 2_000_000          # most bytes of a window read in one call
SMALL = 256_000            # a file this small can be read whole without a window or filter
PROBE = 4096               # bytes read at an offset to find the time there
MAX_PROBES = 32
LONG_LINE = 1000           # longer lines are cut
RECORD_LINES = 30          # most lines shown of one record (a timed line and its untimed lines)
GREP_LINES = 20_000        # most matching lines fetched for count/patterns
LEVELS = {"error": r"\b(ERROR|ERR|CRITICAL|CRIT|FATAL|EMERG|ALERT|PANIC|Traceback|Exception)\b|\berror\b|\bfailed\b",
          "warning": r"\b(WARN|WARNING|ERROR|ERR|CRITICAL|CRIT|FATAL|EMERG|ALERT|PANIC|Traceback|Exception)\b"
                     r"|\berror\b|\bfailed\b|\bwarn"}
JOURNAL_LEVEL = {"error": "err", "warning": "warning"}


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.0f} {unit}" if unit == "bytes" else f"{n:,.1f} {unit}"
        n /= 1024
    return str(n)


_DENIED = re.compile(r"permission denied|insufficient permissions|not seeing messages from other users|"
                     r"no journal files were (found|opened)", re.I)


async def _run(ctx, vps: str, argv: list[str] | str, **kw) -> tuple[str | None, str]:
    """Run one command (checked like every server read). Reading a log the login user may not read is retried once
    with 'sudo -n' (remembered per server). Returns (stdout, "") or (None, why)."""
    cmd = argv if isinstance(argv, str) else shlex.join(argv)
    sudo = ctx.__dict__.setdefault("log_sudo", {})
    for attempt in range(2):
        full = ("sudo -n " + cmd) if sudo.get(vps) else cmd
        r, why = await base.checked_run(ctx, vps, full, **kw)
        if r is None:
            return None, why
        err = (r.stderr or "").strip()
        if _DENIED.search(err) and not sudo.get(vps) and attempt == 0:
            sudo[vps] = True
            continue
        grep = " grep " in f" {full} " or full.startswith(("grep", "sudo -n grep"))
        if r.exit_status not in (0, 1) or (r.exit_status == 1 and not grep) or (err and not r.stdout):
            if "password is required" in err or "a terminal is required" in err:
                err += " (the login user may not read this log, and sudo needs a password)"
            return None, f"ERROR running `{full}`: exit {r.exit_status}: {(err or r.stdout)[:400]}"
        return r.stdout, ""
    return None, "ERROR: could not read the log"


async def server_tz(ctx, vps: str) -> timezone:
    cache = ctx.__dict__.setdefault("tz_cache", {})
    if vps not in cache:
        out, _ = await _run(ctx, vps, ["date", "+%z"])
        cache[vps] = lt._tz((out or "").strip(), timezone.utc)
    return cache[vps]


# ---------- records ----------

def _records(text: str, fmt, tz, drop_first_partial: bool = False) -> list[list]:
    """[[time or None, [lines]], ...]: a timed line starts a record; untimed lines join the one above."""
    lines = text.split("\n")
    if drop_first_partial and lines:
        lines = lines[1:]
    if lines and lines[-1] == "":
        lines = lines[:-1]
    if fmt is None:                       # no times: every line is its own entry
        return [[None, [line]] for line in lines]
    out: list[list] = []
    for line in lines:
        t = lt.line_time(line, fmt, tz)
        if t is not None or not out:
            out.append([t, [line]])
        else:
            out[-1][1].append(line)
    return out


def _show(rec: list) -> str:
    lines = [l if len(l) <= LONG_LINE else l[:LONG_LINE] + f" [... {len(l) - LONG_LINE} characters cut]" for l in rec[1]]
    if len(lines) > RECORD_LINES:
        lines = lines[:RECORD_LINES - 5] + [f"[... {len(lines) - RECORD_LINES + 1} lines cut ...]"] + lines[-4:]
    return "\n".join(lines)


_NORM = [(re.compile(r"\d{4}[-/]\d{2}[-/]\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?"), "<time>"),
         (re.compile(r"\d{2}/[A-Za-z]{3}/\d{4}:\d{2}:\d{2}:\d{2}(?: [+-]\d{4})?"), "<time>"),
         (re.compile(r"\b\d{1,2}:\d{2}:\d{2}(?:[.,]\d+)?\b"), "<time>"),
         (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "<id>"),
         (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "<email>"),
         (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<ip>"),
         (re.compile(r"\b0x[0-9a-f]+\b|\b[0-9a-f]{12,}\b", re.I), "<hex>"),
         (re.compile(r"\d+"), "<n>")]


def _shape(line: str) -> str:
    s = line[:300]
    for rx, rep in _NORM:
        s = rx.sub(rep, s)
    return s.strip()


def _bucket(span: timedelta) -> timedelta:
    for b in (60, 300, 600, 1800, 3600, 6 * 3600, 86400):
        if span / timedelta(seconds=b) <= 24:
            return timedelta(seconds=b)
    return timedelta(days=7)


def _render(recs: list[list], mode: str, max_lines: int, head: str, notes: list[str]) -> str:
    n = len(recs)
    out = [head] + [f"note: {x}" for x in notes]
    if mode == "count":
        out.append(f"{n:,} matching entries")
        timed = [r[0] for r in recs if r[0]]
        if timed:
            lo, hi = min(timed), max(timed)
            b = _bucket(hi - lo or timedelta(seconds=60))
            counts = Counter(datetime.fromtimestamp((t.timestamp() // b.total_seconds()) * b.total_seconds(),
                                                    timezone.utc) for t in timed)
            out.append(f"per {int(b.total_seconds() // 60)} min:")
            out += [f"  {k.strftime('%Y-%m-%d %H:%M')}  {v:,}" for k, v in sorted(counts.items())]
        return "\n".join(out)
    if mode == "patterns":
        groups: dict[str, list] = {}
        for r in recs:
            first = next((l for l in r[1] if l.strip()), "")
            g = groups.setdefault(_shape(first), [0, r[0], r[0], first])
            g[0] += 1
            if r[0]:
                g[1] = min(g[1], r[0]) if g[1] else r[0]
                g[2] = max(g[2], r[0]) if g[2] else r[0]
        top = sorted(groups.items(), key=lambda kv: -kv[1][0])[:20]
        out.append(f"{n:,} entries, {len(groups):,} different shapes (numbers, ids, times, IPs and emails replaced); "
                   f"top {len(top)}:")
        for shape, (cnt, first, last, ex) in top:
            when = f" first {lt.fmt_time(first)}, last {lt.fmt_time(last)}" if first else ""
            out.append(f"\n{cnt:,}x{when}\n  shape: {shape[:300]}\n  example: {ex[:LONG_LINE]}")
        return base._cut("\n".join(out))
    if not recs:
        out.append("(no matching lines)")
        return "\n".join(out)
    shown = recs
    if n > max_lines:
        keep_head = min(20, max_lines // 5)
        shown = recs[:keep_head] + [[None, [f"[... {n - max_lines:,} entries in the middle cut; narrow the window "
                                             "or filter, or use mode=count / mode=patterns ...]"]]] \
            + recs[n - (max_lines - keep_head):]
    out.append(f"{n:,} entries" + (f" (showing the first {min(20, max_lines // 5)} and the newest "
                                    f"{max_lines - min(20, max_lines // 5)})" if n > max_lines else "") + ":")
    body = "\n".join(_show(r) for r in shown)
    return "\n".join(out) + "\n" + cut_middle(body, base.MAX_RESULT - 1500)


def _filter(recs: list[list], pattern: re.Pattern | None, level: re.Pattern | None, context: int) -> list[list]:
    if not pattern and not level:
        return recs
    hit = [i for i, r in enumerate(recs)
           if (not pattern or pattern.search("\n".join(r[1]))) and (not level or level.search("\n".join(r[1])))]
    if not context:
        return [recs[i] for i in hit]
    keep = sorted({j for i in hit for j in range(max(0, i - context), min(len(recs), i + context + 1))})
    out, prev = [], None
    for j in keep:
        if prev is not None and j != prev + 1:
            out.append([None, ["--"]])
        out.append(recs[j])
        prev = j
    return out


def _in_window(recs: list[list], since, until) -> list[list]:
    return [r for r in recs if r[0] is not None and (not since or r[0] >= since) and (not until or r[0] <= until)]


# ---------- sources ----------

async def _list_sources(ctx, vps: str, service: str | None) -> str:
    nodes = [n for n in store.nodes(kind="log_source") if not service or n.get("service") == service][:30]
    if not nodes:
        return ("No log sources in the memory" + (f" for {service}" if service else "") + ". Give source= a file path, "
                "journal:<systemd unit> or docker:<container>.")
    out = ["Known log sources (from the memory; sizes checked now):"]
    for n in nodes:
        det = n.get("details") or {}
        path = det.get("path") or det.get("file") or ""
        line = f"- {n['name']} ({n.get('service') or '-'})"
        if isinstance(path, str) and path.startswith("/") and not any(c in path for c in "*?["):
            st, _ = await _run(ctx, vps, ["stat", "-c", "%s %Y", path])
            if st and st.split():
                size, mtime = st.split()[:2]
                line += f": {path}, {_size(int(size))}, last written " \
                        f"{lt.fmt_time(datetime.fromtimestamp(int(mtime), timezone.utc))}"
            else:
                line += f": {path} (not found on {vps})"
        elif path:
            line += f": {path}"
        out.append(line)
    return "\n".join(out)


async def _rotated(ctx, vps: str, path: str) -> str:
    d, name = posixpath.split(path)
    out, _ = await _run(ctx, vps, ["ls", "-l", "--time-style=+%s", d])
    rows = []
    for l in (out or "").splitlines():
        parts = l.split()
        if len(parts) >= 7 and parts[-1].startswith(name) and parts[-1] != name:
            try:
                rows.append(f"{posixpath.join(d, parts[-1])} ({_size(int(parts[4]))}, last written "
                            f"{lt.fmt_time(datetime.fromtimestamp(int(parts[5]), timezone.utc))})")
            except ValueError:
                continue
    return ("older rotated files: " + "; ".join(rows[:6])) if rows else ""


async def _probe(ctx, vps, path, off, fmt, tz):
    """The time of the first whole timed line at or after byte offset off (None if none near)."""
    out, _ = await _run(ctx, vps, f"tail -c +{off + 1} {shlex.quote(path)} | head -c {PROBE}")
    for r in _records(out or "", fmt, tz, drop_first_partial=off > 0):
        if r[0]:
            return r[0]
    return None


async def _offset(ctx, vps, path, size, t, fmt, tz) -> int:
    """Smallest byte offset whose first timed line is at or after t (binary search, lines are in time order)."""
    lo, hi, probes = 0, size, 0
    while hi - lo > PROBE and probes < MAX_PROBES:
        mid = (lo + hi) // 2
        probes += 1
        tm = await _probe(ctx, vps, path, mid, fmt, tz)
        if tm is None or tm >= t:
            hi = mid
        else:
            lo = mid
    return lo


async def _file(ctx, vps, path, a) -> str:
    q = shlex.quote(path)
    gz = path.endswith(".gz")
    tz = await server_tz(ctx, vps)
    st, why = await _run(ctx, vps, ["stat", "-c", "%s %Y", path])
    if st is None or not st.split():
        return why or f"ERROR: cannot read {path} on {vps}"
    size, mtime = (int(x) for x in st.split()[:2])
    written = datetime.fromtimestamp(mtime, timezone.utc)
    if gz:
        sample, _ = await _run(ctx, vps, f"zcat {q} | tail -c {CHUNK}", max_output=CHUNK + 10_000)
        sample = sample or ""
        head_s, tail_s = sample[:8000], sample[-16000:]
    else:
        head_s, _ = await _run(ctx, vps, ["head", "-c", "8000", path])
        tail_s, _ = await _run(ctx, vps, ["tail", "-c", "16000", path])
        head_s, tail_s = head_s or "", tail_s or ""
    fmt = lt.detect(head_s.split("\n") + tail_s.split("\n")[1:], tz, a.get("time_format"))
    first = next((r[0] for r in _records(head_s, fmt, tz) if r[0]), None) if fmt else None
    last = next((r[0] for r in reversed(_records(tail_s, fmt, tz, True)) if r[0]), None) if fmt else None
    head = (f"{path} on {vps}: {_size(size)}{' compressed' if gz else ''}, last written {lt.fmt_time(written)}; "
            + (f"times {lt.fmt_time(first)} to {lt.fmt_time(last)} (format {fmt.name})" if fmt else
               "its lines carry NO times (filter by text or take the newest lines; if this program also runs under "
               "systemd or docker, source=journal:<unit> or docker:<container> has a time on every line)"))
    notes: list[str] = []
    mode = a["mode"]
    if mode == "size":
        rot = await _rotated(ctx, vps, path)
        return head + (f"\n{rot}" if rot else "")
    since, until = a["since"], a["until"]
    pat, lvl = a["pattern_rx"], a["level_rx"]
    if (since or until) and not fmt:
        return head + "\nA time window can't be used on this file. Use pattern=..., last=N or mode=patterns."
    if since or until:
        if since and first and since < first:
            rot = await _rotated(ctx, vps, path)
            notes.append(f"the window starts before this file's first line ({lt.fmt_time(first)})"
                         + (f"; {rot}" if rot else ""))
        if until and last and until < (first or until) or (since and last and since > last):
            return head + "\nNothing in this file falls in the window."
        if gz or size <= CHUNK:
            text = sample if gz else (await _run(ctx, vps, ["head", "-c", str(size + 1), path],
                                                 max_output=CHUNK + 10_000))[0] or ""
            recs = _in_window(_records(text, fmt, tz), since, until)
        else:
            start = await _offset(ctx, vps, path, size, since, fmt, tz) if since and first and since > first else 0
            end = (await _offset(ctx, vps, path, size, until, fmt, tz) + PROBE * 2) if until and last and until < last \
                else size
            end = min(end, size)
            if end - start > CHUNK:
                notes.append(f"the window holds about {_size(end - start)}; only its newest {_size(CHUNK)} were read "
                             "(older part: ask again with an earlier until=)")
                start = end - CHUNK
            text, why = await _run(ctx, vps, f"tail -c +{start + 1} {q} | head -c {end - start}",
                                   max_output=CHUNK + 10_000)
            if text is None:
                return head + "\n" + why
            recs = _in_window(_records(text, fmt, tz, drop_first_partial=start > 0), since, until)
        return _render(_filter(recs, pat, lvl, a["context"]), mode, a["max_lines"], head, notes)
    # no window
    last_n = a.get("last")
    if pat or lvl:
        grep_rx = a["pattern"] or LEVELS[a["level"]]
        flags = ["-i"] if (a["ignore_case"] or not a["pattern"]) else []
        cat = f"zcat {q} | grep" if gz else "grep"
        tail_n = GREP_LINES if mode in ("count", "patterns") else max(a["max_lines"] * 3, 500)
        if a["context"] and mode == "lines":
            cmd = f"{cat} -E {' '.join(flags)} -C {a['context']} {shlex.quote(grep_rx)}{'' if gz else ' ' + q} " \
                  f"| tail -n {tail_n}"
        else:
            cmd = f"{cat} -E {' '.join(flags)} {shlex.quote(grep_rx)}{'' if gz else ' ' + q} | tail -n {tail_n}"
        text, why = await _run(ctx, vps, re.sub(r" +", " ", cmd), max_output=CHUNK + 10_000, keep="both")
        if text is None:
            return head + "\n" + why
        recs = _records(text, fmt, tz)
        # the server matched one of the two; the other is applied here (a record = one matching line)
        recs = _filter(recs, pat if not a["pattern"] else None, lvl if a["pattern"] else None, 0)
        if text.count("\n") >= tail_n:
            notes.append(f"only the newest {tail_n:,} matching lines were read")
        return _render(recs, mode, a["max_lines"], head, notes)
    if last_n:
        n = max(1, min(int(last_n), 5000))
        cmd = f"zcat {q} | tail -n {n}" if gz else f"tail -n {n} {q}"
        text, why = await _run(ctx, vps, cmd, max_output=CHUNK + 10_000)
        if text is None:
            return head + "\n" + why
        return _render(_records(text, fmt, tz), mode, a["max_lines"], head, notes)
    if size <= SMALL and not gz:
        text, why = await _run(ctx, vps, ["head", "-c", str(SMALL), path], max_output=SMALL + 10_000)
        if text is None:
            return head + "\n" + why
        return _render(_records(text, fmt, tz), mode, a["max_lines"], head, notes)
    return (head + "\nThis log is too big to read without a limit. Give a time window (since/until or around), "
            "a pattern or level, or last=N (the newest N lines), or use mode=patterns with one of those.")


async def _journal(ctx, vps, unit, a) -> str:
    argv = ["journalctl", "-u", unit, "--no-pager", "-q", "-o", "short-iso"]
    if a["since"]:
        argv += ["--since", a["since"].strftime("%Y-%m-%d %H:%M:%S UTC")]
    if a["until"]:
        argv += ["--until", a["until"].strftime("%Y-%m-%d %H:%M:%S UTC")]
    if a["level"]:
        argv += ["-p", JOURNAL_LEVEL[a["level"]]]
    if a["pattern"]:
        argv += ["-g", a["pattern"]] + (["--case-sensitive=false"] if a["ignore_case"] else [])
    head = f"journal of {unit} on {vps}"
    if a["mode"] == "size":
        out, why = await _run(ctx, vps, shlex.join(argv) + " | wc -l")
        return head + (f": {out.strip()} lines" + (" in the window" if a["since"] or a["until"] else "")
                       if out is not None else f"\n{why}")
    n = GREP_LINES if a["mode"] in ("count", "patterns") else min(int(a.get("last") or a["max_lines"] * 3), 5000)
    text, why = await _run(ctx, vps, argv + ["-n", str(n)], max_output=CHUNK + 10_000, keep="both")
    if text is None:
        return head + "\n" + why
    recs = _records(text, lt.FORMATS[0], timezone.utc)
    notes = [f"only the newest {n:,} lines were read"] if text.count("\n") >= n else []
    return _render(_filter(recs, None, None, 0), a["mode"], a["max_lines"], head + " (journald: every line has its time)",
                   notes)


async def _docker(ctx, vps, name, a) -> str:
    n = GREP_LINES if a["mode"] in ("count", "patterns") else min(int(a.get("last") or 5000), 5000)
    argv = ["docker", "logs", "--timestamps"]
    if a["since"]:
        argv += ["--since", a["since"].strftime("%Y-%m-%dT%H:%M:%SZ")]
    if a["until"]:
        argv += ["--until", a["until"].strftime("%Y-%m-%dT%H:%M:%SZ")]
    argv += ["--tail", str(n), name]
    text, why = await _run(ctx, vps, shlex.join(argv) + " 2>&1", max_output=CHUNK + 10_000, keep="both")
    head = f"docker logs of {name} on {vps} (every line has its time)"
    if text is None:
        return head + "\n" + why
    recs = _records(text, lt.FORMATS[0], timezone.utc)
    notes = [f"only the newest {n:,} lines were read"] if text.count("\n") >= n else []
    if a["mode"] == "size":
        return head + f": {len(recs):,} entries" + (" in the window" if a["since"] or a["until"] else "")
    return _render(_filter(recs, a["pattern_rx"], a["level_rx"], a["context"]), a["mode"], a["max_lines"], head, notes)


async def read_log(ctx, vps: str, source: str | None = None, service: str | None = None, since: str | None = None,
                   until: str | None = None, around: str | None = None, minutes: int | None = None,
                   pattern: str | None = None, ignore_case: bool = True, level: str | None = None,
                   mode: str = "lines", last: int | None = None, context: int = 0, max_lines: int = 200,
                   time_format: str | None = None) -> str:
    if mode not in ("lines", "count", "patterns", "size"):
        return "ERROR: mode must be lines, count, patterns or size"
    if level and level not in LEVELS:
        return "ERROR: level must be error or warning"
    if not source:
        return await _list_sources(ctx, vps, service)
    tz = await server_tz(ctx, vps)
    now = datetime.now(timezone.utc)
    s, u = lt.parse_when(since, now, tz), lt.parse_when(until, now, tz)
    if since and s is None or until and u is None:
        return "ERROR: since/until: use '-1h', '-30m', 'now', '10:04' (server time today) or '2026-11-30 10:04'"
    if around:
        c = lt.parse_when(around, now, tz)
        if c is None:
            return "ERROR: around: use '10:04' (server time today) or '2026-11-30 10:04'"
        w = timedelta(minutes=max(1, min(int(minutes or 15), 24 * 60)))
        s, u = c - w, c + w
    if s and not u:
        u = now
    try:
        prx = re.compile(pattern, re.I if ignore_case else 0) if pattern else None
    except re.error as e:
        return f"ERROR: pattern is not a valid regex: {e}"
    a = {"since": s, "until": u, "pattern": pattern, "pattern_rx": prx, "level": level,
         "level_rx": re.compile(LEVELS[level]) if level else None, "ignore_case": ignore_case, "mode": mode,
         "last": last, "context": max(0, min(int(context or 0), 5)), "max_lines": max(10, min(int(max_lines or 200), 1000)),
         "time_format": time_format}
    if source.startswith("journal:"):
        return await _journal(ctx, vps, source[8:].strip(), a)
    if source.startswith("docker:"):
        return await _docker(ctx, vps, source[7:].strip(), a)
    if not source.startswith("/"):
        return "ERROR: source is a file path (/var/log/...), journal:<systemd unit> or docker:<container>"
    return await _file(ctx, vps, source, a)
