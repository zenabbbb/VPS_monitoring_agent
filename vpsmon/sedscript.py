"""Read a sed script command by command, to find instructions that run programs or touch other files."""
from __future__ import annotations

import re

_ADDR = re.compile(r"\s*(?:\d+(?:~\d+)?|\$|/(?:\\.|[^/\\])*/[IM]*|\\(.)(?:\\.|(?!\1).)*\1[IM]*)")


def sed_danger(script: str) -> str | None:
    """Read a sed script command by command. Returns why it is dangerous, or None.
    Dangerous: e (run a program), w/W (write another file), r/R (read another file), s///e and s///w.
    Text given to a/i/c is literal and is not scanned. Anything we do not recognise is refused."""
    i, n = 0, len(script)

    def addr(j: int) -> int:
        m = _ADDR.match(script, j)
        return m.end() if m else j

    def delimited(j: int, d: str) -> int:
        """j is just after the opening delimiter; return index just after the closing one, or -1."""
        while j < n:
            if script[j] == "\\":
                j += 2
                continue
            if script[j] == d:
                return j + 1
            j += 1
        return -1

    while i < n:
        while i < n and script[i] in " \t\n;":
            i += 1
        if i >= n:
            break
        j = addr(i)
        while j < n and script[j] == " ":
            j += 1
        if j < n and script[j] == ",":
            j = addr(j + 1)
        while j < n and script[j] in " !":
            j += 1
        if j >= n:
            return None if j > i else "empty command"
        c = script[j]
        if c in "aic":                       # text follows, up to the end of the line
            nl = script.find("\n", j)
            i = n if nl < 0 else nl + 1
            continue
        if c in "eEwWrR":
            return f"sed command '{c}' runs a program or touches another file"
        if c in "sy":
            if j + 1 >= n:
                return "incomplete s/y command"
            d = script[j + 1]
            k = delimited(j + 2, d)
            k = delimited(k, d) if k > 0 else -1
            if k < 0:
                return f"cannot read sed {c} command"
            f0 = k
            while k < n and (script[k].isalnum()):
                k += 1
            flags = script[f0:k]
            if c == "s" and any(f in flags for f in "ewEW"):
                return f"sed s///{flags} runs a program or writes a file"
            if c == "s" and k < n and script[k] == " " and "w" in flags:
                return "sed s///w writes a file"
            i = k
            continue
        if c in "{}dDpPnNgGhHxlqQz=":
            i = j + 1
            continue
        if c == "#":
            nl = script.find("\n", j)
            i = n if nl < 0 else nl + 1
            continue
        return f"sed command '{c}' is not allowed"
    return None
