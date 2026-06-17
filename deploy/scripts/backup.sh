#!/usr/bin/env bash
# fx-backup.timer 调用：每日 02:00 UTC 备份 sqlite + integrity_check + 保留 7 天
set -euo pipefail

FX_HOME="${FX_HOME:-/opt/fx}"
DB_PATH="${FX_HOME}/fx.db"
BACKUP_DIR="${FX_HOME}/backups"
RETAIN_DAYS="${FX_BACKUP_RETAIN_DAYS:-7}"

mkdir -p "${BACKUP_DIR}"
ts="$(date -u +%Y%m%d_%H%M%S)"
dst="${BACKUP_DIR}/fx_${ts}.db"

# 用 fx 自带的 backup-db（内部走 sqlite3 connection.backup()，并发安全）
"${FX_HOME}/venv/bin/fx" backup-db
# fx backup-db 默认输出到 BACKUP_DIR；若需指定路径，请扩展 CLI

# 校验最新备份的完整性
latest="$(ls -t "${BACKUP_DIR}"/fx_*.db | head -1)"
if [[ -z "${latest}" ]]; then
    echo "[backup] ERROR: no backup file found after backup-db"
    exit 1
fi
check_result="$(sqlite3 "${latest}" 'PRAGMA integrity_check' 2>&1)"
if [[ "${check_result}" != "ok" ]]; then
    echo "[backup] ERROR: integrity_check failed on ${latest}: ${check_result}"
    rm -f "${latest}"
    exit 2
fi
echo "[backup] ok: ${latest}"

# 保留 N 天，更老的删
find "${BACKUP_DIR}" -name 'fx_*.db' -type f -mtime +"${RETAIN_DAYS}" -delete
echo "[backup] retention swept: kept last ${RETAIN_DAYS} days"
