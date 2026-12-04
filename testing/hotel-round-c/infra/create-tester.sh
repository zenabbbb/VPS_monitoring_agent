#!/usr/bin/env bash
# On mon: create the dashboard user "tester" with the password in /tmp/tp, then delete the file.
set -e
chown vpsmon /tmp/tp; chmod 600 /tmp/tp
sudo -u vpsmon env VPSMON_ETC=/etc/vpsmon VPSMON_DATA=/var/lib/vpsmon /opt/vpsmon/venv/bin/python -c "
from vpsmon import auth
pw = open('/tmp/tp').read().strip()
try:
    auth.create_user('tester', pw); print('created')
except ValueError as e:
    print('not created:', e)
"
rm -f /tmp/tp
