#!/usr/bin/env bash
# Give eth0 a fixed address that all traffic uses: static-ip.sh <ip>
# DHCP stays on (its address is only there so multipass can find the VM); its routes are ignored.
set -e
ip=$1
cat > /etc/netplan/60-static.yaml <<EOF
network:
  version: 2
  ethernets:
    eth0:
      dhcp4: true
      dhcp4-overrides:
        use-routes: false
      addresses: [$ip/24]
      routes:
        - to: default
          via: 10.97.0.1
          from: $ip
        - to: 10.97.0.0/24
          scope: link
          from: $ip
          metric: 10
EOF
chmod 600 /etc/netplan/60-static.yaml
echo 'network: {config: disabled}' > /etc/cloud/cloud.cfg.d/99-disable-network-config.cfg
netplan generate
rm -f "$0"
nohup sh -c 'sleep 2; netplan apply' >/dev/null 2>&1 &
echo "$(hostname) -> $ip"
