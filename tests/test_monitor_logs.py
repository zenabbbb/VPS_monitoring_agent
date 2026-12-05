"""Monitoring agent, the batch of 2026-11-30: read_log (and log times), the head-and-tail cut, refs and the evidence
check, budget reminders, playbooks, forum search, and the start context."""
from __future__ import annotations

import json
import re
import shlex
from datetime import datetime, timedelta, timezone

import pytest

from vpsmon import config, db, ssh
from vpsmon.llm import Reply
from vpsmon.monitor import forums, logs, logtime, playbooks, prompts
from vpsmon.monitor import runner as inv
from vpsmon.monitor import tools as mtools

T0 = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)


def _iso_log(n: int, every_s: int = 10, error_every: int = 50, trace: bool = True) -> str:
    out = []
    for i in range(n):
        t = (T0 + timedelta(seconds=i * every_s)).strftime("%Y-%m-%d %H:%M:%S,123")
        if i % error_every == 0:
            out.append(f"[{t}: ERROR/Worker-{i % 3}] Task fetch_rates[{i:08x}-aaaa-bbbb-cccc-0123456789ab] raised: "
                       f"OSError('could not connect to 10.0.0.{i % 9}')")
            if trace:
                out += ["Traceback (most recent call last):", '  File "rates.py", line 12, in fetch', "OSError: boom"]
        else:
            out.append(f"[{t}: INFO/MainProcess] Task fetch_rates[{i}] succeeded in 0.01s")
    return "\n".join(out) + "\n"


class FakeServer:
    """Answers the commands read_log sends, from in-memory files."""

    def __init__(self, files: dict[str, str], denied: set[str] = frozenset(), tz: str = "+0000"):
        self.files, self.denied, self.tz, self.cmds = files, set(denied), tz, []

    def _file(self, p, sudo):
        if p in self.denied and not sudo:
            raise PermissionError(p)
        if p not in self.files:
            raise FileNotFoundError(p)
        return self.files[p]

    async def run(self, vps, command, timeout=None, raw=False, input=None, max_output=None, keep="head"):
        self.cmds.append(command)
        sudo = command.startswith("sudo -n ")
        cmd = command[8:] if sudo else command
        try:
            out = self._exec(cmd, sudo)
        except PermissionError as e:
            return ssh.Result(1, "", f"cannot open '{e}' for reading: Permission denied")
        except FileNotFoundError as e:
            return ssh.Result(1, "", f"cannot open '{e}': No such file or directory")
        if out is None:
            return ssh.Result(1, "", "")
        return ssh.Result(0, out, "")

    def _exec(self, cmd, sudo):
        if cmd.startswith("date"):
            return f"{int(T0.timestamp())} UTC {self.tz}\n" if "%s" in cmd else f"{self.tz}\n"
        stages = [shlex.split(x) for x in cmd.split(" | ")]
        data = None
        for st in stages:
            prog, args = st[0], st[1:]
            if prog == "stat":
                return f"{len(self._file(args[-1], sudo))} {int(T0.timestamp()) + 99999}\n"
            if prog == "ls":
                d = args[-1]
                return "".join(f"-rw-r----- 1 u g {len(v)} {int(T0.timestamp())} {k.rsplit('/', 1)[1]}\n"
                               for k, v in self.files.items() if k.startswith(d + "/"))
            if prog in ("head", "tail"):
                if args[-1].startswith("/"):
                    data = self._file(args[-1], sudo)
                    args = args[:-1]
                flag, val = args[0], args[1]
                if flag == "-c":
                    if prog == "head":
                        data = data[:int(val)]
                    elif val.startswith("+"):
                        data = data[int(val[1:]) - 1:]
                    else:
                        data = data[-int(val):]
                else:
                    lines = data.splitlines(keepends=True)
                    data = "".join(lines[:int(val)] if prog == "head" else lines[-int(val):])
            elif prog == "grep":
                path = args[-1] if args[-1].startswith("/") else None
                rest = args[:-1] if path else args
                if path:
                    data = self._file(path, sudo)
                ic = "-i" in rest
                pat = [a for a in rest if not a.startswith("-") and not a.isdigit()][-1]
                rx = re.compile(pat, re.I if ic else 0)
                hits = [l + "\n" for l in data.splitlines() if rx.search(l)]
                if not hits:
                    return None
                data = "".join(hits)
            else:
                raise AssertionError(f"unexpected command {cmd}")
        return data


