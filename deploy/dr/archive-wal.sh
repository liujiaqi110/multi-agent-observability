#!/bin/sh
# archive_command: copy one WAL segment into the archive, never overwrite, durable before reporting success.
# A non-zero exit makes PostgreSQL keep the segment and retry (no silent gap in the archive).
set -eu
src="$1"; name="$2"; dst="/archive/wal/$name"
if [ -f "$dst" ]; then
  cmp -s "$src" "$dst" && exit 0   # already archived (retry after a crash)
  echo "archive-wal: $name exists with different content" >&2; exit 1
fi
cp "$src" "$dst.tmp"
sync "$dst.tmp" 2>/dev/null || sync
mv "$dst.tmp" "$dst"
