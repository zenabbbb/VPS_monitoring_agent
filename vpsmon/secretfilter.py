"""Light secret filter for everything the memory agent reads.

Only secrets (keys, passwords, tokens, connection-string passwords). No personal-data anonymizing:
that is the future anonymizer's job, for the monitoring agent.
"""
from __future__ import annotations

import fnmatch
import re
from pathlib import PurePosixPath

# Files never copied into the agent's code copy and never shown to it.
SECRET_FILE_GLOBS = [
    ".env", ".env.*", "*.env", ".envrc", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", ".netrc", ".pgpass", ".npmrc", ".pypirc",
    "credentials", "credentials.json", "*.tfstate", "*.tfstate.*", "secrets.*", "*.secret", "*.secrets",
    ".htpasswd", "*.kdbx", "service-account*.json",
]
SECRET_FILE_ALLOW = [".env.example", ".env.sample", ".env.template", "*.env.example"]


def is_secret_file(path: str) -> bool:
    name = PurePosixPath(path).name
    if any(fnmatch.fnmatch(name, g) for g in SECRET_FILE_ALLOW):
        return False
    return any(fnmatch.fnmatch(name, g) for g in SECRET_FILE_GLOBS)


_KEYWORDS = r"(?:pass(?:word|wd)?|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|client[_-]?secret|auth[_-]?key|credentials?|session[_-]?key|signing[_-]?key|encryption[_-]?key|dsn)"

_PATTERNS: list[tuple[str, re.Pattern, str | None]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), None),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), None),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})\b"), None),
    ("gitlab_token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"), None),
    ("slack_token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b"), None),
    ("stripe_key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b"), None),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), None),
    ("openai_key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b"), None),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), None),
    ("bearer", re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 [MASKED:token]"),
    # scheme://user:password@host  -> keep user and host
    ("url_password", re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]*://[^\s:/@]+:)([^\s@/]+)(@)"), r"\1[MASKED:password]\3"),
    # key = value / key: value / "key": "value" / KEY=value
    ("assignment", re.compile(
        r"(?i)(\b[\w.-]*" + _KEYWORDS + r"[\w.-]*\b[\"']?\s*(?:=|:|=>)\s*)([\"']?)([^\s\"',;}{]{4,})(\2)"),
        r"\1\2[MASKED:secret]\4"),
]

# Values that look like a secret assignment but are not.
_SAFE_VALUES = re.compile(
    r"(?i)^(?:\[MASKED:[a-z_]+\]|true|false|null|none|nil|undefined|required|optional|changeme|"
    r"\$\{?[A-Z_][A-Z0-9_]*\}?|os\.environ.*|process\.env.*|getenv.*|env\(.*|settings\..*|config\..*|"
    r"str|string|int|bool|self\..*|\*+|<[^>]+>|\{\{.*\}\}|%\(.*\)s)$"
)


def mask(text: str) -> str:
    if not text:
        return text
    for name, pat, repl in _PATTERNS:
        if name == "assignment":
            def _sub(m: re.Match) -> str:
                if _SAFE_VALUES.match(m.group(3)) or m.group(3).startswith(("(", "[")):
                    return m.group(0)
                return f"{m.group(1)}{m.group(2)}[MASKED:secret]{m.group(4)}"
            text = pat.sub(_sub, text)
        elif repl is None:
            text = pat.sub(f"[MASKED:{name}]", text)
        else:
            text = pat.sub(repl, text)
    return text