@pytest.fixture
def srv(cfg, monkeypatch):
    cfg.jev.enabled = False
    config.save(cfg)

    def make(files, **kw):
        s = FakeServer(files, **kw)
        monkeypatch.setattr(ssh, "run", s.run)
        return s
    return make


def ctx():
    return mtools.InvContext(0, None)


# ---------- times ----------

def test_time_formats_and_detection():
    utc = timezone.utc
    cases = {
        "WARNING 2026-11-29 21:28:48,238 django.security log Forbidden": "iso",
        "[2026-11-27 17:06:54,707: INFO/MainProcess] Connected": "iso",
        '127.0.0.1 - - [29/Nov/2026:21:27:47 +0000] "GET / HTTP/1.1" 200': "clf",
        "2026/11/26 12:53:40 [error] 1431#1431: connect() failed": "iso",
        "2026-11-26 12:53:25.782 UTC [1320] LOG:  starting": "iso",
        "9169:C 27 Nov 2026 17:04:55.802 # Redis is starting": "day-month-year",
        "Nov 30 10:04:12 vps-1 app[123]: error": "syslog",
    }
    for line, name in cases.items():
        f = logtime.detect([line] * 5, utc)
        assert f and f.name == name, line
        assert logtime.line_time(line, f, utc).year == 2026
    assert logtime.detect(['{"label":"http","level":"info","message":"  --> GET / 200 9ms"}'] * 10) is None
    # stack traces are many untimed lines: a few timed ones are enough
    assert logtime.detect(["[2026-11-27 17:06:54,707: ERROR] x"] * 3 + ["  File 'a.py', line 1"] * 50).name == "iso"
    c = logtime.detect(["[30.11.26 10h04] ERROR x"] * 5, custom="[%d.%m.%y %Hh%M]")
    assert c and logtime.line_time("[30.11.26 10h04] ERROR x", c) == datetime(2026, 11, 30, 10, 4, tzinfo=utc)
    # a time without zone is the server's time zone
    f = logtime.FORMATS[0]
    assert logtime.line_time("2026-11-30 12:00:00 x", f, timezone(timedelta(hours=2))).hour == 10
    now = datetime(2026, 11, 30, 12, 0, tzinfo=utc)
    assert logtime.parse_when("-1h", now) == now - timedelta(hours=1)
    assert logtime.parse_when("10:04", now) == now.replace(hour=10, minute=4)
    assert logtime.parse_when("nonsense", now) is None


def test_cut_middle_keeps_start_and_newest():
    text = "\n".join(f"line {i}" for i in range(5000))
    out = ssh.cut_middle(text, 2000)
    assert out.startswith("line 0\n") and out.rstrip().endswith("line 4999") and "in the middle cut" in out
    assert len(out) <= 2100
    r = ssh.Result(0, text, "")
    assert "line 4999" in r.text(2000, keep="both") and "line 4999" not in r.text(2000)


# ---------- read_log ----------

async def test_size_first_and_big_unfiltered_refused(srv):
    srv({"/var/log/app/worker.log": _iso_log(40_000)})
    out = await logs.read_log(ctx(), "vps-1", source="/var/log/app/worker.log")
    assert "MB" in out.splitlines()[0] and "format iso" in out and "too big to read without a limit" in out
    size = await logs.read_log(ctx(), "vps-1", source="/var/log/app/worker.log", mode="size")
    assert "2026-11-30 08:00:00 UTC to" in size


async def test_window_in_a_big_file_by_offset_search(srv):
    s = srv({"/var/log/app/worker.log": _iso_log(60_000, every_s=2)})    # > 2 MB
    out = await logs.read_log(ctx(), "vps-1", source="/var/log/app/worker.log", since="2026-11-30 09:00:00",
                              until="2026-11-30 09:01:00", max_lines=1000)
    times = re.findall(r"\[2026-11-30 (\d\d:\d\d:\d\d)", out)
    assert times and min(times) >= "09:00:00" and max(times) <= "09:01:00"
    assert "31 entries" in out                                         # 09:00:00 .. 09:01:00 every 2 s
    assert "Traceback" in out                                          # untimed lines stay with their entry
    assert any(c.startswith("tail -c +") for c in s.cmds)              # read by offset, not the whole file
    assert not any(c.startswith("head -c") and int(c.split()[2]) > 3_000_000 for c in s.cmds)


