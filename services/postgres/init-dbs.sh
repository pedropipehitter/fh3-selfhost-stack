#!/bin/bash
set -e

# Create databases other services in the stack expect on first boot.
# Add or remove names here to match the services you actually run.
# The default database matching POSTGRES_USER is created automatically.

for db in n8n temporal affine paperless umami shlink; do
    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" <<-EOSQL
        SELECT 'CREATE DATABASE $db'
        WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = '$db')\gexec
EOSQL
done
