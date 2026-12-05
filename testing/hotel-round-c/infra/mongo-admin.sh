#!/usr/bin/env bash
# On vps3: run a mongosh expression as admin.  mongo-admin.sh <port> '<js>'
set -euo pipefail
. /tmp/setup/secrets.env
mongosh --quiet --port "$1" -u admin -p "$MONGO_PW_ADMIN" --authenticationDatabase admin --eval "$2"
