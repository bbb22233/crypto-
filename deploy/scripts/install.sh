#!/usr/bin/env bash
# 一键安装：Ubuntu 24.04 上首次部署。
# 假设你已经 git clone 到 /opt/fx 并 cd 到 repo 根。
# 用法：sudo deploy/scripts/install.sh

set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
    echo "需要 root（sudo）"
    exit 1
fi

FX_HOME="/opt/fx"
FX_USER="fx"
FX_GROUP="fx"

echo "==> 1/8 安装系统依赖"
apt-get update
apt-get install -y python3 python3-venv python3-pip sqlite3 curl ca-certificates

echo "==> 2/8 创建 fx 用户（系统用户，无 shell）"
if ! id -u "${FX_USER}" >/dev/null 2>&1; then
    useradd --system --home-dir "${FX_HOME}" --shell /usr/sbin/nologin "${FX_USER}"
fi

echo "==> 3/8 确认 ${FX_HOME} 归属 ${FX_USER}"
if [[ ! -d "${FX_HOME}" ]]; then
    echo "ERROR: ${FX_HOME} 不存在。请先：git clone <repo> ${FX_HOME}"
    exit 2
fi
chown -R "${FX_USER}:${FX_GROUP}" "${FX_HOME}"

echo "==> 4/8 创建 Python venv + 安装依赖（含 live extras）"
sudo -u "${FX_USER}" python3 -m venv "${FX_HOME}/venv"
sudo -u "${FX_USER}" "${FX_HOME}/venv/bin/pip" install -U pip
sudo -u "${FX_USER}" "${FX_HOME}/venv/bin/pip" install -e "${FX_HOME}[live]"

echo "==> 5/8 配置 /etc/fx/fx.env"
mkdir -p /etc/fx
if [[ ! -f /etc/fx/fx.env ]]; then
    cp "${FX_HOME}/deploy/env/fx.env.example" /etc/fx/fx.env
    chown root:"${FX_GROUP}" /etc/fx/fx.env
    chmod 0640 /etc/fx/fx.env
    echo "    *** 已生成 /etc/fx/fx.env，请立即编辑填入 FX_API_KEY 等机密 ***"
    echo "    *** 推荐：openssl rand -hex 32  生成 FX_API_KEY"
else
    echo "    /etc/fx/fx.env 已存在，跳过"
fi

echo "==> 6/8 安装 systemd unit"
cp "${FX_HOME}"/deploy/systemd/fx-*.service /etc/systemd/system/
cp "${FX_HOME}"/deploy/systemd/fx-*.timer /etc/systemd/system/
systemctl daemon-reload

echo "==> 7/8 启用 unit（暂不启动，编辑 fx.env 后再 start）"
for unit in fx-schedule fx-serve fx-watch fx-bot; do
    systemctl enable "${unit}.service"
done
for tmr in fx-backup.timer fx-retention.timer; do
    systemctl enable "${tmr}"
done

echo "==> 8/8 安装完成"
cat <<'EOF'

下一步：
  1. 编辑 /etc/fx/fx.env（特别是 FX_API_KEY、DISCORD_*、FX_DASHBOARD_URL）
  2. 编辑 /opt/fx/config/settings.yaml 把 exchanges 改成你要的（建议 ["binance","okx","bybit"]）
  3. systemctl start fx-schedule fx-serve fx-watch fx-bot
  4. systemctl start fx-backup.timer fx-retention.timer
  5. 跑一次冒烟：
       /opt/fx/venv/bin/fx demo
  6. 部署 Caddy + DuckDNS（见 README_DEPLOY.md）

日志：
  journalctl -u fx-schedule -f
  journalctl -u fx-serve -f
  curl -s http://127.0.0.1:8000/readyz | jq .

EOF
