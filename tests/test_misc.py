import subprocess

import pytest

from vpsmon import repocopy, sandbox, secrets_store
from vpsmon.secretfilter import mask


def test_mask():
    t = mask("DATABASE_URL=postgres://app:hunter2pw@db/x\npassword = 'abcd1234'\nmax_connections = 100\ntoken=os.environ['T']")
    assert "hunter2pw" not in t and "abcd1234" not in t and "max_connections = 100" in t and "os.environ" in t


def test_secrets_roundtrip():
    secrets_store.set_many({"llm_api_key": "k1", "ssh_key:a": "x"})
    assert secrets_store.get("llm_api_key") == "k1"
    secrets_store.set_many({"llm_api_key": ""})
    assert secrets_store.get("llm_api_key") is None
    from vpsmon import paths
    assert b"k1" not in paths.secrets_file().read_bytes()


def test_repocopy(cfg, tmp_path):
    code = tmp_path / "code"
    (code / "api").mkdir()
    (code / "api" / "main.py").write_text("print(1)\n")
    (code / ".env").write_text("SECRET=1\n")
    (code / "node_modules" / "x").mkdir(parents=True)
    (code / "node_modules" / "x" / "i.js").write_text("x")
    (code / "data").mkdir()
    (code / "data" / "big.csv").write_text("x")
    cfg.repo.extra_excludes = ["data/"]
    from vpsmon import config
    config.save(cfg)
    sha = repocopy.sync_now()
    assert sha
    files = subprocess.run(["git", "-C", str(tmp_path / "data" / "repo"), "ls-files"], capture_output=True, text=True).stdout.split()
    assert files == ["api/main.py"]
    assert repocopy.sync_now() is None
    (code / "api" / "main.py").write_text("print(2)\n")
    assert repocopy.sync_now() != sha


@pytest.mark.skipif(not sandbox.available(), reason="no bwrap")
async def test_sandbox(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "f.py").write_text("x=1\n")
    r = await sandbox.run_script(repo, "python", "import os,socket\nprint(sorted(os.listdir('.')))\n"
                                 "try:\n  socket.create_connection(('1.1.1.1',80),2)\n  print('NET')\nexcept OSError:\n  print('nonet')\n"
                                 "try:\n  open('g','w')\nexcept OSError:\n  print('ro')\n")
    assert "['f.py']" in r.stdout and "nonet" in r.stdout and "ro" in r.stdout, r.text()


def test_trim_old_tool_results():
    from vpsmon.agent.runner import TRIM_MARK, _trim_old_results
    msgs = [{"role": "system", "content": "s"}] + [{"role": "tool", "tool_call_id": str(i), "content": "x" * 5000} for i in range(15)]
    _trim_old_results(msgs, 10)
    tools = [m for m in msgs if m["role"] == "tool"]
    assert all(TRIM_MARK in m["content"] for m in tools[:5])
    assert all(m["content"] == "x" * 5000 for m in tools[5:])
    before = [m["content"] for m in msgs]
    _trim_old_results(msgs, 10)  # idempotent
    assert [m["content"] for m in msgs] == before
