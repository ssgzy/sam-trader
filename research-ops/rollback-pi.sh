#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
unset PYTHONOPTIMIZE PYTHONPATH PYTHONHOME
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

TARGET_ROOT="/srv/sam-trader"
DATA_ROOT="/srv/sam-trader-data"
DASHBOARD_DIR="${TARGET_ROOT}/dashboard"
USER_UNIT_DIR="${HOME}/.config/systemd/user"
BACKUP_DIR=""

if [[ "${1:-}" == "--backup" && -n "${2:-}" && -z "${3:-}" ]]; then
  BACKUP_DIR="$2"
else
  echo "Usage: $0 --backup /srv/sam-trader/backups/research-phase4-YYYYmmddTHHMMSSZ" >&2
  exit 2
fi

[[ "$(id -u)" -ne 0 ]] || { echo "STOP: run rollback as the normal owner" >&2; exit 1; }
[[ -S /var/run/docker.sock ]] || { echo "STOP: local Docker socket unavailable" >&2; exit 1; }
[[ -z "${DOCKER_HOST:-}" && -z "${DOCKER_CONTEXT:-}" ]] || { echo "STOP: inherited Docker target is not allowed" >&2; exit 1; }
export DOCKER_HOST="unix:///var/run/docker.sock"
unset DOCKER_CONTEXT

resolved_backup="$(realpath -- "${BACKUP_DIR}")"
[[ "${resolved_backup}" == "${TARGET_ROOT}/backups/research-phase4-"* ]] || { echo "STOP: backup is outside the exact managed prefix" >&2; exit 1; }
[[ -d "${resolved_backup}" && ! -L "${BACKUP_DIR}" ]] || { echo "STOP: backup is missing or is a symlink" >&2; exit 1; }
BACKUP_DIR="${resolved_backup}"
for required in nginx.conf state.json; do
  [[ -f "${BACKUP_DIR}/${required}" && ! -L "${BACKUP_DIR}/${required}" ]] || { echo "STOP: invalid backup: ${required} missing" >&2; exit 1; }
done

systemctl --user disable --now sam-research-refresh.timer 2>/dev/null || true
if [[ -f "${TARGET_ROOT}/research-ops/compose.phase4.yaml" && -f "${TARGET_ROOT}/research-ops/research.env" ]]; then
  docker compose --env-file "${TARGET_ROOT}/research-ops/research.env" \
    -f "${TARGET_ROOT}/research-ops/compose.phase4.yaml" down --timeout 20 || true
fi

/usr/bin/python3 -I - "${BACKUP_DIR}" "${TARGET_ROOT}" "${DATA_ROOT}" <<'PY'
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

backup, target_root, data_root = map(Path, sys.argv[1:])
state = json.loads((backup / "state.json").read_text(encoding="utf-8"))
for name in ("research-api", "research-core", "research-worker", "research-ops"):
    target = target_root / name
    saved = backup / name
    quarantine = backup / f"rolled-back-new-{name}"
    if quarantine.exists():
        raise SystemExit(f"STOP: rollback quarantine already exists: {quarantine}")
    if target.exists():
        os.replace(target, quarantine)
    if state.get(f"had_{name}"):
        if not saved.is_dir() or saved.is_symlink():
            raise SystemExit(f"STOP: previous {name} tree is missing from backup")
        shutil.copytree(saved, target, symlinks=False)

pointer = data_root / "CURRENT.json"
saved_pointer = backup / "CURRENT.json"
if state.get("had_current"):
    if not saved_pointer.is_file() or saved_pointer.is_symlink():
        raise SystemExit("STOP: previous CURRENT.json is missing from backup")
    descriptor, temporary = tempfile.mkstemp(prefix=".CURRENT.rollback.", dir=data_root)
    try:
        with os.fdopen(descriptor, "wb") as output, saved_pointer.open("rb") as source:
            shutil.copyfileobj(source, output)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, 0o640)
        os.replace(temporary, pointer)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
elif pointer.exists():
    os.replace(pointer, backup / "rolled-back-new-CURRENT.json")
PY

PREVIOUS_RESEARCH=0
if [[ -f "${TARGET_ROOT}/research-ops/compose.phase4.yaml" && -f "${TARGET_ROOT}/research-ops/research.env" ]]; then
  previous=(docker compose --env-file "${TARGET_ROOT}/research-ops/research.env" -f "${TARGET_ROOT}/research-ops/compose.phase4.yaml")
  previous_services="$("${previous[@]}" --profile '*' config --services)"
  rebuild=()
  for candidate in sam-research-api sam-research-worker sam-research-ingest \
    sam-research-materializer sam-research-compactor sam-research-bootstrap; do
    if grep -qx "${candidate}" <<<"${previous_services}"; then
      rebuild+=("${candidate}")
    fi
  done
  [[ "${#rebuild[@]}" -gt 0 ]] || { echo "STOP: previous research backup contains no buildable services" >&2; exit 1; }
  "${previous[@]}" --profile '*' build "${rebuild[@]}"
  "${previous[@]}" up -d --no-deps sam-research-api
  for _ in $(seq 1 45); do
    [[ "$(docker inspect --format '{{.State.Health.Status}}' sam-research-api 2>/dev/null || true)" == "healthy" ]] && break
    sleep 2
  done
  [[ "$(docker inspect --format '{{.State.Health.Status}}' sam-research-api 2>/dev/null || true)" == "healthy" ]] || { echo "STOP: previous Research API did not recover" >&2; exit 1; }
  PREVIOUS_RESEARCH=1
fi

install -m 0644 "${BACKUP_DIR}/nginx.conf" "${DASHBOARD_DIR}/nginx.conf"
docker compose -f "${DASHBOARD_DIR}/compose.yaml" build dashboard
docker compose -f "${DASHBOARD_DIR}/compose.yaml" up -d --no-deps --force-recreate dashboard

for unit in sam-research-refresh.service sam-research-refresh.timer; do
  if [[ -f "${TARGET_ROOT}/research-ops/systemd/${unit}" ]]; then
    install -m 0644 "${TARGET_ROOT}/research-ops/systemd/${unit}" "${USER_UNIT_DIR}/${unit}"
  elif [[ -f "${USER_UNIT_DIR}/${unit}" ]]; then
    mv -- "${USER_UNIT_DIR}/${unit}" "${BACKUP_DIR}/rolled-back-new-${unit}"
  fi
done
systemctl --user daemon-reload

if [[ "${PREVIOUS_RESEARCH}" == "1" ]]; then
  systemctl --user enable --now sam-research-refresh.timer
fi

for _ in $(seq 1 30); do
  curl -fsS --max-time 2 -H 'Host: localhost' http://127.0.0.1:8088/healthz >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS --max-time 5 -H 'Host: localhost' http://127.0.0.1:8088/healthz >/dev/null
[[ "$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' -H 'Host: dashboard.sammier.com' http://127.0.0.1:8088/)" == "403" ]] || { echo "STOP: origin hostname guard did not survive rollback" >&2; exit 1; }
[[ "$(docker port sam-freqtrade 8080/tcp)" == "127.0.0.1:8080" ]] || { echo "STOP: Freqtrade binding changed during rollback" >&2; exit 1; }

echo "SUCCESS: Phase 4 rollback restored ${BACKUP_DIR}; new artifacts remain quarantined there"
