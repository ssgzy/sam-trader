#!/usr/bin/env bash
set -Eeuo pipefail
umask 027
unset PYTHONOPTIMIZE PYTHONPATH PYTHONHOME
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

SOURCE_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "${SOURCE_ROOT}/../.." && pwd)"
API_SOURCE="${SAM_RESEARCH_API_SOURCE:-${PROJECT_ROOT}/research-api}"
CORE_SOURCE="${SAM_RESEARCH_CORE_SOURCE:-${PROJECT_ROOT}/research-core}"
WORKER_SOURCE="${SAM_RESEARCH_WORKER_SOURCE:-${PROJECT_ROOT}/research-worker}"
TARGET_ROOT="/srv/sam-trader"
DATA_ROOT="/srv/sam-trader-data"
OPS_TARGET="${TARGET_ROOT}/research-ops"
API_TARGET="${TARGET_ROOT}/research-api"
CORE_TARGET="${TARGET_ROOT}/research-core"
WORKER_TARGET="${TARGET_ROOT}/research-worker"
DASHBOARD_DIR="${TARGET_ROOT}/dashboard"
DASHBOARD_COMPOSE="${DASHBOARD_DIR}/compose.yaml"
NGINX_CONF="${DASHBOARD_DIR}/nginx.conf"
USER_UNIT_DIR="${HOME}/.config/systemd/user"
RUN_USER="$(id -un)"
RUN_GROUP="$(id -gn)"
RUN_UID="$(id -u)"
RUN_GID="$(id -g)"
BACKUP_DIR=""
ROLLBACK_ARMED=0

on_error() {
  status=$?
  line="${BASH_LINENO[0]:-unknown}"
  trap - ERR
  if [[ "${ROLLBACK_ARMED}" == "1" && -n "${BACKUP_DIR}" ]]; then
    echo "ERROR: deploy failed at line ${line}; starting automatic rollback from ${BACKUP_DIR}" >&2
    if env -u DOCKER_HOST -u DOCKER_CONTEXT \
      "${SOURCE_ROOT}/rollback-pi.sh" --backup "${BACKUP_DIR}"; then
      echo "INFO: automatic rollback completed" >&2
    else
      echo "CRITICAL: automatic rollback also failed; preserve ${BACKUP_DIR} and recover manually" >&2
    fi
  fi
  exit "${status}"
}
trap on_error ERR

stop() {
  echo "STOP: $*" >&2
  if [[ "${ROLLBACK_ARMED}" == "1" && -n "${BACKUP_DIR}" ]]; then
    ROLLBACK_ARMED=0
    trap - ERR
    echo "INFO: starting automatic rollback from ${BACKUP_DIR}" >&2
    if ! env -u DOCKER_HOST -u DOCKER_CONTEXT \
      "${SOURCE_ROOT}/rollback-pi.sh" --backup "${BACKUP_DIR}"; then
      echo "CRITICAL: automatic rollback failed; preserve ${BACKUP_DIR} and recover manually" >&2
    fi
  fi
  exit 1
}

[[ "$(uname -m)" == "aarch64" ]] || stop "Phase 4 production deploy must run on the Raspberry Pi aarch64 host"
[[ "${RUN_UID}" -ne 0 ]] || stop "run as the normal Sam Trader owner, not root"
[[ -z "${DOCKER_HOST:-}" && -z "${DOCKER_CONTEXT:-}" ]] || stop "inherited Docker host/context is not allowed"
[[ -S /var/run/docker.sock ]] || stop "the Pi-local Docker socket is unavailable"
export DOCKER_HOST="unix:///var/run/docker.sock"
unset DOCKER_CONTEXT

for required in \
  "${TARGET_ROOT}/.sam-trader-managed" \
  "${DASHBOARD_COMPOSE}" \
  "${NGINX_CONF}" \
  "${API_SOURCE}/Dockerfile" \
  "${CORE_SOURCE}/Dockerfile" \
  "${WORKER_SOURCE}/Dockerfile" \
  "${SOURCE_ROOT}/compose.phase4.yaml" \
  "${SOURCE_ROOT}/bin/render-nginx.py" \
  "${SOURCE_ROOT}/bin/storage-guard.py" \
  "${SOURCE_ROOT}/bin/verify-current.py" \
  "${SOURCE_ROOT}/verify-pi.sh" \
  "${SOURCE_ROOT}/rollback-pi.sh"; do
  [[ -f "${required}" && ! -L "${required}" ]] || stop "required regular file missing: ${required}"
