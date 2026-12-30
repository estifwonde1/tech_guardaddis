#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ $# -lt 1 || $# -gt 2 ]]; then
  echo "Usage: $0 backups/booking-TIMESTAMP.dump [booking_restore_NAME]" >&2
  exit 2
fi
backup_file="$1"
if [[ "$backup_file" != /* ]]; then
  backup_file="$project_dir/$backup_file"
fi
if [[ ! -f "$backup_file" || ! -r "$backup_file" ]]; then
  echo "Backup file is missing or unreadable: $backup_file" >&2
  exit 1
fi

if [[ $# -eq 2 ]]; then
  target_db="$2"
else
  target_db="booking_restore_$(date -u +'%Y%m%dT%H%M%SZ')"
fi
if [[ ! "$target_db" =~ ^booking_restore_[a-zA-Z0-9_]+$ ]]; then
  echo "Refusing unsafe restore database name: $target_db" >&2
  echo "The target must start with booking_restore_." >&2
  exit 1
fi

if docker compose -f "$project_dir/compose.yaml" exec -T db \
  psql -U booking -d postgres -Atqc "SELECT 1 FROM pg_database WHERE datname = '$target_db'" | grep -q 1; then
  echo "Restore database already exists: $target_db" >&2
  exit 1
fi

docker compose -f "$project_dir/compose.yaml" exec -T db createdb -U booking "$target_db"
cleanup_on_error() {
  docker compose -f "$project_dir/compose.yaml" exec -T db dropdb -U booking --if-exists "$target_db" >/dev/null 2>&1 || true
}
trap cleanup_on_error ERR
cat -- "$backup_file" | docker compose -f "$project_dir/compose.yaml" exec -T db \
  pg_restore --no-owner --no-acl -U booking -d "$target_db"
trap - ERR

echo "Restored into temporary database: $target_db"
echo "The live booking database was not modified. Remove the temporary database with:"
echo "docker compose exec db dropdb -U booking $target_db"
