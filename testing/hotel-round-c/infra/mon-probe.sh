#!/usr/bin/env bash
f=/etc/prometheus/file_sd/probes.yml
grep -q partner-availability $f || cat >> $f <<'EOF'
- targets: ['http://vps1/partner/availability']
  labels: {module: http_2xx, probe: partner-availability, host: vps1, role: edge}
EOF
