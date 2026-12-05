#!/usr/bin/env bash
# Install /tmp/setup/hotel-bin.tgz as the current release and restart the given units one by one.
set -euo pipefail
sed -i 's/\r$//' /tmp/setup/hotel-common.sh /tmp/setup/secrets.env
. /tmp/setup/secrets.env
. /tmp/setup/hotel-common.sh
hotel_install_release
for s in "$@"; do
  systemctl restart hotel@$s
  sleep 2
  systemctl is-active --quiet hotel@$s || { echo "hotel@$s failed"; exit 1; }
done
# Keep the current release and the two before it (for rollback); remove older ones.
cur=$(readlink -f /opt/hotel/current)
ls -1dt /opt/hotel/*/ | sed 's#/$##' | grep -v -x -e "$cur" -e /opt/hotel/current | tail -n +3 | xargs -r rm -rf
rm -rf /tmp/setup
echo "$(hostname) now runs $(cat /opt/hotel/current/COMMIT)"
