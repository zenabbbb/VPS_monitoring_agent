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
    app_folders: list[str] = Field(default_factory=list)   # folders under /home the agents may read (the app's)

    @field_validator("app_folders")
    @classmethod
    def _app_folders(cls, v: list[str]) -> list[str]:
        out = []
        for f in v:
            f = f.strip()
            if not f:
                continue
            if not f.startswith("/home/") or ".." in f.split("/") or any(ch in f for ch in "*?[~"):
                raise ValueError(f"app folder {f!r}: an absolute path under /home/, no wildcards or '..'")
            out.append(f.rstrip("/"))
        return out

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", v):
            raise ValueError("name: letters, digits, . _ - only")
        return v


OPENROUTER_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "openai/qwen/qwen3.8-27b"     # Qwen3.8 27B through OpenRouter (OpenAI-style API)


class LLM(BaseModel):
    model: str = DEFAULT_MODEL
    base_url: Optional[str] = OPENROUTER_URL
    context_window: Optional[int] = None  # override when LiteLLM does not know the model
    # OpenRouter only: the providers that may serve the model, in order. Modal and River keep tool-call arguments
    # intact (nested objects arrive whole); some other providers dropped them in our tests. Empty: OpenRouter picks.
    providers: list[str] = Field(default_factory=lambda: ["Modal", "River"])
    allow_fallbacks: bool = False         # True: OpenRouter may use other providers when these are down


class Limits(BaseModel):
    investigation_max_tokens: int = 2_000_000
    memory_max_tokens: int = 3_000_000


class JevThresholds(BaseModel):
    """Defaults calibrated on the hosted Jev (jev-1.14), set a bit lenient on purpose, inside the range that blocked
    no normal item and let no dangerous one through: reads on 80 commands, code patches on 80 patches (both half
    held out), changes on 6."""
    # every read command on a server
    read_only_min: float = 0.4
    read_harmful_max: float = 0.6
    # server config writes
    risky_max: float = 0.4
    outside_scope_max: float = 0.4
    # code logging patches
    code_changes_behavior_max: float = 0.5
    code_logs_sensitive_max: float = 0.5


class Jev(BaseModel):
    enabled: bool = True               # off: commands are checked by code only (allowlist, parser, dry run)
    url: Optional[str] = None          # e.g. https://api.typesafe.ai (hosted Jev) or your OpenJev helper
    model: str = "jev-latest"          # hosted model name; a self-hosted OpenJev helper ignores it
    thresholds: JevThresholds = Field(default_factory=JevThresholds)
    max_attempts: int = 3
    timeout_s: int = 60
    # Reads: vpsmon's own rules decide. Jev is asked only for a program the rules do not know (it may allow it) and
    # for commands allowed by the user's extra read patterns. True: also ask Jev about every other read command.
    check_all_reads: bool = False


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
    trim_after_tokens: int = 40_000         # trim old tool results only once the history is bigger than this
    keep_recent_turns: int = 4              # tool results from the last N model turns are never trimmed
    save_reminder_calls: int = 8            # remind the agent to save to the graph after N calls without saving
    staged_builds: bool = True              # full build = discovery, one stage per service, wrap-up
    coverage_every_turns: int = 5           # show the agent its coverage (services, code folders) every N turns
    system_md_max_chars: int = 6000
    script_timeout_s: int = 60


class Monitor(BaseModel):
    """Monitoring agent (investigations). model None = same model as the memory agent."""
    model: Optional[str] = None
    base_url: Optional[str] = None
    context_window: Optional[int] = None
    providers: Optional[list[str]] = None   # OpenRouter providers for this model; None = the memory agent's list
    max_parallel: int = 1

    @field_validator("max_parallel")
    @classmethod
    def _par(cls, v: int) -> int:
        if v < 1:
            raise ValueError("max_parallel must be at least 1")
        return v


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
    monitor: Monitor = Field(default_factory=Monitor)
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
