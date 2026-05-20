#!/bin/bash
# Dump every database in the Postgres container to ./backups, gzipped, timestamped.
# Drop into cron, a launchd plist, or a systemd timer to run nightly.
#
# Usage: ./scripts/backup-postgres.sh [retention_days]
#   retention_days defaults to 14.

set -euo pipefail

RETENTION_DAYS="${1:-14}"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BACKUP_DIR="${REPO_ROOT}/backups"
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"

CONTAINER="$(docker compose -f "${REPO_ROOT}/stacks/databases/docker-compose.yml" ps -q postgres)"
if [ -z "$CONTAINER" ]; then
  echo "postgres container is not running" >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"

PGUSER="$(docker exec "$CONTAINER" printenv POSTGRES_USER)"

docker exec "$CONTAINER" psql -U "$PGUSER" -At -c \
  "SELECT datname FROM pg_database WHERE datistemplate = false AND datname <> 'postgres';" \
  | while read -r db; do
      out="$BACKUP_DIR/${db}-${TIMESTAMP}.sql.gz"
      echo "dumping $db -> $out"
      docker exec "$CONTAINER" pg_dump -U "$PGUSER" -d "$db" | gzip > "$out"
    done

find "$BACKUP_DIR" -name '*.sql.gz' -mtime "+${RETENTION_DAYS}" -delete
