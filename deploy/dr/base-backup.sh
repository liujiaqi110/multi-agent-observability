#!/bin/sh
# Base backup (run inside the db container as the postgres user):
#   docker exec -u postgres <db> /usr/local/bin/mao-base-backup
# Writes /archive/base/<UTC timestamp>/ (tar, gzip, WAL needed for consistency included) and prints its path.
set -eu
ts=$(date -u +%Y%m%dT%H%M%SZ)
dir="/archive/base/$ts"
pg_basebackup -U "${POSTGRES_USER:-mao}" -D "$dir" -Ft -z -X stream -c fast --checkpoint=fast -l "mao-$ts" >&2
echo "$dir"
