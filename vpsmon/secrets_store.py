"""Secrets encrypted on disk (Fernet). The master key lives in a root-only file in /etc/vpsmon.

Protects against leaked backups/copies of the data folder. Does not protect against root on the
running machine (nothing can, the app needs the keys).
"""
from __future__ import annotations

import json
import os
import tempfile
import threading

from cryptography.fernet import Fernet

from . import paths

_lock = threading.Lock()


def _key() -> bytes:
    p = paths.master_key_file()
    if not p.exists():
        paths.ensure_dirs()
        key = Fernet.generate_key()
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
        return key
    return p.read_bytes().strip()


def _read_all() -> dict:
    p = paths.secrets_file()
    if not p.exists():
        return {}
    return json.loads(Fernet(_key()).decrypt(p.read_bytes()))


def _write_all(data: dict) -> None:
    paths.ensure_dirs()
    token = Fernet(_key()).encrypt(json.dumps(data).encode())
    target = paths.secrets_file()
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".secrets.")
    with os.fdopen(fd, "wb") as f:
        f.write(token)
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)


def get(name: str) -> str | None:
    with _lock:
        return _read_all().get(name)


def set_many(values: dict[str, str | None]) -> None:
    """Empty string or None deletes."""
    with _lock:
        data = _read_all()
        for k, v in values.items():
            if v:
                data[k] = v
            else:
                data.pop(k, None)
        _write_all(data)


def names() -> set[str]:
    with _lock:
        return set(_read_all().keys())


def ssh_key_name(vps: str) -> str:
    return f"ssh_key:{vps}"
