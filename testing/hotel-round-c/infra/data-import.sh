#!/usr/bin/env bash
# On vps3: load booking history and hotel descriptions, then remove the import files.
set -euo pipefail
. /tmp/setup/secrets.env
sed -i 's/\r$//' /tmp/setup/bookings-import.js
for t in reservation:27021 profile:27018; do
  name=${t%%:*}; port=${t##*:}
  { echo "const TARGET = '$name';"; cat /tmp/setup/bookings-import.js; } > /tmp/setup/import-$name.js
  mongosh --quiet --port $port -u admin -p "$MONGO_PW_ADMIN" --authenticationDatabase admin --file /tmp/setup/import-$name.js
done
rm -f /tmp/setup/import-*.js /tmp/setup/bookings-import.js
