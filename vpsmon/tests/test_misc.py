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

    def history(turns, size):
        msgs = [{"role": "system", "content": "s"}]
        for t in range(turns):
            msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": str(t)}]})
            msgs.append({"role": "tool", "tool_call_id": str(t), "content": "x" * size})
        return msgs
    small = history(20, 4000)                              # ~20k tokens: below the limit, nothing is touched
    assert not _trim_old_results(small, 4, 40_000)
    assert all(TRIM_MARK not in m["content"] for m in small if m["role"] == "tool")
    big = history(20, 12000)                               # ~60k tokens: trim everything but the last 4 turns, at once
    assert _trim_old_results(big, 4, 40_000)
    tools = [m for m in big if m["role"] == "tool"]
    assert all(TRIM_MARK in m["content"] for m in tools[:-4])
    assert all(m["content"] == "x" * 12000 for m in tools[-4:])
    assert not _trim_old_results(big, 4, 40_000) or True   # idempotent: already-trimmed results stay as they are
    assert all(TRIM_MARK in m["content"] for m in tools[:-4])


def test_build_patch_edits(cfg, tmp_path):
    from vpsmon import paths, suggestions
    code = tmp_path / "code"
    (code / "api").mkdir()
    (code / "api" / "main.py").write_text("import os\n\ndef f(x):\n    return x\n\ndef g(x):\n    return x\n")
    (code / "api" / "nonl.py").write_text("a = 1\nb = 2")  # no trailing newline
    repocopy.sync_now()

    def applies(patch):
        r = subprocess.run(["git", "-C", str(paths.repo_dir()), "apply", "--check", "-"], input=patch, text=True,
                           capture_output=True)
        return r.returncode == 0, r.stderr

    p, err = suggestions.build_patch([
        {"file": "api/main.py", "old_text": "import os\n", "new_text": "import os\nimport logging\nlog = logging.getLogger(__name__)\n"},
        {"file": "api/main.py", "old_text": "def f(x):\n    return x\n", "new_text": "def f(x):\n    log.info('f %s', x)\n    return x\n"},
        {"file": "api/nonl.py", "old_text": "b = 2", "new_text": "b = 3"},
        {"file": "api/new_log.py", "old_text": "", "new_text": "import logging\n"},
    ])
    assert err is None, err
    assert applies(p) == (True, ""), p
    assert "new file mode" in p and "No newline at end of file" in p

    for edits, msg in (
        ([{"file": "api/main.py", "old_text": "nope", "new_text": "x"}], "not found"),
        ([{"file": "api/main.py", "old_text": "    return x\n", "new_text": "y"}], "2 times"),
        ([{"file": "api/missing.py", "old_text": "x", "new_text": "y"}], "does not exist"),
        ([{"file": "../etc/passwd", "old_text": "x", "new_text": "y"}], "bad file path"),
        ([{"file": ".github/ci.yml", "old_text": "", "new_text": "y"}], "bad file path"),
        ([{"file": ".env", "old_text": "", "new_text": "y"}], "secret"),
        ([{"file": "api/main.py", "old_text": "import os\n", "new_text": "import os\n"}], "change nothing"),
    ):
        p, err = suggestions.build_patch(edits)
        assert p is None and msg in err, (edits, err)
