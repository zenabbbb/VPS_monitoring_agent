import pytest

from vpsmon.readallow import check

ALLOWED = [
    "sudo docker ps --format '{{.Names}}'", "sudo docker inspect api-1", "cat /etc/nginx/nginx.conf",
    "grep -rn error_log /etc/nginx", "ps aux | grep nginx", "ss -tlnp 2>/dev/null", "systemctl status nginx -n0 --no-pager",
    "crontab -l", "ls -la /var/log", "journalctl -F _SYSTEMD_UNIT", "python3 --version", "nginx -T",
    "head -50 /etc/postgresql/15/main/postgresql.conf", "dpkg -l nginx", "free -m && df -h && nproc",
]
REFUSED = [
    "docker logs api", "cat /var/log/syslog", "cat /var/l*/syslog", "grep -r foo /", "cat /srv/app/logs/app.log",
    "systemctl restart nginx", "journalctl -u nginx", "echo $(id)", "rm -rf /", "cat /etc/shadow",
    "cat /home/u/.ssh/id_rsa", "python3 -c 1", "cat /proc/1/environ", "find / -exec rm {} ;", "cat x > /tmp/y",
    "cat $HOME/x", "ls &", "(cat /etc/hosts)", "A=1 ls", "tail -f /var/log/nginx/access.log", "docker compose config",
    "cat /etc/app/.env", "sudo docker inspect -f '{{.Config.Env}}' api", "docker inspect --format={{json .Config.Env}} api", "sudo -u root cat /etc/hosts", "env", "printenv", "systemctl status nginx --no-pager",
]


@pytest.mark.parametrize("cmd", ALLOWED)
def test_allowed(cmd):
    ok, why = check(cmd)
    assert ok, why


@pytest.mark.parametrize("cmd", REFUSED)
def test_refused(cmd):
    assert not check(cmd)[0]


def test_extra_patterns():
    assert not check("acme-admin status")[0]
    assert check("acme-admin status", [r"acme-admin status"])[0]
