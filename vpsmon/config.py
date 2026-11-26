"""Config file (/etc/vpsmon/config.yaml). Secrets are NOT stored here; see secrets_store.py."""
from __future__ import annotations

import os
import re
import tempfile
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from . import paths


class VPS(BaseModel):
    name: str
    ip: str
    port: int = 22
    user: str
    notes: str = ""

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", v):
            raise ValueError("name: letters, digits, . _ - only")
        return v


class LLM(BaseModel):
    model: str = "anthropic/claude-opus-5-5"
    base_url: Optional[str] = None
    context_window: Optional[int] = None  # override when LiteLLM does not know the model


class Limits(BaseModel):
    investigation_max_tokens: int = 2_000_000
    memory_max_tokens: int = 3_000_000


class JevThresholds(BaseModel):
    # server config writes
    matches_explanation_min: float = 0.9
    risky_max: float = 0.1
    outside_scope_max: float = 0.1
    # code logging patches
    code_only_logging_min: float = 0.9
    code_changes_behavior_max: float = 0.1
    code_logs_sensitive_max: float = 0.1


class Jev(BaseModel):
    url: Optional[str] = None
    thresholds: JevThresholds = Field(default_factory=JevThresholds)
    max_attempts: int = 3
    timeout_s: int = 60


class Repo(BaseModel):
    quiet_minutes: int = 5
    extra_excludes: list[str] = Field(default_factory=list)
    max_file_size_kb: int = 2048


class SSH(BaseModel):
    extra_read_commands: list[str] = Field(default_factory=list)  # regexes on a whole simple command
    command_timeout_s: int = 30

    @field_validator("extra_read_commands")
    @classmethod
    def _regexes(cls, v: list[str]) -> list[str]:
        for p in v:
            re.compile(p)
        return v


class Agent(BaseModel):
    compaction_threshold: float = 0.75
    compaction_max_tokens: int = 120_000  # compact at this size even if the model's window is much bigger
    keep_recent_tool_results: int = 10      # older tool results are trimmed to a short preview
    system_md_max_chars: int = 6000
    script_timeout_s: int = 60


class Server(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8080


class Config(BaseModel):
    codebase_path: str
    access_mode: Literal["read_only", "read_write"] = "read_only"
    vps: list[VPS] = Field(default_factory=list)
    llm: LLM = Field(default_factory=LLM)
    limits: Limits = Field(default_factory=Limits)
    prometheus_url: str
    jev: Jev = Field(default_factory=Jev)
    repo: Repo = Field(default_factory=Repo)
    ssh: SSH = Field(default_factory=SSH)
    agent: Agent = Field(default_factory=Agent)
    server: Server = Field(default_factory=Server)

    @model_validator(mode="after")
    def _unique_vps(self) -> "Config":
        names = [v.name for v in self.vps]
        if len(names) != len(set(names)):
            raise ValueError("VPS names must be unique")
        return self

    def get_vps(self, name: str) -> VPS:
        for v in self.vps:
            if v.name == name:
                return v
        raise KeyError(f"unknown VPS: {name}")


_cache: Optional[Config] = None


def exists() -> bool:
    return paths.config_file().exists()


def load(force: bool = False) -> Config:
    global _cache
    if _cache is None or force:
        with open(paths.config_file()) as f:
            _cache = Config.model_validate(yaml.safe_load(f) or {})
    return _cache


def save(cfg: Config) -> None:
    global _cache
    paths.ensure_dirs()
    data = cfg.model_dump(mode="json")
    target = paths.config_file()
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".config.")
    with os.fdopen(fd, "w") as f:
        f.write("# VPS Monitor config. Edited by the dashboard; hand edits are fine.\n")
        f.write("# Secrets (SSH keys, API keys) are NOT here; they are encrypted in the data folder.\n")
        yaml.safe_dump(data, f, sort_keys=False)
    os.chmod(tmp, 0o640)
    os.replace(tmp, target)
    _cache = cfg