async def test_patterns_and_count(srv):
    srv({"/var/log/app/worker.log": _iso_log(3000)})
    pat = await logs.read_log(ctx(), "vps-1", source="/var/log/app/worker.log", level="error", mode="patterns")
    assert "60 entries" in pat and "different shapes" in pat
    assert "Task fetch_rates[<id>] raised" in pat or "fetch_rates[<hex>" in pat or "fetch_rates[" in pat
    assert "10.0.0." not in pat.split("example:")[0].split("shape:")[-1]   # IPs replaced in the shape
    cnt = await logs.read_log(ctx(), "vps-1", source="/var/log/app/worker.log", pattern="raised", mode="count",
                              since="2026-11-30 08:00:00", until="2026-11-30 08:59:59")
    assert "matching entries" in cnt and "per " in cnt


async def test_file_without_times(srv):
    srv({"/var/log/outline/web.log": "\n".join('{"label":"http","message":"GET / 200"}' for _ in range(20000))})
    out = await logs.read_log(ctx(), "vps-1", source="/var/log/outline/web.log", since="-1h")
    assert "NO times" in out and "can't be used" in out and "journal:" in out
    out = await logs.read_log(ctx(), "vps-1", source="/var/log/outline/web.log", last=3)
    assert "3 entries" in out


async def test_permission_denied_retries_with_sudo(srv):
    s = srv({"/var/log/nginx/access.log": '127.0.0.1 - - [30/Nov/2026:08:00:00 +0000] "GET / HTTP/1.1" 200 1\n' * 10},
            denied={"/var/log/nginx/access.log"})
    out = await logs.read_log(ctx(), "vps-1", source="/var/log/nginx/access.log", last=5)
    assert "5 entries" in out and "format clf" in out
    assert any(c.startswith("sudo -n stat") for c in s.cmds)


async def test_missing_file_is_an_error_not_no_times(srv):
    srv({})
    out = await logs.read_log(ctx(), "vps-1", source="/var/log/nope.log", last=5)
    assert out.startswith("ERROR") and "No such file" in out


async def test_journal_and_docker_commands(cfg, monkeypatch):
    cfg.jev.enabled = False
    config.save(cfg)
    seen = []

    async def fake_run(vps, command, timeout=None, raw=False, **kw):
        seen.append(command)
        if command.startswith("date"):
            return ssh.Result(0, "+0000\n", "")
        return ssh.Result(0, "2026-11-30T08:00:01+0000 vps-1 nginx[1]: started\n", "")
    monkeypatch.setattr(ssh, "run", fake_run)
    out = await logs.read_log(ctx(), "vps-1", source="journal:nginx", since="2026-11-30 08:00", level="error",
                              pattern="refused")
    j = seen[-1]
    assert j.startswith("journalctl -u nginx") and "--since '2026-11-30 08:00:00 UTC'" in j and "-p err" in j \
        and "-g refused" in j and "1 entries" in out
    await logs.read_log(ctx(), "vps-1", source="docker:web", since="2026-11-30 08:00", last=50)
    assert seen[-1].startswith("docker logs --timestamps --since 2026-11-30T08:00:00Z") and seen[-1].endswith("2>&1")


