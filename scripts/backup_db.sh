#!/usr/bin/env bash
set -euo pipefail

# Automated compressed PostgreSQL backup (custom format) with 14-day local retention
# and optional off-server sync via rclone.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
ENV_FILE="${ENV_FILE:-${REPO_ROOT}/.env}"

if [[ -f "${ENV_FILE}" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
  set +a
fi

COMPOSE_FILE="${COMPOSE_FILE:-${REPO_ROOT}/infra/prod/docker-compose.prod.yml}"
DB_SERVICE="${DB_SERVICE:-db}"
POSTGRES_USER="${POSTGRES_USER:-tanker_app}"
POSTGRES_DB="${POSTGRES_DB:-water_tanker_tracker}"
BACKUP_DIR="${BACKUP_DIR:-/opt/wtt-backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
RCLONE_REMOTE="${RCLONE_REMOTE:-}"

mkdir -p "${BACKUP_DIR}"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP_FILE="${BACKUP_DIR}/${POSTGRES_DB}_${TIMESTAMP}.dump"

echo "[$(date -Iseconds)] Starting pg_dump -Fc for ${POSTGRES_DB}..."
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" exec -T "${DB_SERVICE}" \
  pg_dump -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -Fc --no-owner --no-acl > "${BACKUP_FILE}"

if [[ ! -s "${BACKUP_FILE}" ]]; then
  echo "ERROR: Backup file is empty: ${BACKUP_FILE}" >&2
  rm -f "${BACKUP_FILE}"
  exit 1
fi

echo "[$(date -Iseconds)] Backup saved: ${BACKUP_FILE} ($(du -h "${BACKUP_FILE}" | cut -f1))"

# Enforce 14-day local retention
find "${BACKUP_DIR}" -maxdepth 1 -name "${POSTGRES_DB}_*.dump" -type f -mtime +"${RETENTION_DAYS}" -delete

# Off-server sync template (set RCLONE_REMOTE, e.g. s3_backups:wtt-db-backups)
if [[ -n "${RCLONE_REMOTE}" ]]; then
  echo "[$(date -Iseconds)] Syncing backup to ${RCLONE_REMOTE} via rclone..."
  rclone copy "${BACKUP_FILE}" "${RCLONE_REMOTE}"
  rclone delete --min-age "${RETENTION_DAYS}d" "${RCLONE_REMOTE}" || true
else
  echo "[$(date -Iseconds)] RCLONE_REMOTE not set; skipping off-server sync."
fi

echo "[$(date -Iseconds)] Backup job complete."
