# fx 部署手冊（Ubuntu 24.04 VPS）

针对**个人自用 + 公网 dashboard + Discord 私人频道 + Binance/OKX/Bybit 三所**
的最小可行部署。其他场景按需裁剪。

---

## 前置准备

| 项目 | 说明 |
|---|---|
| VPS | Ubuntu 24.04 LTS，最少 1 vCPU / 1 GB RAM / 10 GB disk |
| 域名 | 免费方案：注册 [DuckDNS](https://www.duckdns.org/) → 拿到 `your-name.duckdns.org` → 指向 VPS 公网 IP |
| Discord | 已建好私人 server + bot token（[https://discord.com/developers](https://discord.com/developers)）|
| 网络 | 开放 80/443 端口（Let's Encrypt + 公网入口） |

---

## 第一次安装（约 10 分钟）

```bash
# 1. 以 root 登录 VPS
ssh root@<vps-ip>

# 2. 把代码放到 /opt/fx
apt-get update && apt-get install -y git
git clone <your-repo-url> /opt/fx
cd /opt/fx

# 3. 跑一键安装脚本（创建 fx 用户、venv、装依赖、注册 systemd）
sudo deploy/scripts/install.sh
```

### 编辑配置

**`/etc/fx/fx.env`**（机密，0640 权限）：

```bash
sudo nano /etc/fx/fx.env
```

关键字段：

- `FX_API_KEY` — `openssl rand -hex 32` 产出的随机字串
- `FX_DASHBOARD_URL` — `https://your-name.duckdns.org`
- `DISCORD_BOT_TOKEN` / `DISCORD_APPLICATION_ID` / `DISCORD_GUILD_ID` / `DISCORD_CHANNEL_ID`
- `DISCORD_WEBHOOK_URL` — 如果同时用 webhook 推送

**`/opt/fx/config/settings.yaml`** — 切到三所同扫：

```yaml
exchanges: ["binance", "okx", "bybit"]
```

第一周建议 `universe.top_n: 100`（三所 = 300 symbol），稳定后再升 200。

### 启动 + 验证

```bash
# 启动 4 个长跑 service + 2 个 timer
sudo systemctl start fx-schedule fx-serve fx-watch fx-bot
sudo systemctl start fx-backup.timer fx-retention.timer

# 跑一次冒烟（离线 demo 不需要网络）
sudo -u fx /opt/fx/venv/bin/fx demo

# 检查状态
sudo deploy/scripts/healthcheck.sh
```

---

## 部署 Caddy 反向代理

```bash
# 安装 Caddy（Ubuntu 24.04 官方源）
sudo apt-get install -y debian-keyring debian-archive-keyring apt-transport-https
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt-get update && sudo apt-get install -y caddy

# 部署 Caddyfile
sudo cp /opt/fx/deploy/caddy/Caddyfile.example /etc/caddy/Caddyfile
sudo nano /etc/caddy/Caddyfile     # 把 your-name.duckdns.org 改成实际域名
sudo systemctl reload caddy

# 验证 TLS 已就位
curl -sI https://your-name.duckdns.org/healthz
# 应见 HTTP/2 200, Strict-Transport-Security header
```

浏览器打开 `https://your-name.duckdns.org` 应看到 dashboard。

---

## 日常运维

### 看实时日志

```bash
journalctl -u fx-schedule -f      # 收线扫描 + outcome backfill
journalctl -u fx-serve -f         # dashboard 请求
journalctl -u fx-watch -f         # WS 异动监控
journalctl -u fx-bot -f           # Discord 命令
```

### 健康检查

```bash
sudo deploy/scripts/healthcheck.sh
```

输出包含：4 个 systemd unit 状态 + `/readyz` 检查项 + 最近 1 小时 error 事件。

### Dashboard 红灯解读

`/readyz` 与 `/api/system/status` 的 `degraded` 字段亮红，意味着上一轮 scan 持
久化失败。SOP：

```bash
# 1. 看根因
sqlite3 /opt/fx/fx.db \
  "SELECT created_at, event_type, message FROM system_event \
   WHERE level='error' ORDER BY created_at DESC LIMIT 10"

# 2. 看磁盘
df -h /opt/fx

# 3. 看 sqlite 健康
sudo -u fx sqlite3 /opt/fx/fx.db 'PRAGMA quick_check'

# 4. 红灯应自动复位：下一轮 cron 跑成功时清掉
# 强制触发：curl -X POST -H "X-API-Key: $FX_API_KEY" https://your-name.duckdns.org/api/rescan
```

---

## 备份与恢复

### 备份机制

- `fx-backup.timer` 每日 02:00 UTC 触发 `backup.sh`
- `backup.sh` 调用 `fx backup-db` → 写入 `/opt/fx/backups/fx_<ts>.db`
- 完成后跑 `PRAGMA integrity_check`，失败即删除半成品并 exit 2（journal 可见）
- 保留 7 天，超过自动删除

### 恢复演练（建议安装后立即跑一次）

```bash
# 1. 停服务
sudo systemctl stop fx-schedule fx-serve fx-watch fx-bot

# 2. 备份当前 db 防万一
sudo cp /opt/fx/fx.db /opt/fx/fx.db.before_restore_$(date +%s)

# 3. 用最近一次 backup 替换
sudo -u fx cp $(ls -t /opt/fx/backups/fx_*.db | head -1) /opt/fx/fx.db

# 4. 起服务
sudo systemctl start fx-schedule fx-serve fx-watch fx-bot

# 5. 看 /readyz 是否绿
sudo deploy/scripts/healthcheck.sh
```

---

## 升级

```bash
cd /opt/fx
sudo deploy/scripts/update.sh
```

脚本会 `git pull` + 重新装依赖 + 重启所有 service。

---

## 监控告警（可选）

- `/healthz` 与 `/readyz` 端点可接 UptimeRobot、Healthchecks.io 等免费监控
- 推荐配置：每 5 分钟 GET `/readyz`，非 200 → 邮件/Telegram 通知

---

## 第一周 burn-in 观察清单

| 指标 | 怎么看 | 期望 |
|---|---|---|
| 每轮 scan 耗时 | `journalctl -u fx-schedule \| grep "scan persisted"` | < 30 秒 |
| RAM 峰值 | `systemctl status fx-schedule` 或 `htop -u fx` | < 1 GB |
| heartbeat 时差 | dashboard System 页 | scan 与 validate 在预期 cron 时刻 |
| degraded 红灯 | `/readyz` `.checks.persist.ok` | 一直 True |
| Discord 推送 | 私人频道 | 每小时整点附近若有候选会推送 |
| backup | `ls -la /opt/fx/backups/` | 每日 02:10 UTC 之后多一个新文件 |

24-48h 跑下来若都健康，可升 `top_n: 200`。

---

## 故障排查

| 症状 | 排查 |
|---|---|
| `fx serve` 起不来 | `journalctl -u fx-serve -n 50`，常见：FX_API_KEY 没设 → 503；端口被占 |
| dashboard 502 | `systemctl status fx-serve`；Caddy 在 `health_check` 后会自动避开挂掉的后端 |
| Discord bot 无响应 | `journalctl -u fx-bot`，常见：token 错、应用未邀请到 server、`DISCORD_GUILD_ID` 不匹配 |
| 三所中某家拉数据失败 | 正常 — `run_multi_scan` 内 try/except 隔离，单家失败不影响其他两家；查 `journalctl -u fx-schedule \| grep ERROR` |
| sqlite 报 `database is locked` | WAL 已开应不会出现；若持续看 `system_event.scan_persist_failed`，可能要重启 schedule service |

---

## 安全提醒

- **绝不要把 `/etc/fx/fx.env` 提交到 git**
- **绝不要把 `FX_HOST` 改成 `0.0.0.0`**（Caddy 在前面做公网入口）
- 定期轮换 `FX_API_KEY`（改 `/etc/fx/fx.env` + `systemctl restart fx-serve`）
- DuckDNS token 也要保密（如果用到自动更新 IP）

---

## 参考

- [REPAIR_PLAN.md](../REPAIR_PLAN.md) — 已知 + 待修问题清单
- [AUDIT_FIXES.md](../AUDIT_FIXES.md) — 前期审计修复记录
- [ISSUE_01_scan_atomicity.md](../ISSUE_01_scan_atomicity.md) — scan 原子化背景
- [ISSUE_02_rule_version_binding.md](../ISSUE_02_rule_version_binding.md) — 规则版本绑定背景
- [ISSUE_03_outcome_validation.md](../ISSUE_03_outcome_validation.md) — outcome ATR-normalized 背景
