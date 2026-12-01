"""Find the time written on a log line, in the common formats (and one the agent describes).

Only the start of a line is searched (the first PREFIX characters), so a date inside a message does not count.
A format is chosen per file: the one that reads the most of a sample of its lines.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

PREFIX = 120
MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}


def _tz(s: str | None, default: timezone) -> timezone:
    if not s:
        return default
    s = s.strip()
    if s in ("Z", "UTC", "GMT"):
        return timezone.utc
    m = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", s)
    if not m:
        return default
    d = timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
    return timezone(d if m.group(1) == "+" else -d)


def _mk(y, mo, d, h, mi, se, tz) -> datetime | None:
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(se), tzinfo=tz).astimezone(timezone.utc)
    except ValueError:
        return None


@dataclass
class Format:
    name: str
    regex: re.Pattern
    parse: Callable[[re.Match, timezone, int], datetime | None]


def _iso(m, tz, year):        # 2026-11-30 10:04:12[,.]123 [+00:00|Z|UTC], also 2026/11/26 12:53:40, T between
    return _mk(m["y"], m["mo"], m["d"], m["h"], m["mi"], m["s"], _tz(m["tz"], tz))


def _clf(m, tz, year):        # 30/Nov/2026:10:04:12 +0000 (nginx, apache)
    mo = MONTHS.get(m["mon"].lower()[:3])
    return _mk(m["y"], mo, m["d"], m["h"], m["mi"], m["s"], _tz(m["tz"], tz)) if mo else None


def _dmy(m, tz, year):        # 27 Nov 2026 17:04:55.802 (redis)
    mo = MONTHS.get(m["mon"].lower()[:3])
    return _mk(m["y"], mo, m["d"], m["h"], m["mi"], m["s"], tz) if mo else None


def _syslog(m, tz, year):     # Nov 30 10:04:12 (no year: this year, or last year if that would be in the future)
    mo = MONTHS.get(m["mon"].lower()[:3])
    if not mo:
        return None
    t = _mk(year, mo, m["d"], m["h"], m["mi"], m["s"], tz)
    if t and t > datetime.now(timezone.utc) + timedelta(days=1):
        t = _mk(year - 1, mo, m["d"], m["h"], m["mi"], m["s"], tz)
    return t


def _epoch(m, tz, year):      # 1764497052[.123] or 1764497052123 (milliseconds), at the start or as a JSON field
    v = int(m["e"])
    if v > 10**12:
        v //= 1000
    if not 946684800 <= v <= 4102444800:          # 2000..2100: anything else is not a time
        return None
    return datetime.fromtimestamp(v, timezone.utc)


_D = r"(?P<h>\d{2}):(?P<mi>\d{2}):(?P<s>\d{2})(?:[.,]\d+)?"
FORMATS = [
    Format("iso", re.compile(r"(?P<y>\d{4})[-/](?P<mo>\d{2})[-/](?P<d>\d{2})[T ]" + _D
                             + r"\s*(?P<tz>Z|UTC|GMT|[+-]\d{2}:?\d{2})?"), _iso),
    Format("clf", re.compile(r"(?P<d>\d{2})/(?P<mon>[A-Za-z]{3})/(?P<y>\d{4}):" + _D + r"\s*(?P<tz>[+-]\d{4})?"), _clf),
    Format("day-month-year", re.compile(r"\b(?P<d>\d{1,2}) (?P<mon>[A-Za-z]{3}) (?P<y>\d{4}) " + _D), _dmy),
    Format("syslog", re.compile(r"^(?P<mon>[A-Za-z]{3}) +(?P<d>\d{1,2}) " + _D), _syslog),
    Format("epoch", re.compile(r"(?:^\[?|\"(?:time|timestamp|ts|@timestamp|t)\"\s*:\s*\"?)(?P<e>\d{10}(?:\d{3})?)(?!\d)"),
           _epoch),
]

_DIRECTIVES = {"%Y": r"\d{4}", "%y": r"\d{2}", "%m": r"\d{1,2}", "%d": r"\d{1,2}", "%H": r"\d{1,2}", "%M": r"\d{1,2}",
               "%S": r"\d{1,2}", "%f": r"\d+", "%b": r"[A-Za-z]{3}", "%B": r"[A-Za-z]+", "%z": r"[+-]\d{4}",
               "%Z": r"[A-Z]{2,5}", "%j": r"\d{3}", "%p": r"[AP]M", "%I": r"\d{1,2}", "%e": r"\s?\d{1,2}"}


def custom_format(fmt: str) -> Format | None:
    """A format the agent describes in strptime style, e.g. '[%d.%m.%y %Hh%M]'. None if it can't be used."""
    if not fmt or len(fmt) > 80 or "%" not in fmt:
        return None
    parts, i = [], 0
    while i < len(fmt):
        tok = fmt[i:i + 2]
        if tok in _DIRECTIVES:
            parts.append(_DIRECTIVES[tok])
            i += 2
        elif fmt[i] == "%":
            return None
        else:
            parts.append(re.escape(fmt[i]))
            i += 1
    rx = re.compile("(?P<all>" + "".join(parts) + ")")

    def parse(m, tz, year):
        try:
            t = datetime.strptime(m["all"], fmt)
        except ValueError:
            return None
        if "%Y" not in fmt and "%y" not in fmt:
            t = t.replace(year=year)
        if t.tzinfo is None:
            t = t.replace(tzinfo=tz)
        return t.astimezone(timezone.utc)
    return Format(f"custom {fmt}", rx, parse)


def line_time(line: str, fmt: Format, tz: timezone = timezone.utc, year: int | None = None) -> datetime | None:
    m = fmt.regex.search(line[:PREFIX])
    if not m:
        return None
    return fmt.parse(m, tz, year or datetime.now(timezone.utc).year)


def detect(lines: list[str], tz: timezone = timezone.utc, custom: str | None = None) -> Format | None:
    """The format that reads the most sample lines; None: no times. A few timed lines are enough (at least 3 and 5%):
    stack traces and wrapped messages are many untimed lines after one timed line."""
    sample = [l for l in lines if l.strip()][:800]
    if not sample:
        return None
    cands = ([custom_format(custom)] if custom else []) + FORMATS
    best, best_n = None, 0
    for f in cands:
        if f is None:
            continue
        n = sum(1 for l in sample if line_time(l, f, tz))
        if n > best_n:
            best, best_n = f, n
    return best if best and best_n >= min(3, len(sample)) and best_n * 20 >= len(sample) else None


def parse_when(s: str | None, now: datetime, tz: timezone = timezone.utc) -> datetime | None:
    """A time the agent gives: '-1h', '-30m', 'now', '2026-11-30 10:04', '10:04' (today), RFC3339."""
    if not s:
        return None
    s = s.strip()
    if s == "now":
        return now
    m = re.fullmatch(r"-(\d+)\s*([smhd])", s)
    if m:
        return now - timedelta(seconds=int(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)])
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", s)
    if m:
        local = now.astimezone(tz)
        t = local.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=int(m.group(3) or 0), microsecond=0)
        return t.astimezone(timezone.utc)
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=tz)
    return t.astimezone(timezone.utc)


def fmt_time(t: datetime | None) -> str:
    return t.strftime("%Y-%m-%d %H:%M:%S UTC") if t else "?"
