"""Playbooks: one small file per kind of problem (a database, a cache, a queue, the host...), with how a developer
organizes the investigation: scope the symptom, is it running, the usual suspects in order, one level deeper, then
look up the product-specific causes. No product names: the agent works out the commands for the product in use.

Built-in files are in vpsmon/monitor/playbooks/*.md; the user's own go in <etc>/playbooks/*.md (a file with the same
name replaces the built-in one). Each file starts with a short header:

    ---
    name: database
    when: the database is unreachable, refuses connections, is slow, times out, locks, or errors
    ---
    the checklist (markdown)

The agent sees the list (name + when) and loads the ones that fit with playbook(name); vpsmon never sends one by
itself. A report without any loaded playbook is sent back unless the agent says why none fits.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .. import paths

BUILTIN = Path(__file__).parent / "playbooks"
MAX_BODY = 6000


@dataclass
class Playbook:
    name: str
    when: str
    body: str
    source: str = "built-in"


def _parse(text: str, source: str) -> Playbook | None:
    m = re.match(r"\s*---\s*\n(.*?)\n---\s*\n(.*)", text, re.S)
    if not m:
        return None
    head = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            head[k.strip().lower()] = v.strip()
    name = head.get("name", "").strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", name or "-"):
        return None

    return Playbook(name, head.get("when", ""), m.group(2).strip()[:MAX_BODY], source)


def user_dir() -> Path:
    return paths.etc_dir() / "playbooks"


def load() -> dict[str, Playbook]:
    out: dict[str, Playbook] = {}
    for folder, source in ((BUILTIN, "built-in"), (user_dir(), "yours")):
        if not folder.is_dir():
            continue
        for f in sorted(folder.glob("*.md")):
            try:
                p = _parse(f.read_text(errors="replace"), source)
            except OSError:
                continue
            if p:
                out[p.name] = p
    return out


def index_text() -> str:
    books = load()
    return "\n".join(f"- {p.name}: {p.when}" for p in books.values()) or "(none)"


def text(p: Playbook) -> str:
    return f"# Playbook: {p.name}\n(when: {p.when})\n\n{p.body}"


