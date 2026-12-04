"""Forum search for the monitoring agent: search an error message where other people hit it.

- Only the error text is sent: hostnames, IPs, emails, URLs, paths, ids and long numbers are removed first.
- Where to search: the library's own links (its source repository and bug tracker) from its package card in the
  public registry (PyPI for Python, npm for Node), a short list of forums that the cards don't name, and always
  Stack Overflow, Stack Exchange and Server Fault.
- At most MAX_SEARCHES per investigation; results are hints, never evidence.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

import httpx

from .. import web

MAX_SEARCHES = 5
ALWAYS = ["stackoverflow.com", "serverfault.com", "stackexchange.com"]
# forums the package cards don't name (key: package name, lower case)
EXTRA = {
    "django": ["forum.djangoproject.com"],
    "celery": ["github.com/celery/celery/discussions"],
    "flask": ["github.com/pallets/flask/discussions"],
    "fastapi": ["github.com/fastapi/fastapi/discussions"],
    "sqlalchemy": ["github.com/sqlalchemy/sqlalchemy/discussions"],
    "rails": ["discuss.rubyonrails.org"],
    "laravel": ["laracasts.com"],
    "next": ["github.com/vercel/next.js/discussions"],
    "node": ["github.com/nodejs/help/issues"],
    "nginx": ["forum.nginx.org"],
    "postgresql": ["postgresql.org/message-id"],
    "redis": ["github.com/redis/redis/issues"],
    "python": ["discuss.python.org"],
}
UA = {"User-Agent": "vpsmon/0.1 (package links lookup)"}

_CLEAN = [
    (re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I), " "),                         # URLs
    (re.compile(r"\b[\w.+-]+@[\w-]+(\.[\w-]+)+\b"), " "),                         # emails
    (re.compile(r"\b\d{1,3}(\.\d{1,3}){3}(:\d+)?\b"), " "),                       # IPv4
    (re.compile(r"\d{4}[-/]\d{2}[-/]\d{2}[T ]?(\d{2}:\d{2}(:\d{2})?([.,]\d+)?)?"), " "),   # dates and times
    (re.compile(r"\b\d{1,2}:\d{2}(:\d{2})?([.,]\d+)?\b"), " "),                    # times
    (re.compile(r"\b(?=[0-9a-f:]*[a-f])(?:[0-9a-f]{1,4}:){2,7}[0-9a-f]{0,4}\b|(?<![\w:])[0-9a-f]{0,4}::[0-9a-f:]*", re.I), " "),  # IPv6
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), " "),  # uuids
    (re.compile(r"(?:[A-Za-z]:)?(?:[/\\][\w.@~+-]+){2,}[/\\]?"), " "),            # paths
    (re.compile(r"\b(?:[a-z0-9-]+\.)+(?:com|net|org|io|dev|app|cloud|local|internal|lan|co|eu|de|fr|uk|us|ai|me|"
                r"info|biz|xyz|online|site|tech|host|server)\b", re.I), " "),       # host names
    (re.compile(r"\b[0-9a-f]{12,}\b", re.I), " "),                                # long hex
    (re.compile(r"\b\d{5,}\b"), " "),                                             # long numbers
    (re.compile(r"(?i)\b(?:password|passwd|token|secret|api[_-]?key|user(?:name)?)\s*[=:]\s*\S+"), " "),
    (re.compile(r"\[MASKED[^\]]*\]"), " "),
]


def clean(text: str) -> str:
    """The error text without anything that points to this system or its users."""
    s = text
    for rx, rep in _CLEAN:
        s = rx.sub(rep, s)
    s = re.sub(r"[\"'`]{2,}", " ", s)
    return re.sub(r"\s+", " ", s).strip()[:250]


def _site(url: str) -> str | None:
    """github.com/owner/repo (the repository's issues and discussions are under it), or the bare host."""
    try:
        u = urlparse(url.replace("git+", "").replace("git://", "https://").removesuffix(".git"))
    except ValueError:
        return None
    host = (u.hostname or "").lower().removeprefix("www.")
    if not host:
        return None
    parts = [p for p in u.path.split("/") if p]
    if host in ("github.com", "gitlab.com", "codeberg.org") and len(parts) >= 2:
        return f"{host}/{parts[0]}/{parts[1].removesuffix('.git')}"
    if host.endswith("readthedocs.io") or host.startswith("docs.") or "pypi.org" in host or "npmjs" in host \
            or host in ("opencollective.com", "patreon.com", "tidelift.com", "liberapay.com", "ko-fi.com"):
        return None                                       # documentation and registries: not where problems are discussed
    return host


async def package_sites(package: str, ecosystem: str | None = None) -> tuple[list[str], str]:
    """Sites from the package's card in its public registry, and a note on what was found."""
    name = package.strip().lower()
    if not re.fullmatch(r"@?[a-z0-9][a-z0-9._/-]{0,100}", name):
        return [], "package name not understood"
    sites: list[str] = []
    note = ""
    async with httpx.AsyncClient(timeout=10, headers=UA, follow_redirects=True) as c:
        if ecosystem in (None, "python"):
            try:
                r = await c.get(f"https://pypi.org/pypi/{name}/json")
                if r.status_code == 200:
                    info = r.json().get("info") or {}
                    pu = info.get("project_urls") or {}
                    urls = [v for k, v in pu.items()
                            if re.search(r"source|code|repo|github|gitlab|issue|tracker|bug|discuss|forum", k, re.I)]
                    urls = urls or [info.get("home_page") or ""] + [v for k, v in pu.items() if "home" in k.lower()]
                    sites += [s for s in map(_site, urls) if s]
                    note = f"PyPI card of {name}"
            except (httpx.HTTPError, ValueError):
                pass
        if not sites and ecosystem in (None, "node"):
            try:
                r = await c.get(f"https://registry.npmjs.org/{name}/latest")
                if r.status_code == 200:
                    d = r.json()
                    repo = d.get("repository")
                    bugs = d.get("bugs")
                    urls = [repo.get("url", "") if isinstance(repo, dict) else (repo or ""),
                            bugs.get("url", "") if isinstance(bugs, dict) else (bugs or "")]
                    sites += [s for s in map(_site, urls) if s]
                    note = f"npm card of {name}"
            except (httpx.HTTPError, ValueError):
                pass
    out = list(dict.fromkeys(sites + EXTRA.get(name.split("/")[-1], [])))
    return out[:5], note or f"no public package card found for {name}"


def query(text: str, sites: list[str], version: str | None = None, package: str | None = None) -> str:
    terms = clean(text)
    if package:
        terms = f"{package}{' ' + version if version else ''} {terms}"
    restrict = " OR ".join(f"site:{s}" for s in sites + ALWAYS)
    return f"{terms} ({restrict})"


async def search(text: str, package: str | None = None, ecosystem: str | None = None, version: str | None = None,
                 count: int = 5) -> str:
    cleaned = clean(text)
    if len(cleaned) < 8:
        return "ERROR: give the error message (after removing names, IPs and paths, too little text is left)"
    sites, note = await package_sites(package, ecosystem) if package else ([], "")
    q = query(text, sites, version, package)
    res = await web.search(q, count)
    if res == "No results." and sites:
        res = await web.search(query(text, [], version, package), count)
    head = (f"Searched: {cleaned!r}" + (f" for {package}{' ' + version if version else ''}" if package else "")
            + f" on {', '.join(sites + ALWAYS)}" + (f" ({note})" if note else "")
            + "\nThese are HINTS from other people's systems, not evidence: confirm the cause on this server before "
              "you rely on it.\n\n")
    return head + res
