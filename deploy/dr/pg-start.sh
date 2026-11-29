#!/bin/sh
# PostgreSQL entrypoint wrapper (production reference profile): prepares the WAL archive directory on the mounted
# archive volume, then starts the official entrypoint with continuous WAL archiving enabled.
#   MAO_PG_ARCHIVE_TIMEOUT  seconds; forces a segment switch at least this often -> bounds the RPO (default 60)
# The archive volume must be copied off-host by the operator (object storage / backup host); a same-host archive does
# not survive the loss of the host.
set -eu
mkdir -p /archive/wal /archive/base
chown -R postgres:postgres /archive
chmod 700 /archive/wal /archive/base
if [ "${MAO_PG_ARCHIVE:-1}" = "0" ]; then   # measurement only: quantify the archiving overhead
  exec docker-entrypoint.sh postgres "$@"
fi
exec docker-entrypoint.sh postgres \
  -c wal_level=replica \
  -c archive_mode=on \
  -c "archive_command=sh /usr/local/bin/mao-archive-wal %p %f" \
  -c "archive_timeout=${MAO_PG_ARCHIVE_TIMEOUT:-60}" \
  -c max_wal_senders=4 \
  "$@"