class FakeDocker:
    """Answers docker commands like a server where the login user needs sudo for docker but not for files."""
    INSPECT = "/api-1|running|2026-11-30T07:55:00.123456789Z|3|0|false|json-file|api"

    def __init__(self, denied_plain: bool = True, containers: dict[str, str] | None = None,
                 log: str = "2026-11-30T08:00:01.000000000Z started\n"):
        self.cmds, self.denied_plain, self.log = [], denied_plain, log
        self.containers = containers if containers is not None else {"api-1": "api"}

    async def run(self, vps, command, timeout=None, raw=False, **kw):
        self.cmds.append(command)
        sudo = command.startswith("sudo -n ")
        cmd = command[8:] if sudo else command
        if cmd.startswith("date"):
            return ssh.Result(0, "+0000\n", "")
        if not cmd.startswith("docker"):
            return ssh.Result(0, "", "")
        if self.denied_plain and not sudo:
            msg = "permission denied while trying to connect to the Docker daemon socket at unix:///var/run/docker.sock"
            return ssh.Result(1, msg + "\n", "") if cmd.endswith("2>&1") else ssh.Result(1, "", msg)
        argv = shlex.split(cmd.replace(" 2>&1", ""))
        if argv[1] == "inspect":
            name = argv[-1]
            if name not in self.containers:
                return ssh.Result(1, "", f"Error: No such container: {name}")
            return ssh.Result(0, self.INSPECT.replace("api-1", name).replace("|api", "|" + self.containers[name]) + "\n", "")
        if argv[1] == "ps":
            flt = [x.split("=", 2)[2] for x in argv if x.startswith("label=")]
            rows = [(n, s) for n, s in self.containers.items() if not flt or s == flt[0]]
            if flt:
                return ssh.Result(0, "".join(n + "\n" for n, _ in rows), "")
            return ssh.Result(0, "".join(f"{n}\tUp 2 hours\t{s}\n" for n, s in rows), "")
        if argv[1] == "logs":
            return ssh.Result(0, self.log, "")
        raise AssertionError(command)


async def test_docker_logs_denied_in_stdout_retries_with_sudo(cfg, monkeypatch):
    """docker logs runs with 2>&1, so the daemon's "permission denied" arrives in stdout; read_log must still retry
    with sudo. The sudo is remembered for docker only: file reads on the same server stay without sudo."""
    cfg.jev.enabled = False
    config.save(cfg)
    s = FakeDocker()
    monkeypatch.setattr(ssh, "run", s.run)
    c = ctx()
    out = await logs.read_log(c, "vps-1", source="docker:api-1", last=50)
    assert s.cmds[-1].startswith("sudo -n docker logs") and s.cmds[-1].endswith("2>&1"), s.cmds
    assert "1 entries" in out and c.log_sudo == {"vps-1|docker": True}
    assert "running, last started 2026-11-30 07:55:00 UTC; 3 restarts; log driver json-file" in out
    assert "compose service api" in out
    await logs._run(c, "vps-1", ["stat", "-c", "%s %Y", "/var/log/syslog"])
    assert s.cmds[-1] == "stat -c '%s %Y' /var/log/syslog"


async def test_docker_log_line_saying_permission_denied_needs_no_sudo(cfg, monkeypatch):
    cfg.jev.enabled = False
    config.save(cfg)
    s = FakeDocker(denied_plain=False, log="2026-11-30T08:00:01.000000000Z open /data: permission denied\n")
    monkeypatch.setattr(ssh, "run", s.run)
    c = ctx()
    out = await logs.read_log(c, "vps-1", source="docker:api-1", last=50)
    assert not any(x.startswith("sudo") for x in s.cmds) and "1 entries" in out and not c.__dict__.get("log_sudo")


async def test_docker_compose_service_name_and_container_list(cfg, monkeypatch):
    cfg.jev.enabled = False
    config.save(cfg)
    s = FakeDocker(denied_plain=False, containers={"shop-api-1": "api", "shop-web-1": "web", "shop-web-2": "web"})
    monkeypatch.setattr(ssh, "run", s.run)
    out = await logs.read_log(ctx(), "vps-1", source="docker:api", last=10)
    assert "docker logs of shop-api-1 on vps-1 (compose service api)" in out and s.cmds[-1].endswith("shop-api-1 2>&1")
    out = await logs.read_log(ctx(), "vps-1", source="docker:web", last=10)
    assert "compose service with 2 containers" in out and "source=docker:shop-web-1" in out
    out = await logs.read_log(ctx(), "vps-1", source="docker:nope", last=10)
    assert "no container or compose service named nope" in out
    out = await logs.read_log(ctx(), "vps-1")
    assert "- docker:shop-api-1 (compose service api): Up 2 hours" in out and "No log sources in the memory" in out
    out = await logs.read_log(ctx(), "vps-1", service="web")
    assert "docker:shop-web-2" in out and "shop-api-1" not in out


