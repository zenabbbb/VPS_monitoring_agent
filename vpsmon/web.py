"""web_search (Brave Search API) and web_fetch. Our own tools, so they work with any model."""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from . import secrets_store

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
MAX_BYTES = 3 * 1024 * 1024
UA = "vpsmon/0.1 (config reference lookup)"


async def search(query: str, count: int = 5) -> str:
    key = secrets_store.get("brave_api_key")
    if not key:
        return "ERROR: no Brave Search API key is set in settings."
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(BRAVE_URL, params={"q": query, "count": max(1, min(count, 10))},
                        headers={"X-Subscription-Token": key, "Accept": "application/json", "User-Agent": UA})
    if r.status_code != 200:
        return f"ERROR: Brave Search returned {r.status_code}: {r.text[:300]}"
    results = (r.json().get("web") or {}).get("results") or []
    if not results:
        return "No results."
    return "\n\n".join(f"{i + 1}. {x.get('title', '')}\n{x.get('url', '')}\n{BeautifulSoup(x.get('description', ''), 'html.parser').get_text()}"
                       for i, x in enumerate(results))


async def _public(host: str) -> bool:
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


async def fetch(url: str, max_chars: int = 20000) -> str:
    """Fetch a public page as text. Private/internal addresses are refused (the main VPS sits next to the
    customer's servers)."""
    for _ in range(5):
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            return "ERROR: only http(s) URLs"
        if not await _public(u.hostname):
            return "ERROR: private, internal or unresolvable addresses are not allowed"
        async with httpx.AsyncClient(timeout=30, follow_redirects=False, headers={"User-Agent": UA}) as c:
            async with c.stream("GET", url) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    url = str(httpx.URL(url).join(r.headers["location"]))
                    continue
                if r.status_code != 200:
                    return f"ERROR: HTTP {r.status_code}"
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        break
                ctype = r.headers.get("content-type", "")
        text = body.decode(errors="replace")
        if "html" in ctype:
            soup = BeautifulSoup(text, "html.parser")
            for t in soup(["script", "style", "nav", "footer", "header", "noscript", "svg"]):
                t.decompose()
            pres = [p.get_text() for p in soup.find_all("pre")]
            text = soup.get_text("\n")
            lines = [l.rstrip() for l in text.splitlines()]
            text = "\n".join(l for i, l in enumerate(lines) if l.strip() or (i and lines[i - 1].strip()))
            if pres and sum(map(len, pres)) > len(text) * 0.5:
                text = "\n\n".join(pres)
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n[... cut at {max_chars} characters]"
        return f"URL: {url}\n\n{text}"
    return "ERROR: too many redirects"