done
[[ ! -e "${SOURCE_ROOT}/ENABLE_NETWORK_WORKER" ]] || stop "release bundles must never carry a worker ACK"

docker info >/dev/null
engine_version="$(docker version --format '{{.Server.Version}}')"
engine_major="${engine_version%%.*}"
[[ "${engine_major}" =~ ^[0-9]+$ && "${engine_major}" -ge 28 ]] || \
  stop "Docker Engine 28+ is required to preserve reliable loopback-only publishing"
docker network inspect sam-dashboard_dashboard_internal >/dev/null
[[ "$(docker inspect --format '{{.State.Health.Status}}' sam-dashboard 2>/dev/null)" == "healthy" ]] || stop "existing Dashboard is not healthy"
[[ "$(docker port sam-dashboard 8088/tcp)" == "127.0.0.1:8088" ]] || stop "Dashboard is not loopback-only"
[[ "$(docker port sam-freqtrade 8080/tcp)" == "127.0.0.1:8080" ]] || stop "Freqtrade is not loopback-only"
exec 8>"${TARGET_ROOT}/.research-phase4-deploy.lock"
flock -n 8 || stop "another Phase 4 deployment is active"

if [[ ! -d "${DATA_ROOT}" ]]; then
  sudo -n install -d -o "${RUN_USER}" -g "${RUN_GROUP}" -m 0750 "${DATA_ROOT}" || \
    stop "create ${DATA_ROOT} as ${RUN_USER}:${RUN_GROUP} before retrying"
fi
[[ ! -L "${DATA_ROOT}" && "$(realpath -- "${DATA_ROOT}")" == "${DATA_ROOT}" ]] || stop "data root must not be a symlink"
[[ "$(stat -c '%u:%g' "${DATA_ROOT}")" == "${RUN_UID}:${RUN_GID}" ]] || stop "data root must be owned by the deploy user"
chmod 0750 "${DATA_ROOT}"
install -d -m 0750 "${DATA_ROOT}/facts" "${DATA_ROOT}/snapshots" \
  "${DATA_ROOT}/staging" "${DATA_ROOT}/staging/incoming" \
  "${DATA_ROOT}/receipts" "${DATA_ROOT}/receipts/incoming" \
  "${DATA_ROOT}/receipts/processed"
install -d -m 0700 "${TARGET_ROOT}/backups"
install -d -m 0755 "${USER_UNIT_DIR}"
exec 7>"${DATA_ROOT}/.refresh.lock"
flock -n 7 || stop "a research refresh is active; wait for it to finish before deploying"

export SAM_RESEARCH_MIN_FREE_BYTES=8589934592
export SAM_RESEARCH_MAX_DATA_BYTES=2147483648
export SAM_RESEARCH_MAX_FACT_BYTES=1073741824
export SAM_RESEARCH_MAX_FACT_FILES=5000
export SAM_RESEARCH_COMPACT_MIN_FACT_FILES=1200
export SAM_RESEARCH_COMPACT_MIN_PARTITION_FILES=2
export SAM_RESEARCH_MAX_SNAPSHOT_BYTES=805306368
export SAM_RESEARCH_MAX_STAGING_BYTES=268435456
export SAM_RESEARCH_MAX_RECEIPT_BYTES=33554432
export SAM_RESEARCH_KEEP_SNAPSHOTS=2
export SAM_RESEARCH_MAX_LOOKBACK_DAYS=7
"${SOURCE_ROOT}/bin/storage-guard.py" --data-root "${DATA_ROOT}" --prune

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="${TARGET_ROOT}/backups/research-phase4-${timestamp}"
install -d -m 0700 "${BACKUP_DIR}"
install -m 0600 "${NGINX_CONF}" "${BACKUP_DIR}/nginx.conf"

/usr/bin/python3 -I - "${BACKUP_DIR}" "${API_TARGET}" "${CORE_TARGET}" "${WORKER_TARGET}" "${OPS_TARGET}" "${DATA_ROOT}" <<'PY'
import json
import os
import shutil
import sys
from pathlib import Path

