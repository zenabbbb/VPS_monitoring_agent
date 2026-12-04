#!/usr/bin/env bash
# On mon: show the playbook list exactly as vpsmon builds it for investigations.
sudo -u vpsmon env VPSMON_ETC=/etc/vpsmon VPSMON_DATA=/var/lib/vpsmon /opt/vpsmon/venv/bin/python -c "
from vpsmon.monitor import playbooks
print(playbooks.index_text())
"
rm -f "$0"