async def test_docker_log_commands_pass_the_allowlist():
    """The commands read_log builds for containers pass vpsmon's own rules (log mode)."""
    from vpsmon import readallow
    for cmd in ["docker inspect --type container --format '" + logs.INSPECT_FMT + "' api-1",
                "docker ps -a --format '{{.Names}}\t{{.Status}}\t{{.Label \"com.docker.compose.service\"}}'",
                "docker ps -a --filter label=com.docker.compose.service=api --format '{{.Names}}'",
                "docker logs --timestamps --since 2026-11-30T08:00:00Z --until 2026-11-30T09:00:00Z --tail 50 api-1 2>&1"]:
        d = readallow.classify(cmd, allow_logs=True)
        assert d.ok, (cmd, d.reason)
        d = readallow.classify("sudo -n " + cmd, allow_logs=True)
        assert d.ok, (cmd, d.reason)


async def test_read_log_commands_pass_the_allowlist(srv):
    """Every command read_log builds is checked like any other read; nothing is refused for these."""
    s = srv({"/var/log/app/worker.log": _iso_log(60_000, every_s=2)})
    from vpsmon import readallow
    await logs.read_log(ctx(), "vps-1", source="/var/log/app/worker.log", around="2026-11-30 09:00", minutes=1)
    await logs.read_log(ctx(), "vps-1", source="/var/log/app/worker.log", pattern="raised", context=2)
    for c in s.cmds:
        assert readallow.classify(c, [], allow_logs=True).status == "allowed", c


# ---------- refs and the evidence check ----------

async def test_results_get_refs_and_report_points_to_them(srv):
    srv({"/var/log/app/worker.log": _iso_log(100)})
    c = ctx()
    out, err = await mtools.call(c, "read_log", json.dumps({"vps": "vps-1", "source": "/var/log/app/worker.log",
                                                            "last": 5}))
    assert not err and out.rstrip().endswith("[ref E1]")
    good = {"verdict": "root_cause", "confidence": 0.8, "title": "t", "summary": "s", "recommendation": "r",
            "services": ["api"], "evidence": [{"ref": "E1", "detail": "rates fail", "quote": "succeeded in 0.01s"}],
            "no_playbook_reason": "test"}
    res, err = await mtools.call(c, "submit_report", json.dumps(good))
    assert not err, res
    e = c.report["evidence"][0]
    assert e["checked"] and e["source"].startswith("log vps-1: /var/log/app/worker.log") and e["quote_found"]


async def test_bad_refs_are_sent_back_twice_then_saved_marked(srv):
    c = ctx()
    await mtools.call(c, "cheatsheet_search", "{}")                              # E1
    bad = {"verdict": "root_cause", "confidence": 0.8, "title": "t", "summary": "s", "recommendation": "r",
           "services": [], "evidence": [{"ref": "E9", "detail": "made up"}, {"ref": "E1", "detail": "ok",
                                                                               "quote": "not in it"}],
           "no_playbook_reason": "test"}
    for i in range(2):
        res, err = await mtools.call(c, "submit_report", json.dumps(bad))
        assert err and "ref E9 doesn't exist" in res and "your refs are E1-E1" in res and c.report is None
    res, err = await mtools.call(c, "submit_report", json.dumps(bad))
    assert not err
    ev = c.report["evidence"]
    assert ev[0]["checked"] is False and "not checked" in ev[0]["note"]     # kept, marked
    assert ev[1]["checked"] and ev[1]["quote_found"] is False and "quote not found" in ev[1]["note"]
    assert c.report["verdict"] == "root_cause"                              # one item is checked


async def test_root_cause_without_checked_evidence_is_lowered():
    c = ctx()
    rep = {"verdict": "root_cause", "confidence": 0.9, "title": "t", "summary": "s", "recommendation": "r",
           "services": [], "evidence": []}
    c.final = True                                                          # the last call: no send-back
    res, err = await mtools.call(c, "submit_report", json.dumps(rep))
    assert not err and c.report["verdict"] == "likely_cause" and "lowered from root cause" in c.report["summary"]


