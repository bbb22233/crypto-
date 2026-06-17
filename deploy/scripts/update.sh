#!/usr/bin/env bash
# 升级：git pull + 安装新依赖 + 重启所有 service
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
    echo "需要 root（sudo）"
    exit 1
fi

FX_HOME="/opt/fx"
FX_USER="fx"

cd "${FX_HOME}"

echo "==> git pull"
sudo -u "${FX_USER}" git fetch --all
sudo -u "${FX_USER}" git pull --ff-only

echo "==> pip install -e .[live]"
sudo -u "${FX_USER}" "${FX_HOME}/venv/bin/pip" install -e "${FX_HOME}[live]"

echo "==> systemctl daemon-reload + restart"
# 若 systemd unit 本身也变了
cp "${FX_HOME}"/deploy/systemd/fx-*.service /etc/systemd/system/ 2>/dev/null || true
cp "${FX_HOME}"/deploy/systemd/fx-*.timer /etc/systemd/system/ 2>/dev/null || true
systemctl daemon-reload

systemctl restart fx-schedule fx-serve fx-watch fx-bot
echo "==> 升级完成"
systemctl status fx-schedule fx-serve fx-watch fx-bot --no-pager
