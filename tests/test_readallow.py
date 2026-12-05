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


# ---------- docker ----------

DOCKER_ALLOWED = [
    "sudo docker compose -p shop ps", "docker compose -f /opt/a/docker-compose.yml ps --format json",
    "docker compose ls --format json", "docker network ls", "docker volume ls", "docker volume inspect v",
    "docker container ls -a", "docker image ls", "docker system df", "docker system df -v", "docker system info",
    "docker image history nginx", "docker history nginx", "docker diff web", "docker compose -p x top",
    "docker compose images", "docker compose config --services", "docker compose -p x config --volumes",
    "docker events --since 2026-11-30T10:00:00 --until 2026-11-30T11:00:00 --filter type=container",
    "docker stats --no-stream --format '{{.Name}} {{.MemUsage}}'",
    "docker inspect -f '{{.State.StartedAt}} {{.RestartCount}}' web", "docker inspect web --format '{{json .Config}}'",
    "docker inspect web -f '{{.Config.Image}}'", "docker inspect web --format '{{json .}}'",
    "docker ps -a --filter label=com.docker.compose.service=web --format '{{.Names}}'", "docker ps --format '{{json .}}'",
    "docker --version", "docker top web", "docker port web", "docker-compose -p x ps", "podman ps -a",
    "docker compose ls --format '{{.ConfigFiles}}'", "docker container inspect web", "podman-compose ps",
]
DOCKER_REFUSED = [
    "docker exec web cat /etc/hosts", "docker compose config --format json",
    "docker compose config --services -o out.yml", "docker events", "docker events --since 1h", "docker stats",
    "docker inspect web -f '{{.Config}}'", "docker inspect -f '{{.}}' web", "docker image inspect -f '{{.ContainerConfig}}' x",
    "docker inspect --format '{{printf \"%v\" .Config}}' w", "docker inspect web -f '{{range .Config.Env}}{{.}}{{end}}'",
    "docker -H tcp://1.2.3.4 ps", "docker system prune", "docker rm web", "docker container rm web",
    "docker compose restart", "docker compose -p x down", "docker network create n", "docker compose up -d",
    "docker-compose down", "docker run alpine", "docker cp web:/etc/passwd /tmp/x", "docker compose exec web sh",
    "docker volume rm v", "docker kill web", "docker context use x", "podman exec web sh",
]


@pytest.mark.parametrize("cmd", DOCKER_ALLOWED)
def test_docker_allowed(cmd):
    ok, why = check(cmd)
    assert ok, why


@pytest.mark.parametrize("cmd", DOCKER_REFUSED)
def test_docker_refused(cmd):
    assert not check(cmd)[0], cmd
    assert not check(cmd, allow_logs=True)[0], cmd


@pytest.mark.parametrize("cmd", ["docker logs --timestamps --tail 50 web", "docker compose -p x logs --since 10m web",
                                 "docker container logs --tail 10 web", "docker-compose logs --tail 5",
                                 "sudo -n docker logs --since 2026-11-30T10:00:00Z --until 2026-11-30T11:00:00Z w 2>&1"])
def test_docker_logs_only_for_the_monitoring_agent(cmd):
    assert not check(cmd)[0]
    ok, why = check(cmd, allow_logs=True)
    assert ok, why


@pytest.mark.parametrize("cmd", ["docker logs -f web", "docker logs -tf web", "docker compose logs -f",
                                 "docker compose logs --follow web", "docker container logs -ft web"])
def test_docker_logs_never_follow(cmd):
    assert not check(cmd, allow_logs=True)[0]


def test_docker_words_skip_option_values():
    from vpsmon.readallow import docker_words
    assert docker_words(["compose", "-p", "shop", "logs", "--tail", "50", "web"]) == \
        (["compose", "logs", "web"], [], [("-p", "shop"), ("--tail", "50")])
    assert docker_words(["logs", "-f", "web"])[1] == ["-f"]                      # logs -f: a flag (follow)
    assert docker_words(["inspect", "-f", "{{.Name}}", "web"])[0] == ["inspect", "web"]   # inspect -f: the format
