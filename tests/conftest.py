import os
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    etc, data = tmp_path / "etc", tmp_path / "data"
    monkeypatch.setenv("VPSMON_ETC", str(etc))
    monkeypatch.setenv("VPSMON_DATA", str(data))
    from vpsmon import config, db
    config._cache = None
    db.init()
    yield tmp_path
    config._cache = None


@pytest.fixture
def cfg(tmp_path):
    from vpsmon import config
    code = tmp_path / "code"
    code.mkdir()
    c = config.Config(codebase_path=str(code), prometheus_url="http://127.0.0.1:1",
                      vps=[config.VPS(name="vps-1", ip="127.0.0.1", user="monitor")])
    c.agent.staged_builds = False   # older agent tests check the one-conversation loop; staged tests turn it on
    config.save(c)
    return c