async def test_web_results_are_hints_not_evidence(cfg, monkeypatch):
    async def fake_search(q, count=5):
        return "1. A forum post"
    monkeypatch.setattr(forums.web, "search", fake_search)

    async def no_pkg(p, e=None):
        return [], ""
    monkeypatch.setattr(forums, "package_sites", no_pkg)
    c = ctx()
    out, err = await mtools.call(c, "web_search", json.dumps({"error": "OSError could not find a CA bundle"}))
    assert "a web hint, not evidence" in out and "HINTS" in out
    rep = {"verdict": "likely_cause", "confidence": 0.5, "title": "t", "summary": "s", "recommendation": "r",
           "services": [], "evidence": [{"ref": "E1", "detail": "a forum says so"}], "no_playbook_reason": "x"}
    res, err = await mtools.call(c, "submit_report", json.dumps(rep))
    assert err and "hint, not evidence" in res
    for _ in range(3):
        await mtools.call(c, "web_search", json.dumps({"error": "OSError could not find a CA bundle"}))
    out, err = await mtools.call(c, "web_search", json.dumps({"error": "OSError could not find a CA bundle"}))
    assert err and "used up" in out                                         # at most 3 per investigation


# ---------- forum search ----------

def test_forum_text_is_cleaned():
    raw = ("[2026-11-27 17:10:03,795: ERROR/Worker-2] Task x[fb64fe0a-3f9b-42c0-9834-732ee25514f7] OSError('no CA "
           "bundle, invalid path: /root/.ccr/ca-bundle.crt') host db.internal.example.com 10.0.0.5:5432 fe80::1 "
           "user=admin bob@corp.com token=abc123 https://api.corp.com/x 1764497052")
    out = forums.clean(raw)
    for bad in ("2026-11-27", "17:10:03", "fb64fe0a", "/root/.ccr", "db.internal.example.com", "10.0.0.5", "fe80",
                "admin", "bob@corp.com", "abc123", "api.corp.com", "1764497052"):
        assert bad not in out, bad
    assert "OSError" in out and "no CA bundle" in out


def test_forum_query_sites():
    q = forums.query("OSError could not find a suitable TLS CA certificate bundle", ["github.com/psf/requests"],
                     "2.32.3", "requests")
    assert q.startswith("requests 2.32.3 OSError")
    assert "site:github.com/psf/requests" in q and "site:stackoverflow.com" in q and "site:serverfault.com" in q
    assert forums._site("git+https://github.com/celery/celery.git") == "github.com/celery/celery"
    assert forums._site("https://opencollective.com/celery") is None
    assert forums._site("https://docs.djangoproject.com/") is None


# ---------- playbooks ----------

def test_playbooks_load_and_user_override(cfg):
    books = playbooks.load()
    assert set(books) == {"after-change", "app-process", "cache-store", "containers", "database", "host-resources",
                          "monitoring-itself", "outside-dependency", "queue-workers", "scheduled-jobs", "web-proxy"}
    assert all(b.when for b in books.values())
    d = playbooks.user_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "database.md").write_text("---\nname: database\nwhen: our own database list\n---\n1. check /data first\n")
    (d / "broken.md").write_text("no header")
    books = playbooks.load()
    assert books["database"].body == "1. check /data first" and books["database"].source == "yours"
    assert "database: our own database list" in playbooks.index_text()
    (d / "database.md").unlink()


def test_builtin_playbooks_name_no_products():
    """They teach how to organize the work for a kind of problem; the product-specific part is looked up."""
    prods = re.compile(r"\b(postgres|mysql|maria|mongo|redis|memcache|valkey|rabbit|kafka|celery|sidekiq|bull|nginx|"
                       r"apache|caddy|haproxy|django|rails|laravel|pretix|outline|smtp|postfix|exim|docker|kubernetes|"
                       r"kubectl|podman|certbot|letsencrypt|requests_ca|ssl_cert_file)", re.I)
    for b in playbooks.load().values():
        assert b.source == "built-in" and not prods.search(b.body + b.when), (b.name, prods.search(b.body + b.when))
        body = b.body.lower()
        assert "scope" in body or b.name == "after-change", b.name          # starts by scoping the symptom
        assert "nothing conclusive" in body or b.name == "after-change", b.name
        assert "web_search" in body or "search its" in body, b.name          # looks up product-specific causes
        assert "<report>" in body and "<rules>" in body and "<examples>" in body, b.name


