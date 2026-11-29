"""Where vpsmon keeps its files. Override with VPSMON_ETC / VPSMON_DATA (used in dev and tests)."""
import os
from pathlib import Path


def etc_dir() -> Path:
    return Path(os.environ.get("VPSMON_ETC", "/etc/vpsmon"))


def data_dir() -> Path:
    return Path(os.environ.get("VPSMON_DATA", "/var/lib/vpsmon"))


def config_file() -> Path:
    return etc_dir() / "config.yaml"


def master_key_file() -> Path:
    return etc_dir() / "master.key"


def secrets_file() -> Path:
    return data_dir() / "secrets.enc"


def db_file() -> Path:
    return data_dir() / "vpsmon.db"


def repo_dir() -> Path:
    """The agent's private git copy of the codebase. Never pushed."""
    return data_dir() / "repo"


def patches_dir() -> Path:
    return data_dir() / "patches"


def memory_dir() -> Path:
    return data_dir() / "memory"


def known_hosts_file() -> Path:
    return data_dir() / "known_hosts"


def ensure_dirs() -> None:
    for d in (etc_dir(), data_dir(), patches_dir(), memory_dir()):
        d.mkdir(parents=True, exist_ok=True)