backup = Path(sys.argv[1])
targets = [Path(value) for value in sys.argv[2:-1]]
data = Path(sys.argv[-1])
state = {}
for target in targets:
    key = target.name
    state[f"had_{key}"] = target.is_dir() and not target.is_symlink()
    if state[f"had_{key}"]:
        shutil.copytree(
            target,
            backup / key,
            symlinks=False,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"),
        )
pointer = data / "CURRENT.json"
state["had_current"] = pointer.is_file() and not pointer.is_symlink()
if state["had_current"]:
    shutil.copy2(pointer, backup / "CURRENT.json")
(backup / "state.json").write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
os.chmod(backup / "state.json", 0o600)
PY
ROLLBACK_ARMED=1
if systemctl --user is-active --quiet sam-research-refresh.service 2>/dev/null; then
  stop "an existing research refresh is active; wait for it to finish before deploying"
fi
systemctl --user disable --now sam-research-refresh.timer 2>/dev/null || true

install_tree() {
  /usr/bin/python3 -I - "$1" "$2" <<'PY'
import os
import shutil
import sys
import tempfile
from pathlib import Path

source = Path(sys.argv[1]).resolve(strict=True)
target = Path(sys.argv[2])
for root, directories, files in os.walk(source, followlinks=False):
    for name in [*directories, *files]:
        if (Path(root) / name).is_symlink():
            raise SystemExit(f"STOP: release source contains a symlink: {Path(root) / name}")
stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
try:
    shutil.copytree(
        source,
        stage,
        dirs_exist_ok=True,
        symlinks=False,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", ".DS_Store"),
    )
    old = target.parent / f".{target.name}.replaced"
    if old.exists():
        raise SystemExit(f"STOP: stale replacement path exists: {old}")
    if target.exists():
        os.replace(target, old)
    os.replace(stage, target)
    if old.exists():
        shutil.rmtree(old)
finally:
    if stage.exists():
        shutil.rmtree(stage)
PY
}

install_tree "${API_SOURCE}" "${API_TARGET}"
install_tree "${CORE_SOURCE}" "${CORE_TARGET}"
install_tree "${WORKER_SOURCE}" "${WORKER_TARGET}"
install_tree "${SOURCE_ROOT}" "${OPS_TARGET}"
[[ ! -e "${OPS_TARGET}/ENABLE_NETWORK_WORKER" ]] || stop "deploy must leave the network worker unacknowledged"

ENV_FILE="${OPS_TARGET}/research.env"
{
  echo "SAM_RESEARCH_UID=${RUN_UID}"
  echo "SAM_RESEARCH_GID=${RUN_GID}"
  echo "SAM_RESEARCH_API_CONTEXT=${API_TARGET}"
  echo "SAM_RESEARCH_CORE_CONTEXT=${CORE_TARGET}"
  echo "SAM_RESEARCH_WORKER_CONTEXT=${WORKER_TARGET}"
  echo "SAM_RESEARCH_DATA_ROOT=${DATA_ROOT}"
  echo "SAM_RESEARCH_MIN_FREE_BYTES=${SAM_RESEARCH_MIN_FREE_BYTES}"
  echo "SAM_RESEARCH_MAX_DATA_BYTES=${SAM_RESEARCH_MAX_DATA_BYTES}"
  echo "SAM_RESEARCH_MAX_FACT_BYTES=${SAM_RESEARCH_MAX_FACT_BYTES}"
  echo "SAM_RESEARCH_MAX_FACT_FILES=${SAM_RESEARCH_MAX_FACT_FILES}"
  echo "SAM_RESEARCH_COMPACT_MIN_FACT_FILES=${SAM_RESEARCH_COMPACT_MIN_FACT_FILES}"
  echo "SAM_RESEARCH_COMPACT_MIN_PARTITION_FILES=${SAM_RESEARCH_COMPACT_MIN_PARTITION_FILES}"
  echo "SAM_RESEARCH_MAX_SNAPSHOT_BYTES=${SAM_RESEARCH_MAX_SNAPSHOT_BYTES}"
  echo "SAM_RESEARCH_MAX_STAGING_BYTES=${SAM_RESEARCH_MAX_STAGING_BYTES}"
  echo "SAM_RESEARCH_MAX_RECEIPT_BYTES=${SAM_RESEARCH_MAX_RECEIPT_BYTES}"
  echo "SAM_RESEARCH_KEEP_SNAPSHOTS=${SAM_RESEARCH_KEEP_SNAPSHOTS}"
  echo "SAM_RESEARCH_MAX_LOOKBACK_DAYS=${SAM_RESEARCH_MAX_LOOKBACK_DAYS}"
  echo "SAM_RESEARCH_HTTP_TIMEOUT_SECONDS=5"
  echo "SAM_RESEARCH_MAX_RESPONSE_BYTES=262144"
  echo "SAM_RESEARCH_MAX_BATCH_BYTES=67108864"
  echo "SAM_RESEARCH_MAX_SINGLE_RECEIPT_BYTES=65536"
  echo "SAM_RESEARCH_MAX_RECORDS_PER_BATCH=100000"
  echo "SAM_RESEARCH_MAX_LINE_BYTES=1048576"
  echo "SAM_RESEARCH_MAX_PENDING_RECEIPTS=1000"
  echo "SAM_RESEARCH_MAX_FUTURE_SECONDS=300"
} >"${ENV_FILE}"
chmod 0600 "${ENV_FILE}"

