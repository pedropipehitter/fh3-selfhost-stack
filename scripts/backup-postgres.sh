#!/bin/bash
# Dump every Postgres database in the stack to ./backups, gzipped, timestamped.
# Drop into cron, a launchd plist, or a systemd timer to run nightly.
#
# Usage: ./scripts/backup-postgres.sh [retention_days]
#   retention_days defaults to 14.

set -euo pipefail

RETENTION_DAYS="${1:-14}"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BACKUP_DIR="${REPO_ROOT}/backups"
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"

# Find a running container by its compose project and service name.
find_container() {
  docker ps -q --filter "label=com.docker.compose.project=$1" \
    --filter "label=com.docker.compose.service=$2"
}

# Dump every database in one container. A dump only gets its final name once it
# is complete, so a failed run cannot leave a broken file that looks like a backup.
dump_all() {
  local container="$1" user db out
  user="$(docker exec "$container" printenv POSTGRES_USER)"
  docker exec "$container" psql -U "$user" -At -c \
    "SELECT datname FROM pg_database WHERE datistemplate = false AND datname <> 'postgres';" \
    | while read -r db; do
        out="$BACKUP_DIR/${db}-${TIMESTAMP}.sql.gz"
        echo "dumping $db -> $out"
        docker exec "$container" pg_dump -U "$user" -d "$db" | gzip > "$out.partial"
        mv "$out.partial" "$out"
      done
}

CONTAINER="$(find_container databases postgres)"
if [ -z "$CONTAINER" ]; then
  echo "postgres container is not running" >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"
dump_all "$CONTAINER"

# AFFiNE keeps its own Postgres in the knowledge stack. Skip it if it isn't running.
AFFINE_CONTAINER="$(find_container knowledge affine-db)"
if [ -n "$AFFINE_CONTAINER" ]; then
  dump_all "$AFFINE_CONTAINER"
fi

find "$BACKUP_DIR" -name '*.sql.gz' -mtime "+${RETENTION_DAYS}" -delete
