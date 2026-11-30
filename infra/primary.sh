#!/bin/sh
set -eu
echo "host replication ${POSTGRES_USER:-recruitment} all scram-sha-256" >> "$PGDATA/pg_hba.conf"
