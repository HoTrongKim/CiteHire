#!/bin/sh
set -eu
chown postgres:postgres "$PGDATA"
chmod 700 "$PGDATA"
if [ ! -f "$PGDATA/PG_VERSION" ]; then
  gosu postgres pg_basebackup -h db -U "${POSTGRES_USER:-recruitment}" -D "$PGDATA/staging" -R -X stream
  mv "$PGDATA"/staging/* "$PGDATA/"
  rmdir "$PGDATA/staging"
fi
exec docker-entrypoint.sh postgres
