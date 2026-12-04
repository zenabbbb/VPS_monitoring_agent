#!/usr/bin/env bash
# On vps3, as root: create the maint database user (index upkeep on reservation-db) and its env file.
set -euo pipefail
. /dev/shm/secrets.env
mongosh --quiet --port 27021 -u admin -p "$MONGO_PW_ADMIN" --authenticationDatabase admin --eval "
  const a = db.getSiblingDB('admin');
  const roles = [{role: 'dbAdmin', db: 'reservation-db'}];
  if (a.getUser('maint')) { a.updateUser('maint', {pwd: '$MONGO_PW_MAINT', roles: roles}); } else { a.createUser({user: 'maint', pwd: '$MONGO_PW_MAINT', roles: roles}); }
" >/dev/null
install -d -m 0755 /etc/hotel-infra
( umask 077; printf 'MAINT_URI=mongodb://maint:%s@localhost:27021/reservation-db?authSource=admin\n' "$MONGO_PW_MAINT" > /etc/hotel-infra/maint.env )
rm -f /dev/shm/secrets.env "$0"
echo "maint user ready"
