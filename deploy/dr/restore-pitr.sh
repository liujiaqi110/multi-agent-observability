#!/bin/sh
# Point-in-time restore into an EMPTY data directory of a NEW PostgreSQL container (never over the running one).
#   restore-pitr.sh <base backup dir> [<recovery_target_time ISO-8601 with zone> | latest]
# Expects the archive volume mounted at /archive and PGDATA empty. After it returns, start PostgreSQL normally;
# it replays archived WAL up to the target and promotes (recovery_target_action=promote).
set -eu
base="$1"; target="${2:-latest}"
: "${PGDATA:?PGDATA not set}"
[ -z "$(ls -A "$PGDATA" 2>/dev/null)" ] || { echo "PGDATA $PGDATA is not empty" >&2; exit 1; }
tar -xzf "$base/base.tar.gz" -C "$PGDATA"
[ -f "$base/pg_wal.tar.gz" ] && tar -xzf "$base/pg_wal.tar.gz" -C "$PGDATA/pg_wal"
{
  echo "restore_command = 'cp /archive/wal/%f %p'"
  echo "recovery_target_action = 'promote'"
  if [ "$target" != "latest" ]; then
    echo "recovery_target_time = '$target'"
    echo "recovery_target_inclusive = false"
  fi
} >> "$PGDATA/postgresql.auto.conf"
touch "$PGDATA/recovery.signal"
chown -R postgres:postgres "$PGDATA"
chmod 700 "$PGDATA"
echo "restore prepared: base=$base target=$target"
