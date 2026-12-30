#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
backup_dir="$project_dir/backups"
timestamp="$(date -u +'%Y%m%dT%H%M%SZ')"
backup_file="$backup_dir/booking-$timestamp.dump"
partial_file="$backup_file.partial"

mkdir -p -- "$backup_dir"
chmod 700 "$backup_dir"
cleanup() {
  if [[ -e "$partial_file" ]]; then
    rm -f -- "$partial_file"
  fi
}
trap cleanup EXIT

if [[ -e "$backup_file" ]]; then
  echo "Backup already exists: $backup_file" >&2
  exit 1
fi

docker compose -f "$project_dir/compose.yaml" exec -T db \
  pg_dump --format=custom --no-owner --no-acl -U booking -d booking > "$partial_file"
test -s "$partial_file"
mv -- "$partial_file" "$backup_file"
trap - EXIT

# Prune only completed backups created by this script and older than seven days.
find "$backup_dir" -maxdepth 1 -type f -name 'booking-????????T??????Z.dump' \
  -mmin +10080 -delete

echo "Backup created: $backup_file"