class Model:
    def __init__(self, steps, tokens=100):
        self.steps, self.tokens, self.seen = list(steps), tokens, []

    async def complete(self, messages, tools=None, max_tokens=16000, **kw):
        self.seen.append([dict(m) for m in messages])
        if tools is None:
            return Reply({"role": "assistant", "content": "SUMMARY"}, 10, 10)
        step = self.steps.pop(0) if self.steps else "done"
        if isinstance(step, str):
            return Reply({"role": "assistant", "content": step}, self.tokens, 0)
        calls = [{"id": f"c{len(self.seen)}_{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
                 for i, (n, a) in enumerate(step)]
        return Reply({"role": "assistant", "content": "", "tool_calls": calls}, self.tokens, 0)


@pytest.fixture
async def loop(cfg, monkeypatch):
    cfg.jev.enabled = False
    config.save(cfg)
    monkeypatch.setattr(inv.llm, "context_window", lambda model=None: 100_000)
    inv.manager.tasks.clear()

    async def fake_run(vps, command, timeout=None, raw=False, **kw):
        if command.startswith("date"):
            return ssh.Result(0, f"{int(datetime.now(timezone.utc).timestamp()) + 300} CET +0100\n", "")
        return ssh.Result(0, "ok\n", "")
    monkeypatch.setattr(ssh, "run", fake_run)

    def use(m):
        monkeypatch.setattr(inv.llm, "complete", m.complete)
        return m
    yield use
    for t in list(inv.manager.tasks.values()):
        t.cancel()


async def _done(iid):
    import asyncio
    for _ in range(500):
        r = inv.get(iid)
        if r["status"] not in ("queued", "running"):
            await asyncio.sleep(0.05)
            return inv.get(iid)
        await asyncio.sleep(0.02)
    raise AssertionError(inv.get(iid))


async def test_start_context_time_clock_window_snapshot_playbooks(loop):
    from vpsmon.monitor import intake
    m = loop(Model([[("submit_report", {"verdict": "insufficient_evidence", "confidence": 0, "title": "t",
                                        "summary": "s", "recommendation": "", "services": [], "evidence": [],
                                        "no_playbook_reason": "test"})]]))
    start = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = intake.receive({"groupKey": "g", "alerts": [{"status": "firing", "startsAt": start, "labels": {
        "alertname": "NodeFilesystemAlmostFull", "instance": "vps-1:9100"}, "annotations": {}}]})
    rep = await _done(r["investigation_id"])
    first = m.seen[0][1]["content"]
    assert first.startswith("Now: ") and "Alert window:" in first and "until now" in first
    assert "vps-1: time zone CET +0100; its clock is" in first and "ahead" in first
    assert "$ vps-1: uptime" in first and "[ref E1]" in first
    assert "# Playbook:" not in first                                         # vpsmon sends none by itself
    assert "<playbooks>" in m.seen[0][0]["content"]                             # the list is in the prompt


async def test_reminders_at_50_and_80_percent(loop):
    m = loop(Model([[("update_plan", {"items": [{"step": "check the pool", "status": "in_progress"},
                                                 {"step": "check the disk", "status": "pending"}]})],
                    [("cheatsheet_search", {})], [("cheatsheet_search", {})], [("cheatsheet_search", {})],
                    [("cheatsheet_search", {})]], tokens=200))
    r = await _done(inv.manager.create(trigger="manual", question="q", max_tokens=1000)["id"])
    texts = [x["content"] for x in m.seen[-1] if x.get("role") == "tool"]     # the full history of the last call
    joined = "\n".join(texts)
    assert joined.count("half of this investigation's budget is used") == 1
    assert joined.count("80% of this investigation's budget is used") == 1
    assert "Open plan items: check the pool (in_progress); check the disk (pending)" in joined
    ev = [e["content"].get("message", "") for e in inv.events(r["id"]) if e["type"] == "info"]
    assert any(x.startswith("note at 50%") for x in ev) and any(x.startswith("reminder at 80%") for x in ev)


def test_playbook_commands_pass_the_allowlist():
    """Every `command` in a playbook is allowed, or the playbook says Jev decides or it is a promql/tool name."""
    from vpsmon import readallow
    for b in playbooks.load().values():
        for cmd in re.findall(r"`([^`]+)`", b.body):
            if not re.match(r"(cat|ls|ss|ps|df|du|ip|iostat|vmstat|journalctl|systemctl|supervisorctl|docker|redis-cli|"
                            r"timedatectl|promtool|openssl|find|stat|lsof|sensors|lsblk|crontab|sudo|uptime|free)\b", cmd):
                continue                                     # metric names, settings, messages, tool calls
            cmd = re.sub(r"<[^>]+>", "x", cmd).replace("...", "x")
            d = readallow.classify(cmd, [], allow_logs=True)
            assert d.status == "allowed" or "Jev decides" in b.body, (b.name, cmd, d.reason)



async def test_no_playbook_sends_the_report_back_once_then_saves(cfg):
    c = ctx()
    await mtools.call(c, "cheatsheet_search", "{}")                              # E1
    rep = {"verdict": "likely_cause", "confidence": 0.5, "title": "t", "summary": "s", "recommendation": "r",
           "services": [], "evidence": [{"ref": "E1", "detail": "x"}]}
    res, err = await mtools.call(c, "submit_report", json.dumps(rep))
    assert err and "you loaded no playbook" in res and c.report is None
    await mtools.call(c, "playbook", json.dumps({"name": sorted(playbooks.load())[0]}))
    res, err = await mtools.call(c, "submit_report", json.dumps(rep))
    assert not err and c.report["checks"]["playbooks"] == [sorted(playbooks.load())[0]]
    c2 = ctx()
    await mtools.call(c2, "cheatsheet_search", "{}")
    res, err = await mtools.call(c2, "submit_report", json.dumps({**rep, "no_playbook_reason": "none fits a typo"}))
    assert not err and c2.report["checks"]["no_playbook_reason"] == "none fits a typo"


async def test_plan_items_need_refs_and_land_in_the_report(cfg):
    c = ctx()
    await mtools.call(c, "cheatsheet_search", "{}")                              # E1
    out, err = await mtools.call(c, "update_plan", json.dumps({"items": [
        {"step": "connections", "status": "ruled_out", "ref": "E1", "note": "12 of 100"},
        {"step": "disk", "status": "done", "ref": "E7"},
        {"step": "locks", "status": "done"},
        {"step": "backup job", "status": "skipped"},
        {"step": "config", "status": "pending"}]}))
    assert not err and "[ruled out] connections (E1)" in out
    assert "Not checked (no valid ref): disk; locks" in out and "Skipped without a note: backup job" in out
    await mtools.call(c, "playbook", json.dumps({"name": sorted(playbooks.load())[0]}))
    await mtools.call(c, "submit_report", json.dumps({"verdict": "likely_cause", "confidence": 0.5, "title": "t",
                                                      "summary": "s", "recommendation": "r", "services": [],
                                                      "evidence": [{"ref": "E1", "detail": "x"}]}))
    plan = c.report["checks"]["plan"]
    assert [(p["step"], p["status"], p["checked"]) for p in plan] == [
        ("connections", "ruled_out", True), ("disk", "done", False), ("locks", "done", False)]
    assert plan[0]["source"].startswith("memory: cheatsheet")


async def test_alert_trends_use_raw_promql_strings_and_container_fallback(cfg, monkeypatch):
    """The server filter is a regex with escaped dots: in a "..." PromQL string that is a bad escape and Prometheus refuses
    the query, so it is a `raw` string. Container trends: by name, else by cgroup id (a cAdvisor that can't talk to
    docker has no names), and nothing for a server without containers."""
    from vpsmon import prom
    cfg.jev.enabled = False
    config.save(cfg)

    async def fake_run(vps, command, timeout=None, raw=False, **kw):
        return ssh.Result(1, "", "not here")
    monkeypatch.setattr(ssh, "run", fake_run)
    seen = []

    async def fake_query(q, start=None, end=None, step=None, max_series=20, max_points=40):
        seen.append(q)
        if "container_memory" in q and "name!=" in q:
            return "0 series"                                   # no names: the id form is tried next
        if "container_cpu" in q:
            return "0 series"                                   # neither form: left out
        return "1 series\nvalue 1"
    monkeypatch.setattr(prom, "query", fake_query)
    start = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    text = await inv._start_context({"alerts": [{"starts_at": start, "labels": {"instance": "vps-1:9100"}}]}, ctx())
    assert seen and all('instance=~"' not in q and "instance=~`" in q for q in seen), seen
    assert "vps-1 load (1 min) over the alert window" in text
    assert "top containers by memory (bytes) over the alert window" in text
    assert any("container_memory" in q and "id=~`" in q for q in seen)
    assert "top containers by CPU" not in text
