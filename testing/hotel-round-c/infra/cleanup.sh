#!/usr/bin/env bash
# Remove setup leftovers and start logs fresh. Run as root on each VM, then delete this file.
rm -rf /tmp/setup /tmp/*.log /tmp/*.sh /tmp/*.tgz /tmp/*.json /tmp/*.go /tmp/*.yml /tmp/tp \
       /tmp/mongodb_exporter-* /tmp/memcached_exporter-* /tmp/jaeger-* /tmp/nginx-prometheus-exporter 2>/dev/null
for f in /var/log/mongodb/*.log /var/log/nginx/*.log; do [ -f "$f" ] && : > "$f"; done
rm -f /var/log/mongodb/*.gz /var/log/nginx/*.gz /var/log/nginx/*.1 2>/dev/null
journalctl --rotate >/dev/null 2>&1
journalctl --vacuum-time=1s >/dev/null 2>&1
: > /root/.bash_history 2>/dev/null; : > /home/ubuntu/.bash_history 2>/dev/null
rm -f "$0"
echo "$(hostname) clean"