compose=(docker compose --env-file "${ENV_FILE}" -f "${OPS_TARGET}/compose.phase4.yaml")
"${compose[@]}" config >/dev/null
"${compose[@]}" build sam-research-api sam-research-worker \
  sam-research-ingest sam-research-materializer sam-research-compactor sam-research-bootstrap

if [[ ! -f "${DATA_ROOT}/CURRENT.json" ]]; then
  "${compose[@]}" --profile research-bootstrap run --rm --no-deps sam-research-bootstrap
fi
"${OPS_TARGET}/bin/verify-current.py" --data-root "${DATA_ROOT}"
"${OPS_TARGET}/bin/storage-guard.py" --data-root "${DATA_ROOT}" --prune
"${compose[@]}" up -d --no-deps --force-recreate sam-research-api

for _ in $(seq 1 45); do
  [[ "$(docker inspect --format '{{.State.Health.Status}}' sam-research-api 2>/dev/null || true)" == "healthy" ]] && break
  sleep 2
done
[[ "$(docker inspect --format '{{.State.Health.Status}}' sam-research-api 2>/dev/null || true)" == "healthy" ]] || stop "Research API did not become healthy"

candidate="${OPS_TARGET}/nginx/nginx.phase4.candidate.conf"
"${OPS_TARGET}/bin/render-nginx.py" \
  --input "${NGINX_CONF}" \
  --output "${candidate}" \
  --upstream "${OPS_TARGET}/nginx/research-upstream.conf.inc" \
  --location "${OPS_TARGET}/nginx/research-location.conf.inc"
# The production Dashboard image runs as the unprivileged nginx user.  The
# candidate contains no secrets and must have the same readable mode as the
# installed Nginx source for an identity-faithful syntax test.
chmod 0644 "${candidate}"
docker run --rm --network sam-dashboard_dashboard_internal --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m \
  --mount "type=bind,src=${candidate},dst=/etc/nginx/conf.d/default.conf,readonly" \
  --entrypoint nginx sam-dashboard-web:1.0.0 -t
install -m 0644 "${candidate}" "${NGINX_CONF}"
docker compose -f "${DASHBOARD_COMPOSE}" build dashboard
docker compose -f "${DASHBOARD_COMPOSE}" up -d --no-deps --force-recreate dashboard

for unit in sam-research-refresh.service sam-research-refresh.timer; do
  install -m 0644 "${OPS_TARGET}/systemd/${unit}" "${USER_UNIT_DIR}/${unit}"
done
systemctl --user daemon-reload
flock -u 7
exec 7>&-
systemctl --user enable --now sam-research-refresh.timer

env -u DOCKER_HOST -u DOCKER_CONTEXT "${OPS_TARGET}/verify-pi.sh"
echo "${BACKUP_DIR}" >"${OPS_TARGET}/LAST_BACKUP"
chmod 0600 "${OPS_TARGET}/LAST_BACKUP"
ROLLBACK_ARMED=0
echo "SUCCESS: Phase 4 research layer deployed; rollback backup: ${BACKUP_DIR}"
