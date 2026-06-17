#!/usr/bin/env bash
# 一键健康检查：local /readyz + 关键 systemd unit 状态。
# 给运维一眼看是绿是红。也可放进 cron 输出到日志/告警。
set -euo pipefail

EXIT=0

echo "=== systemd units ==="
for unit in fx-schedule fx-serve fx-watch fx-bot; do
    state="$(systemctl is-active "${unit}.service" 2>/dev/null || echo "missing")"
    if [[ "${state}" != "active" ]]; then
        echo "  [FAIL] ${unit}: ${state}"
        EXIT=1
    else
        echo "  [ ok ] ${unit}: ${state}"
    fi
done

echo
echo "=== /readyz ==="
ready="$(curl -fsS http://127.0.0.1:8000/readyz 2>/dev/null || echo '{"ok":false,"checks":{}}')"
ok="$(echo "${ready}" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("ok"))' 2>/dev/null || echo "False")"
if [[ "${ok}" != "True" ]]; then
    echo "  [FAIL] /readyz not ok"
    echo "${ready}" | python3 -m json.tool || echo "${ready}"
    EXIT=1
else
    echo "  [ ok ] /readyz ok"
fi

echo
echo "=== 最近一小时 system_event(level=error) ==="
since_ms=$(( $(date -u +%s) * 1000 - 3600000 ))
sqlite3 /opt/fx/fx.db \
    "SELECT created_at, event_type, message FROM system_event WHERE level='error' AND created_at >= ${since_ms} ORDER BY created_at DESC LIMIT 5" \
    2>/dev/null || echo "  (查不到 /opt/fx/fx.db 或表为空)"

exit "${EXIT}"
