# fx — 加密货币市场状态识别器 / 扫盘器

`fx` 周期性或实时扫描加密货币市场，拉取多周期 K 线、资金费率与现价，计算技术指标快照，并将每个交易对归入市场状态。结果通过 SQLite 持久化、FastAPI 看板、Discord 推送和 Discord slash commands 展示。

本项目是辅助分析终端，不输出买卖指令。

## 当前能力

- **指标引擎**：默认计算 `1h / 4h / 1d` 多周期 OHLC、涨跌幅、振幅、ATR、剩余动能、百分位、布林 %B / 带宽、MAD、资金费率等指标。
- **状态识别**：输出 9 个市场状态 + `INSUFFICIENT_DATA` 资料状态，包括恐慌下跌、暴拉过热、混乱观望、衰竭、冲击扩张、低波压缩和正常轮动。
- **数据质量**：追踪 `DATA_OK / WARMING_UP / RANK_INCOMPLETE / FUNDING_INCOMPLETE / STALE_DATA / QUARANTINED`，榜单和 Discord 推送会过滤不可信数据。
- **多交易所**：通过通用 `CcxtProvider` 支持 Binance / OKX / Bybit，结果 key 使用 `交易所:交易对`，避免同名交易对互相覆盖。
- **存储与看板**：SQLite 保存最新结果、历史 snapshot、outcome 验证、watchlist、系统事件、心跳和推送日志；FastAPI 提供 JSON API 与多页面中文看板。
- **市场榜单**：从最新 snapshot 派生异常榜、冲击榜、MAD 偏离榜、衰竭榜、压缩榜。
- **Discord**：Webhook 推送重要状态与榜单候选；discord.py Gateway bot 提供 overview、boards、state、watchlist、quality、validation、system、alerts、silence、rescan、backfill 等命令。
- **实时监控**：使用 ccxt.pro WebSocket 现价流，根据剩余动能语义捕捉 tick 级异动。
- **运维工具**：扫描/backfill 心跳、system event、数据质量检查、SQLite 在线备份、TTL 清理、outcome 后置验证。

联网功能需要可访问交易所和 Discord，并安装 live 依赖：

```bash
pip install -e ".[live]"
```

核心逻辑可用 mock 离线测试。

## 快速开始

```bash
pip install -e .                      # 核心依赖
.venv/bin/python -m pytest -q         # 运行测试
PYTHONPATH=src python -m fx.main demo  # 离线合成数据跑通闭环
```

联网运行：

```bash
fx run-scan                 # 跑一轮真实交易所扫描并打印摘要
fx serve                    # 启动看板，默认 http://127.0.0.1:8000
fx schedule                 # 启动收线扫描 + outcome 回填 + TTL 自动清理
fx bot                      # 启动 Discord Gateway bot，需要 DISCORD_BOT_TOKEN
fx watch                    # 启动 WebSocket 实时异动监控，需要 ccxt.pro
```

运维命令：

```bash
fx validate-outcomes        # 手动跑 outcome backfill
fx backup-db                # SQLite 在线备份到 backups/
fx retention-cleanup        # 按 TTL 清理历史表
fx discord-sync-commands    # 同步 Discord slash commands
```

## 配置

运行配置集中在 `config/settings.yaml`：

- `timeframes`：默认 `["1h", "4h", "1d"]`
- `universe`：Top N、quote、市场类型、杠杆 token 过滤
- `percentile_window`：各周期百分位窗口
- `bollinger` / `atr_period` / `mad` / `funding`：指标参数
- `exchange` / `exchanges` / `exchange_options`：交易所选择与 ccxt 选项
- `realtime`：实时监控周期和剩余动能阈值

部署参数通过环境变量传入，参考 `.env.example`。交易所行情扫描只使用公开
market-data API，不需要 Binance / OKX / Bybit 私有 API key。

## API 摘要

看板后端由 `fx.output.web.app:create_app()` 提供：

- `GET /healthz`
- `GET /readyz`
- `GET /api/scan/latest`
- `POST /api/rescan`
- `GET /api/boards`
- `GET /api/watchlist`
- `PUT /api/watchlist`
- `DELETE /api/watchlist`
- `GET /api/symbol-detail`
- `GET /api/state/validation`
- `POST /api/state/run-validation`
- `GET /api/system/status`
- `GET /api/system/quality`

写操作可用 `FX_API_KEY` 启用 `X-API-Key` 校验；未设置时默认跳过，便于本地开发。

## 目录

```text
src/fx/
  config.py                  配置加载与 schema
  models.py                  SymbolMetrics / ScanResult 数据结构
  indicators/                指标计算与 engine 编排
  states/                    周期状态、单币状态、综合状态、榜单、数据质量、outcome
  data/                      DataProvider、ccxt provider、universe、缓存、限频
  scanner/                   批量扫描、定时调度、实时监控
  output/store.py            SQLite 持久化
  output/web/                FastAPI 看板与前端 HTML
  notify/                    Discord webhook alert router 与 interactions
  output/discord_bot/        discord.py Gateway bot
  ops/                       心跳、数据质量检查、备份/保留策略辅助
  main.py                    CLI 入口
```
