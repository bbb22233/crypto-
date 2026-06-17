"""扫盘看板 V2 —— 多页面、中文化、专业终端风。

结构：
  顶部状态栏（最近扫描 / 推送 / 回填 / 当前 UTC 时钟）
  ┌────────┬──────────────────────────┐
  │左侧导航│           主工作区        │
  │ 总览   │   (按 hash route 切换)   │
  │ 榜单   │                          │
  │ 全币表 │                          │
  │ 观察   │                          │
  │ 验证   │                          │
  │ 系统   │                          │
  └────────┴──────────────────────────┘
                + 全局右侧 Drilldown 抽屉

约定：
- 后端状态枚举 / API 字段 / hash route 保持英文（state_v1.0.0 字段稳定）
- 所有用户可见文案中文化（映射在 JS 顶部）
- Drilldown 抽屉全局保留，任何页面点 symbol 都能打开
- 「辅助分析终端，不是交易信号系统」—— 文案严格回避 买入/做空/止盈 等
"""

from __future__ import annotations

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>fx 加密市场雷达</title>
<style>
  :root {
    --g: #33ff66; --dim: #1f8a45; --bg: #050805; --panel: #0a120c;
    --warn: #ffcc00; --err: #ff4455; --up: #33ff66; --down: #ff4455;
    --blue: #66ccff; --gray: #777;
    --orange: #ff9933;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; background: var(--bg); }
  body {
    color: var(--g); font-family: ui-monospace, "SF Mono", Menlo, Consolas, "Courier New", monospace;
    font-size: 13px; line-height: 1.4;
    text-shadow: 0 0 4px rgba(51,255,102,.35);
  }
  body::before {
    content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 9;
    background: repeating-linear-gradient(0deg, rgba(0,0,0,0) 0, rgba(0,0,0,0) 2px, rgba(0,0,0,.18) 3px);
  }
  /* ── 顶栏（三區 grid） ── */
  .topbar {
    display: grid;
    grid-template-columns: auto 1fr auto;
    align-items: center;
    gap: 8px 16px;
    padding: 5px 10px;
    border-bottom: 1px solid var(--dim);
    background: var(--panel);
    position: sticky; top: 0; z-index: 20;
    min-height: 32px;
  }
  .topbar .left  { display: flex; align-items: center; gap: 8px; }
  .topbar .left h1 { margin: 0; font-size: 13px; letter-spacing: 1px; white-space: nowrap; }
  .topbar .left h1 .blink { animation: blink 1s steps(2,start) infinite; }
  @keyframes blink { to { visibility: hidden; } }
  .topbar .center {
    display: flex; gap: 10px; font-size: 10px; color: var(--dim);
    flex-wrap: wrap; align-items: center;
  }
  .topbar .center .kv { display: inline-flex; gap: 3px; align-items: baseline; white-space: nowrap; }
  .topbar .center .k  { color: var(--gray); }
  .topbar .center .v  { color: var(--g); }
  .topbar .center .v.warn { color: var(--warn); }
  .topbar .center .v.err  { color: var(--err); }
  .topbar .center .sep   { color: var(--dim); opacity: .5; }
  .topbar .right { display: flex; align-items: center; gap: 6px; justify-self: end; }

  /* ── 主布局 ── */
  .layout { display: grid; min-height: calc(100vh - 32px); }

  /* ── 侧栏 ── */
  .sidebar {
    border-right: 1px solid var(--dim); background: var(--panel);
    padding: 4px 0; overflow-y: auto; align-self: start;
  }
  .sidebar a {
    display: flex; align-items: center; gap: 8px;
    padding: 6px 10px; color: var(--dim);
    text-decoration: none; font-size: 12px; letter-spacing: .5px;
    border-left: 2px solid transparent; white-space: nowrap;
  }
  .sidebar a:hover { color: var(--g); background: rgba(51,255,102,.05); }
  .sidebar a.active { color: var(--orange); border-left-color: var(--orange); background: rgba(255,153,51,.08); }
  .sidebar a .ico { font-size: 14px; flex-shrink: 0; width: 18px; text-align: center; }

  /* ── 桌面（≥1025px）：sidebar 显示 ── */
  @media (min-width: 1025px) {
    .layout { grid-template-columns: 130px 1fr; }
    .sidebar { position: sticky; top: 32px; max-height: calc(100vh - 32px); }
    .sidebar a .ico { display: inline; }
  }
  /* ── 平板（481-1024px）：sidebar 窄版 ── */
  @media (min-width: 481px) and (max-width: 1024px) {
    .layout { grid-template-columns: 56px 1fr; }
    .sidebar { position: sticky; top: 32px; max-height: calc(100vh - 32px); }
    .sidebar a { justify-content: center; padding: 8px 4px; font-size: 9px; flex-direction: column; gap: 2px; border-left: none; border-bottom: 2px solid transparent; }
    .sidebar a .ico { font-size: 16px; width: auto; }
    .sidebar a.active { border-left-color: transparent; border-bottom-color: var(--orange); }
  }
  /* ── 手机（≤480px）：底部 tab bar ── */
  @media (max-width: 480px) {
    .layout { grid-template-columns: 1fr; padding-bottom: 48px; }
    .sidebar {
      position: fixed; bottom: 0; left: 0; right: 0; top: auto;
      display: flex; flex-direction: row; overflow-x: auto;
      border-right: none; border-top: 1px solid var(--dim);
      z-index: 30; padding: 2px 0;
      max-height: none;
    }
    .sidebar a {
      flex: 1; justify-content: center; padding: 4px 2px;
      font-size: 9px; flex-direction: column; gap: 1px;
      border-left: none; border-bottom: none;
      min-width: 0;
    }
    .sidebar a .ico { font-size: 14px; width: auto; }
    .sidebar a.active { border-left-color: transparent; border-bottom: none; color: var(--orange); }
    .sidebar a span:last-child { font-size: 8px; }
  }

  /* ── 主工作区 ── */
  .main { padding: 8px 10px 40px; min-width: 0; overflow-x: hidden; }
  .page { display: none; }
  .page.show { display: block; }
  .page h2 { font-size: 13px; margin: 0 0 8px; letter-spacing: 2px; color: var(--g); border-bottom: 1px solid var(--dim); padding-bottom: 4px; }
  .page p.hint { color: var(--dim); font-size: 10px; margin: 0 0 10px; }

  /* ── 通用控件 ── */
  button, .btn {
    font-family: inherit; font-size: 11px; color: var(--g);
    background: transparent; border: 1px solid var(--g);
    padding: 3px 8px; cursor: pointer; text-transform: uppercase;
    letter-spacing: 1px;
  }
  button:hover { background: var(--g); color: #000; text-shadow: none; }
  button:disabled { opacity: .4; cursor: wait; }
  button.primary { background: var(--orange); border-color: var(--orange); color: #000; text-shadow: none; }
  button.danger { color: var(--err); border-color: var(--err); }
  button.danger:hover { background: var(--err); color: #000; }
  input[type=text], input[type=search], select, textarea {
    background: #000; border: 1px solid var(--dim); color: var(--g);
    font-family: inherit; padding: 3px 6px; font-size: 11px;
  }
  textarea { resize: vertical; }

  /* ── 状态 chip ── */
  .chip { display: inline-block; padding: 1px 5px; border: 1px solid currentColor; font-size: 10px; }
  .sd-PANIC_DOWN, .sd-BLOWOFF_UP { color: var(--err); }
  .sd-CHAOS_NO_TRADE { color: var(--warn); }
  .sd-UP_EXHAUSTION, .sd-DOWN_EXHAUSTION { color: var(--warn); }
  .sd-UP_IMPULSE_EXPANSION { color: var(--up); }
  .sd-DOWN_IMPULSE_EXPANSION { color: var(--down); }
  .sd-LOW_VOL_COMPRESSION { color: var(--blue); }
  .sd-NORMAL_ROTATION { color: var(--g); }
  .sd-INSUFFICIENT_DATA { color: var(--gray); }
  .ws-NEW { color: var(--dim); }
  .ws-REVIEWED { color: var(--dim); }
  .ws-WATCHING { color: var(--blue); }
  .ws-IMPORTANT { color: var(--orange); }
  .ws-IGNORED { color: var(--gray); opacity: .55; }
  .dq-DATA_OK { color: var(--g); }
  .dq-WARMING_UP { color: var(--blue); }
  .dq-RANK_INCOMPLETE { color: var(--warn); }
  .dq-FUNDING_INCOMPLETE { color: var(--warn); }
  .dq-STALE_DATA { color: var(--err); }
  .dq-QUARANTINED { color: var(--err); }

  /* ── 表格 ── */
  .tbl-wrap { overflow-x: auto; border: 1px solid var(--dim); background: var(--panel); }
  table { border-collapse: collapse; width: 100%; font-size: 11px; }
  th, td { padding: 3px 6px; text-align: right; border-bottom: 1px solid rgba(31,138,69,.3); white-space: nowrap; }
  th:first-child, td:first-child { text-align: left; }
  th { position: sticky; top: 0; background: #0a120c; border-bottom: 1px solid var(--dim); cursor: pointer; user-select: none; color: var(--dim); font-weight: normal; z-index: 2; font-size: 10px; }
  th.sorted { color: var(--g); }
  th.sorted::after { content: " ▼"; }
  th.sorted.asc::after { content: " ▲"; }
  /* 固定左侧栏（全幣表 symbol + 最終状态） */
  th.sticky-col, td.sticky-col { position: sticky; left: 0; z-index: 3; background: var(--bg); }
  th.sticky-col { z-index: 4; }
  th.sticky-col + th.sticky-col,
  td.sticky-col + td.sticky-col { left: 70px; }
  tr:hover td.sticky-col { background: var(--bg); }
  tr:hover td { background: rgba(51,255,102,.08); }
  tr.row-clickable { cursor: pointer; }
  tr.row-ignored { opacity: .5; }
  /* 手机橫向滾動：用 tbl-wrap 控制，不要讓 tbody 的 overflow-y 干擾 sticky */
  @media (max-width: 480px) {
    #sym-body { overflow-y: visible !important; height: auto !important; display: table-row-group !important; }
    .tbl-wrap { overflow-x: auto; }
  }
  .pos { color: var(--up); } .neg { color: var(--down); } .muted { color: var(--dim); }

  /* ── 卡片（加微陰影強化邊界） ── */
  .card {
    border: 1px solid var(--dim); background: var(--panel);
    padding: 8px 10px; margin-bottom: 8px;
    box-shadow: 0 0 0 1px rgba(51,255,102,.08);
  }
  .card h3 { margin: 0 0 5px; font-size: 11px; color: var(--dim); letter-spacing: 1px; }
  .kv { display: grid; grid-template-columns: 120px 1fr; gap: 3px 8px; font-size: 11px; }
  .kv .k { color: var(--dim); }

  /* ── 摘要面板（自適應卡片） ── */
  .summary-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 8px; margin-bottom: 10px; }
  .stat-card { border: 1px solid var(--dim); background: var(--panel); padding: 8px 10px; box-shadow: 0 0 0 1px rgba(51,255,102,.08); }
  .stat-card .label { color: var(--dim); font-size: 10px; letter-spacing: 1px; }
  .stat-card .value { font-size: 20px; margin-top: 3px; }
  .stat-card .sub { color: var(--dim); font-size: 10px; margin-top: 2px; }
  .stat-card .value.warn { color: var(--warn); }
  .stat-card .value.err { color: var(--err); }
  .stat-card .value.ok { color: var(--g); }

  /* ── 状态分布柱 ── */
  .distribution { border: 1px solid var(--dim); background: var(--panel); padding: 8px 10px; box-shadow: 0 0 0 1px rgba(51,255,102,.08); }
  .distribution .bar { display: flex; height: 16px; background: #000; border: 1px solid var(--dim); }
  .distribution .bar > div { font-size: 9px; text-align: center; line-height: 16px; overflow: hidden; }
  .distribution .legend { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; font-size: 10px; }
  .distribution .legend .item { display: flex; align-items: center; gap: 3px; }
  .distribution .legend .dot { display: inline-block; width: 7px; height: 7px; border: 1px solid currentColor; }

  /* ── 榜单 ── */
  .boards-grid { display: grid; gap: 8px; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); }
  .board { border: 1px solid var(--dim); background: var(--panel); }
  .board .bh { padding: 4px 8px; border-bottom: 1px solid var(--dim); display: flex; justify-content: space-between; align-items: center; font-size: 11px; }
  .board .bh .name { color: var(--g); letter-spacing: 1px; }
  .board .bh .ub { color: var(--warn); font-size: 9px; }
  .board .bnote { color: var(--gray); font-size: 9px; padding: 2px 8px; border-bottom: 1px dashed rgba(31,138,69,.4); }
  .board table { font-size: 10px; }
  .board th { font-size: 9px; }
  .board td { padding: 2px 5px; }

  /* ── 过滤欄 ── */
  .filters { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; padding: 5px 8px; border: 1px solid var(--dim); background: var(--panel); margin-bottom: 6px; }
  .filters label { color: var(--dim); font-size: 10px; letter-spacing: 1px; }

  /* ── Drawer ── */
  .drawer-overlay { position: fixed; inset: 0; background: rgba(0,0,0,.55); z-index: 50; display: none; }
  .drawer-overlay.show { display: block; }
  .drawer { position: fixed; top: 0; right: 0; bottom: 0; width: 520px; max-width: 92vw; background: var(--panel); border-left: 1px solid var(--orange); z-index: 51; transform: translateX(100%); transition: transform .18s ease-out; display: flex; flex-direction: column; }
  .drawer.show { transform: translateX(0); }
  /* 手机 Drawer：全螢幕覆盖 */
  @media (max-width: 480px) {
    .drawer { width: 100vw; max-width: 100vw; border-left: none; border-top: 1px solid var(--orange); top: auto; height: 92vh; transform: translateY(100%); }
    .drawer.show { transform: translateY(0); }
  }
  .drawer-head { display: flex; justify-content: space-between; align-items: center; padding: 6px 10px; border-bottom: 1px solid var(--dim); gap: 6px; }
  .drawer-head .title { font-size: 12px; }
  .drawer-head .x { cursor: pointer; color: var(--err); border: 1px solid var(--err); padding: 2px 6px; font-family: inherit; font-size: 13px; background: transparent; }
  .drawer-body { overflow-y: auto; padding: 8px 10px; flex: 1; font-size: 11px; }
  .drawer h3 { font-size: 11px; color: var(--dim); margin: 10px 0 4px; letter-spacing: 1px; border-bottom: 1px dashed var(--dim); padding-bottom: 2px; }
  .drawer h3:first-child { margin-top: 0; }
  .drawer table { border-collapse: collapse; width: 100%; font-size: 10px; }
  .drawer th, .drawer td { padding: 2px 5px; border-bottom: 1px solid rgba(31,138,69,.2); }
  .drawer th { text-align: left; color: var(--dim); font-weight: normal; }
  .path { display: flex; flex-wrap: wrap; gap: 3px; align-items: center; }
  .path .arrow { color: var(--dim); }
  .scores-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 3px 8px; }
  .score-cell { display: flex; justify-content: space-between; padding: 2px 5px; border: 1px solid var(--dim); }
  .score-cell.hi { border-color: var(--orange); color: var(--orange); }
  .score-cell .lbl { color: var(--dim); font-size: 10px; }

  .board-row { display: flex; justify-content: space-between; padding: 2px 4px; border-bottom: 1px solid rgba(31,138,69,.2); }
  .board-row .nm { color: var(--dim); }
  .board-row .rk { color: var(--g); }
  .board-row .rk.miss { color: var(--gray); }
  .wl-row { display: flex; flex-wrap: wrap; gap: 3px; margin: 3px 0; align-items: center; }
  .wl-row button { padding: 2px 7px; font-size: 10px; }
  .wl-row button.active { background: var(--g); color: #000; text-shadow: none; }
  .wl-row button.IMPORTANT.active { background: var(--orange); border-color: var(--orange); }
  .wl-row button.IGNORED.active { background: var(--gray); border-color: var(--gray); color: #fff; }
  textarea.wl-note { width: 100%; min-height: 60px; font-size: 11px; padding: 5px; }
  .wl-saved { color: var(--g); font-size: 10px; margin-left: 6px; }
  .wl-saved.err { color: var(--err); }

  /* ── 空提示 ── */
  .empty { color: var(--gray); padding: 14px; text-align: center; font-size: 11px; }

  /* ── 手机微调 ── */
  @media (max-width: 480px) {
    .topbar .center { font-size: 9px; gap: 6px; }
    .topbar .left h1 { font-size: 11px; }
    .summary-grid { grid-template-columns: repeat(2, 1fr); }
    .drawer { width: 100vw; max-width: 100vw; border-left: none; top: auto; bottom: 0; height: 88vh; border-top: 1px solid var(--orange); border-left: none; transform: translateY(100%); }
    .drawer.show { transform: translateY(0); }
    .boards-grid { grid-template-columns: 1fr; }
  }
</style>
</head>
<body>

<!-- 顶部状态栏（三区） -->
<div class="topbar">
  <div class="left">
    <h1>🔭 fx<span class="blink">_</span></h1>
  </div>
  <div class="center">
    <span class="kv"><span class="k">扫描</span> <span id="tb-scan" class="v">—</span></span>
    <span class="sep">·</span>
    <span class="kv"><span class="k">推送</span> <span id="tb-discord" class="v">—</span></span>
    <span class="sep">·</span>
    <span class="kv"><span class="k">回填</span> <span id="tb-backfill" class="v">—</span></span>
    <span class="sep">·</span>
    <span id="tb-clock" class="v"></span>
  </div>
  <div class="right">
    <button id="scan-btn" onclick="doScan()">▶ 扫描</button>
  </div>
</div>

<div class="layout">

  <!-- 左侧导航 -->
  <nav class="sidebar">
    <a href="#/overview" data-route="overview"><span class="ico">◆</span><span>总览</span></a>
    <a href="#/boards" data-route="boards"><span class="ico">▣</span><span>市场榜单</span></a>
    <a href="#/symbols" data-route="symbols"><span class="ico">☰</span><span>全币表</span></a>
    <a href="#/watchlist" data-route="watchlist"><span class="ico">★</span><span>观察列表</span></a>
    <a href="#/validation" data-route="validation"><span class="ico">✓</span><span>验证统计</span></a>
    <a href="#/system" data-route="system"><span class="ico">⚙</span><span>系统状态</span></a>
  </nav>

  <!-- 主工作区 -->
  <main class="main">

    <!-- Overview 总览 -->
    <section class="page" id="page-overview">
      <h2>总览</h2>
      <p class="hint">市场状态分布、当前异常计数、推送统计；点入榜单或全币表查看明细。</p>
      <div class="summary-grid" id="ov-stats"></div>
      <div class="distribution" id="ov-distribution">
        <div class="muted" style="font-size:11px;letter-spacing:1px;margin-bottom:6px">状态分布（最近一轮）</div>
        <div class="bar" id="ov-bar"></div>
        <div class="legend" id="ov-legend"></div>
      </div>
    </section>

    <!-- Boards 市场榜单 -->
    <section class="page" id="page-boards">
      <h2>市场榜单</h2>
      <p class="hint">辅助分析榜单，仅供市场观察</p>
      <div id="boards-grid" class="boards-grid"></div>
    </section>

    <!-- Symbols 全币表 -->
    <section class="page" id="page-symbols">
      <h2>全币表</h2>
      <p class="hint">最新一轮全部币种的高密度指标表，可按状态 / 观察标记 / 文本搜索。</p>
      <div class="filters">
        <label>搜索 <input type="search" id="sym-filter" placeholder="符号片段…" style="min-width:140px"></label>
        <label>状态
          <select id="state-filter"><option value="">全部状态</option></select>
        </label>
        <label>观察标记
          <select id="watch-filter">
            <option value="">全部</option>
            <option value="any">任意标记</option>
            <option value="NEW">未处理</option>
            <option value="REVIEWED">已查看</option>
            <option value="WATCHING">观察中</option>
            <option value="IMPORTANT">重点关注</option>
            <option value="IGNORED">已忽略</option>
            <option value="unmarked">未标记</option>
          </select>
        </label>
        <button id="sym-cols-btn" onclick="toggleColsPanel()" title="自定义列">☰ 列</button>
        <div id="sym-cols-panel" class="cols-panel" style="display:none"></div>
        <span class="muted" style="margin-left:auto">显示 <span id="sym-count">—</span> / <span id="sym-total">—</span></span>
      </div>
      <div class="tbl-wrap">
        <table id="sym-tbl">
          <thead><tr id="sym-head"></tr></thead>
          <tbody id="sym-body"></tbody>
        </table>
      </div>
    </section>

    <!-- Watchlist 观察列表 -->
    <section class="page" id="page-watchlist">
      <h2>观察列表</h2>
      <p class="hint">人工标记和备注，跨重启持久化；可直接进入单币详情修改。</p>
      <div class="filters">
        <label>分组
          <select id="wl-group">
            <option value="">全部</option>
            <option value="IMPORTANT">重点关注</option>
            <option value="WATCHING">观察中</option>
            <option value="REVIEWED">已查看</option>
            <option value="NEW">未处理</option>
            <option value="IGNORED">已忽略</option>
          </select>
        </label>
        <span class="muted" style="margin-left:auto">共 <span id="wl-count">0</span> 条</span>
      </div>
      <div id="wl-list"></div>
    </section>

    <!-- Validation 验证统计 -->
    <section class="page" id="page-validation">
      <h2>验证统计</h2>
      <p class="hint">状态识别系统的后置 24h 验证。命中率仅在样本数足够（USABLE / STABLE）时有意义。</p>
      <div class="filters">
        <button onclick="runValidation()">▶ 触发回填</button>
        <span id="val-status" class="muted">读取中…</span>
      </div>
      <div class="tbl-wrap">
        <table>
          <thead><tr>
            <th style="text-align:left">最终状态</th>
            <th>样本数</th>
            <th>样本状态</th>
            <th>命中率</th>
            <th>24h 平均涨跌</th>
            <th>24h 平均振幅</th>
            <th>24h 平均上沖</th>
            <th>24h 平均下杀</th>
            <th>版本</th>
          </tr></thead>
          <tbody id="val-body"></tbody>
        </table>
      </div>
    </section>

    <!-- System 系统状态 -->
    <section class="page" id="page-system">
      <h2>系统状态</h2>
      <p class="hint">扫描 / 回填 / Discord / API 健康。Discord webhook 是否已配置；最近 20 条推送记录。</p>
      <div id="sys-content"></div>
    </section>

  </main>
</div>

<!-- 全局 Drilldown 抽屉 -->
<div id="drawer-overlay" class="drawer-overlay" onclick="closeDrawer()"></div>
<div id="drawer" class="drawer">
  <div class="drawer-head">
    <div class="title">
      <span id="drawer-symbol"></span>
      <span id="drawer-state"></span>
    </div>
    <button class="x" onclick="closeDrawer()" title="关闭">×</button>
  </div>
  <div id="drawer-body" class="drawer-body"><p class="muted">— 请选择一个币种 —</p></div>
</div>

<script>
// ============================================================================
// 中文化映射（后端字段不变 → 展示层翻译）
// ============================================================================
const STATE_LABELS = {
  PANIC_DOWN: "恐慌下跌",
  BLOWOFF_UP: "暴拉过热",
  CHAOS_NO_TRADE: "混乱观望",
  UP_EXHAUSTION: "上涨衰竭",
  DOWN_EXHAUSTION: "下跌衰竭",
  UP_IMPULSE_EXPANSION: "上行冲击",
  DOWN_IMPULSE_EXPANSION: "下行冲击",
  LOW_VOL_COMPRESSION: "低波压缩",
  NORMAL_ROTATION: "正常轮动",
  INSUFFICIENT_DATA: "数据不足",
};
const STATE_ORDER = ["PANIC_DOWN", "BLOWOFF_UP", "CHAOS_NO_TRADE",
                     "UP_EXHAUSTION", "DOWN_EXHAUSTION",
                     "UP_IMPULSE_EXPANSION", "DOWN_IMPULSE_EXPANSION",
                     "LOW_VOL_COMPRESSION", "NORMAL_ROTATION",
                     "INSUFFICIENT_DATA"];

const WATCH_STATUS_LABELS = {
  NEW: "未处理",
  REVIEWED: "已查看",
  WATCHING: "观察中",
  IMPORTANT: "重点关注",
  IGNORED: "已忽略",
};

const SYM_POSITION_LABELS = {
  ABOVE_BOTH_MA: "MA21 上方",
  BELOW_BOTH_MA: "MA21 下方",
  BULL_PULLBACK: "牛回调（MA21- / MA72+）",
  BEAR_REBOUND: "熊反弹（MA21+ / MA72-）",
  MIDLINE: "均衡区",
};
const SYM_MAD_LABELS = {
  MAD_HIGH_EXTREME: "极高偏离",
  MAD_HIGH: "高偏离",
  MAD_LOW_EXTREME: "极低偏离",
  MAD_LOW: "低偏离",
  MAD_TILT_UP: "上倾",
  MAD_TILT_DOWN: "下倾",
  MAD_NEUTRAL: "中性",
};
const SYM_MAD72_LABELS = {
  MA72_HIGH_EXTREME: "极高",
  MA72_HIGH: "高",
  MA72_LOW_EXTREME: "极低",
  MA72_LOW: "低",
  MA72_NEUTRAL: "中性",
};
const SYM_FUNDING_LABELS = {
  LONG_CROWDED_EXTREME: "多军极度拥挤",
  LONG_CROWDED: "多军拥挤",
  SHORT_CROWDED_EXTREME: "空军极度拥挤",
  SHORT_CROWDED: "空军拥挤",
  FUNDING_NEUTRAL: "中性",
  FUNDING_UNKNOWN: "未知",
};

const PERIOD_VOL_LABELS = {
  LOW_VOL_COMPRESSION: "低波压缩",
  QUIET: "安静",
  NORMAL_VOL: "正常",
  VOL_EXPANSION: "放大",
  EXTREME_VOL: "极端",
};
const PERIOD_MOVE_LABELS = {
  UP_EXTREME: "极端上涨",
  UP_IMPULSE: "上行冲击",
  DOWN_EXTREME: "极端下跌",
  DOWN_IMPULSE: "下行冲击",
  QUIET_MOVE: "平稳",
  MIXED_MOVE: "震荡",
};
const PERIOD_LOCATION_LABELS = {
  OUTSIDE_UP: "上轨外",
  UPPER_STRETCHED: "上轨拉伸",
  MID_HIGH: "中上",
  MID: "中位",
  MID_LOW: "中下",
  LOWER_STRETCHED: "下轨拉伸",
  OUTSIDE_DOWN: "下轨外",
};
const PERIOD_ENERGY_LABELS = {
  ENERGY_AVAILABLE: "有动能",
  ON_SCHEDULE: "正常",
  ENERGY_USED: "消耗中",
  OVER_EXTENDED: "过头",
  EXHAUSTED: "衰竭",
};

const BOARD_LABELS = {
  anomaly_board: "异常榜",
  impulse_board: "冲击榜",
  mad_board: "MAD 偏离榜",
  exhaustion_board: "衰竭榜",
  compression_board: "压缩榜",
};
const BOARD_ORDER = ["anomaly_board", "impulse_board", "exhaustion_board",
                     "mad_board", "compression_board"];

const PERIOD_LABELS = {
  vol_state: "波动",
  move_state: "方向",
  location_state: "位置",
  energy_state: "动能",
};

const ALERT_TYPE_LABELS = {
  PANIC_DOWN: "恐慌下跌",
  BLOWOFF_UP: "暴拉过热",
  CHAOS_NO_TRADE: "混乱观望",
  up_exhaustion_state: "上涨衰竭（重点）",
  down_exhaustion_state: "下跌衰竭（重点）",
  anomaly_top: "异常榜前列",
  exhaustion_top: "衰竭榜前列",
};

const SAMPLE_STATUS_LABELS = {
  TOO_SMALL: "样本不足",
  EARLY: "初期",
  USABLE: "可用",
  STABLE: "稳定",
};

const QUALITY_STATUS_LABELS = {
  DATA_OK: "数据正常",
  WARMING_UP: "新上市",
  RANK_INCOMPLETE: "百分位缺失",
  FUNDING_INCOMPLETE: "费率缺失",
  STALE_DATA: "数据过旧",
  QUARANTINED: "已隔离",
};

// ============================================================================
// 全局状态
// ============================================================================
let latest = null;
let lastRenderedAsOf = null;
let scanning = false;
let drawerOpenSymbol = null;
let currentRoute = "overview";

// ============================================================================
// 工具函数
// ============================================================================
function num(v, d=2) { return v == null ? '<span class="muted">—</span>' : (+v).toFixed(d); }
function num4(v) { return num(v, 4); }
function signed(v) {
  if (v == null) return '<span class="muted">—</span>';
  const cls = v > 0 ? "pos" : (v < 0 ? "neg" : "");
  return `<span class="${cls}">${v >= 0 ? '+' : ''}${(+v).toFixed(2)}</span>`;
}
function signedPct(v) {
  if (v == null) return '<span class="muted">—</span>';
  const cls = v > 0 ? "pos" : (v < 0 ? "neg" : "");
  return `<span class="${cls}">${v >= 0 ? '+' : ''}${(+v).toFixed(2)}%</span>`;
}
function _short(v) { return v == null ? '<span class="muted">—</span>' : v; }
function _short_sym(sym) {
  return (sym || "").replace(/^(okx|binance|bybit):/, "").replace("/USDT:USDT", "");
}
function escHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",
                                                '"':"&quot;","'":"&#39;"}[c]));
}
function stateChip(st) {
  if (!st) return '<span class="muted">—</span>';
  const label = STATE_LABELS[st] || st;
  return `<span class="chip sd-${st}" title="${st}">${label}</span>`;
}
function watchChip(st) {
  if (!st) return "";
  const label = WATCH_STATUS_LABELS[st] || st;
  return ` <span class="chip ws-${st}" title="${st}">${label}</span>`;
}
function qualityChip(st) {
  // 仅给非 DATA_OK 状态加 chip，避免噪声
  if (!st || st === "DATA_OK") return "";
  const label = QUALITY_STATUS_LABELS[st] || st;
  return ` <span class="chip dq-${st}" title="${st}">${label}</span>`;
}
function fmtTime(ts_ms) {
  if (!ts_ms) return "—";
  const d = new Date(ts_ms);
  return d.toISOString().slice(0, 19).replace("T", " ") + "Z";
}
function fmtTimeShort(ts_ms) {
  if (!ts_ms) return "—";
  const d = new Date(ts_ms);
  return d.toISOString().slice(5, 16).replace("T", " ");
}
function authHeaders() {
  const k = localStorage.getItem("fx_api_key");
  return k ? { "X-API-Key": k } : {};
}

// ============================================================================
// Hash router
// ============================================================================
const ROUTES = ["overview", "boards", "symbols", "watchlist", "validation", "system"];

function routeTo(route) {
  if (!ROUTES.includes(route)) route = "overview";
  currentRoute = route;
  document.querySelectorAll(".page").forEach(p => p.classList.remove("show"));
  const el = document.getElementById(`page-${route}`);
  if (el) el.classList.add("show");
  document.querySelectorAll(".sidebar a").forEach(a => {
    a.classList.toggle("active", a.dataset.route === route);
  });
  // 触发该页加载
  if (route === "overview") renderOverview();
  if (route === "boards") loadBoards();
  if (route === "symbols") renderSymbolsVirtual();
  if (route === "watchlist") loadWatchlist();
  if (route === "validation") loadValidation();
  if (route === "system") loadSystem();
}

function handleHash() {
  const h = (window.location.hash || "#/overview").replace("#/", "");
  routeTo(h);
}
window.addEventListener("hashchange", handleHash);

// 全币表虚拟滚动（只渲染可视区域的 50 行，其余在滚动时补）
const VIRTUAL_ROWS = 50;       // 每屏可见行数
const VIRTUAL_ROW_HEIGHT = 26; // px
let _filteredRows = [];        // 当前过滤后的数据
let _virtualScrollTop = 0;

function renderSymbolsVirtual() {
  const visibleCols = getVisibleCols();
  const tbody = document.getElementById("sym-body");
  if (!latest || !latest.metrics) {
    tbody.innerHTML = '<tr><td colspan="18" class="muted" style="text-align:center">加载中…</td></tr>';
    return;
  }
  populateStateFilter();
  renderSymbolsHead();
  let rs = symbolsRows();

  const text = document.getElementById("sym-filter").value.trim().toUpperCase();
  const stf = document.getElementById("state-filter").value;
  const wsf = document.getElementById("watch-filter").value;

  if (text) rs = rs.filter(r => r.symbol.toUpperCase().includes(text));
  if (stf) rs = rs.filter(r => r.final_state === stf);
  if (wsf === "any") rs = rs.filter(r => r.watchlist_status);
  else if (wsf === "unmarked") rs = rs.filter(r => !r.watchlist_status);
  else if (wsf) rs = rs.filter(r => r.watchlist_status === wsf);

  const col = visibleCols.find(c => c.key === symSortKey);
  if (col) {
    rs.sort((a, b) => {
      const va = col.get(a), vb = col.get(b);
      if (va == null && vb == null) return 0;
      if (va == null) return 1;  if (vb == null) return -1;
      if (col.sort) return symSortDesc ? col.sort(vb, va) : col.sort(va, vb);
      return symSortDesc ? (vb - va) : (va - vb);
    });
  }

  _filteredRows = rs;
  document.getElementById("sym-count").textContent = rs.length;
  document.getElementById("sym-total").textContent = Object.keys(latest.metrics || {}).length;

  const wrap = tbody.parentElement.closest('.tbl-wrap') || tbody.parentElement;
  const outerHeight = Math.min(rs.length * VIRTUAL_ROW_HEIGHT, window.innerHeight * 0.65);
  tbody.style.display = "block";
  tbody.style.height = outerHeight + "px";
  tbody.style.overflowY = "auto";
  tbody.style.position = "relative";

  applyVirtualSlice(tbody, 0, visibleCols);
  tbody.onscroll = () => applyVirtualSlice(tbody, tbody.scrollTop, visibleCols);

  window.__scanLatestLoaded = true;
}

function applyVirtualSlice(tbody, scrollTop, cols) {
  cols = cols || getVisibleCols();
  const rs = _filteredRows;
  const totalH = rs.length * VIRTUAL_ROW_HEIGHT;
  const startIdx = Math.max(0, Math.floor(scrollTop / VIRTUAL_ROW_HEIGHT) - 5);
  const endIdx = Math.min(rs.length, startIdx + VIRTUAL_ROWS + 10);
  let html = `<tr style="display:block;height:${startIdx * VIRTUAL_ROW_HEIGHT}px"></tr>`;
  for (let i = startIdx; i < endIdx; i++) {
    const r = rs[i];
    const tdHtml = cols.map((c, ci) => {
      const sticky = ci < 2 && (c.key === "symbol" || c.key === "state") ? ' class="sticky-col"' : '';
      return `<td style="display:table-cell;padding:2px 8px"${sticky}>${c.fmt(c.get(r))}</td>`;
    }).join("");
    const ign = r.watchlist_status === "IGNORED" ? " row-ignored" : "";
    html += `<tr class="row-clickable${ign}" data-symbol="${escHtml(r.key)}" style="display:table-row;height:${VIRTUAL_ROW_HEIGHT}px" onclick="openDrawer('${escHtml(r.key)}')">${tdHtml}</tr>`;
  }
  html += `<tr style="display:block;height:${Math.max(0, totalH - endIdx * VIRTUAL_ROW_HEIGHT)}px"></tr>`;
  tbody.innerHTML = html;
}

// ============================================================================
// 顶部状态栏 / 时钟
// ============================================================================
function tick() {
  document.getElementById("tb-clock").textContent =
    new Date().toISOString().slice(11, 19) + "Z";
}
function updateTopbar(sys) {
  document.getElementById("tb-scan").textContent =
    sys.last_scan_at_ms ? fmtTime(sys.last_scan_at_ms) : "—";
  const d = sys.discord || {};
  const tbd = document.getElementById("tb-discord");
  if (!d.configured) {
    tbd.textContent = "未配置";
    tbd.className = "v muted";
  } else {
    tbd.textContent = `今日 ${d.alerts_today || 0} 条`;
    tbd.className = "v";
  }
  document.getElementById("tb-backfill").textContent =
    sys.last_backfill_at_ms ? fmtTime(sys.last_backfill_at_ms) : "未启动";
}

// /api/scan/latest 数据拉取 + localStorage 首屏快照
const LS_SCAN_KEY = "fx_scan_latest";

function loadFromCache() {
  try {
    const raw = localStorage.getItem(LS_SCAN_KEY);
    if (raw) {
      const cached = JSON.parse(raw);
      if (cached && cached.metrics && cached.as_of) {
        return cached;
      }
    }
  } catch {}
  return null;
}

function saveToCache(data) {
  try {
    localStorage.setItem(LS_SCAN_KEY, JSON.stringify(data));
  } catch {}  // localStorage 满则静默失败，不影响主流程
}

async function loadLatest() {
  try {
    const r = await fetch("/api/scan/latest");
    const data = await r.json();
    if (data && data.metrics) {
      saveToCache(data);
      // 更新顶栏「上次扫描」时间（从 latest.as_of 直接取，不依赖 system/status）
      if (data.as_of) {
        const tb = document.getElementById("tb-scan");
        if (tb) tb.textContent = fmtTime(data.as_of);
      }
      if (data.as_of !== lastRenderedAsOf) {
        lastRenderedAsOf = data.as_of;
        latest = data;
        if (currentRoute === "overview") renderOverview();
        if (currentRoute === "symbols") renderSymbolsVirtual();
      }
      return;
    }
    latest = data;
  } catch (e) {
    console.warn("loadLatest 失败", e);
  }
}

async function doScan() {
  if (scanning) return;
  scanning = true;
  const btn = document.getElementById("scan-btn");
  btn.disabled = true;
  const original = btn.textContent;
  btn.textContent = "扫描中…";
  try {
    const r = await fetch("/api/rescan", { method: "POST", headers: authHeaders() });
    if (r.status === 503) {
      alert("写端点已禁用：服务端未配置 FX_API_KEY。请联系运维。");
      return;
    }
    if (r.status === 401) {
      const k = prompt("此服务需要 API key（FX_API_KEY）：");
      if (k) { localStorage.setItem("fx_api_key", k); }
      return;
    }
    if (!r.ok) throw new Error("HTTP " + r.status);
    await loadLatest();
    await loadSystemQuiet();
  } catch (e) {
    alert("扫描失败：" + e);
  } finally {
    scanning = false;
    btn.disabled = false;
    btn.textContent = original;
  }
}

// ============================================================================
// Overview 总览
// ============================================================================
function renderOverview() {
  if (!latest) return;
  const counts = latest.state_counts || {};
  const total = Object.values(counts).reduce((a,b) => a+b, 0);
  const anomalyHi = (counts.PANIC_DOWN || 0) + (counts.BLOWOFF_UP || 0)
                  + (counts.CHAOS_NO_TRADE || 0);
  const exhaustion = (counts.UP_EXHAUSTION || 0) + (counts.DOWN_EXHAUSTION || 0);
  const impulse = (counts.UP_IMPULSE_EXPANSION || 0) + (counts.DOWN_IMPULSE_EXPANSION || 0);
  const compression = counts.LOW_VOL_COMPRESSION || 0;
  const insufficient = counts.INSUFFICIENT_DATA || 0;

  const sg = document.getElementById("ov-stats");
  sg.innerHTML = `
    <div class="stat-card">
      <div class="label">扫描覆盖币种</div>
      <div class="value ok">${total}</div>
      <div class="sub">最近一轮 scan_snapshot</div>
    </div>
    <div class="stat-card">
      <div class="label">异常 / 极端</div>
      <div class="value ${anomalyHi > 0 ? 'err' : ''}">${anomalyHi}</div>
      <div class="sub">恐慌下跌 + 暴拉过热 + 混乱观望</div>
    </div>
    <div class="stat-card">
      <div class="label">衰竭候选</div>
      <div class="value ${exhaustion > 0 ? 'warn' : ''}">${exhaustion}</div>
      <div class="sub">上涨衰竭 + 下跌衰竭</div>
    </div>
    <div class="stat-card">
      <div class="label">冲击进行中</div>
      <div class="value ok">${impulse}</div>
      <div class="sub">上行冲击 + 下行冲击</div>
    </div>
    <div class="stat-card">
      <div class="label">压缩蓄势</div>
      <div class="value ok">${compression}</div>
      <div class="sub">低波压缩</div>
    </div>
    <div class="stat-card">
      <div class="label">数据不足</div>
      <div class="value muted">${insufficient}</div>
      <div class="sub">新上市 / 历史不够 / 字段缺失</div>
    </div>`;

  // 分布条 + 图例
  const bar = document.getElementById("ov-bar");
  const legend = document.getElementById("ov-legend");
  bar.innerHTML = "";
  legend.innerHTML = "";
  if (total > 0) {
    for (const st of STATE_ORDER) {
      const n = counts[st] || 0;
      if (n === 0) continue;
      const pct = (n / total) * 100;
      const seg = document.createElement("div");
      seg.className = `sd-${st}`;
      seg.style.width = pct + "%";
      seg.style.background = "rgba(255,255,255,0.04)";
      seg.title = `${STATE_LABELS[st]}: ${n}`;
      seg.textContent = pct > 6 ? n : "";
      bar.appendChild(seg);

      const li = document.createElement("div");
      li.className = "item " + `sd-${st}`;
      li.innerHTML = `<span class="dot"></span><span>${STATE_LABELS[st]} ${n}</span>`;
      legend.appendChild(li);
    }
  } else {
    bar.innerHTML = '<div class="muted" style="padding:0 6px">暂无数据</div>';
  }
}

// ============================================================================
// Boards 市场榜单
// ============================================================================
function renderBoardRow(r) {
  const dir = r.direction ? ` <span class="${r.direction === 'up' ? 'pos' : 'neg'}">[${r.direction === 'up' ? '↑' : '↓'}]</span>` : "";
  const symShort = _short_sym(r.symbol);
  const rowCls = r.watchlist_status === "IGNORED" ? "row-clickable row-ignored" : "row-clickable";
  return `<tr class="${rowCls}" data-symbol="${escHtml(r.symbol)}">
    <td>${symShort}${dir}${watchChip(r.watchlist_status)}${qualityChip(r.data_quality_status)}</td>
    <td>${num(r.price, 4)}</td>
    <td>${stateChip(r.final_state)}</td>
    <td><b>${r.score == null ? '—' : r.score.toFixed(0)}</b></td>
  </tr>`;
}

async function loadBoards() {
  try {
    const r = await fetch("/api/boards?top_n=20");
    const j = await r.json();
    const grid = document.getElementById("boards-grid");
    if (!grid.dataset.bound) {
      grid.addEventListener("click", e => {
        const tr = e.target.closest("tr[data-symbol]");
        if (tr) openDrawer(tr.dataset.symbol);
      });
      grid.dataset.bound = "1";
    }
    grid.innerHTML = "";
    for (const name of BOARD_ORDER) {
      const items = j[name] || [];
      const card = document.createElement("div");
      card.className = "board";
      const rows = items.length
        ? items.map(renderBoardRow).join("")
        : '<tr><td colspan="4" class="muted" style="text-align:center;padding:10px">暂无候选</td></tr>';
      card.innerHTML = `
        <div class="bh">
          <span class="name">${BOARD_LABELS[name]}</span>
          <span class="ub">辅助分析 · n=${items.length}</span>
        </div>
        <div class="bnote">辅助分析榜单，仅供市场观察</div>
        <div class="tbl-wrap">
          <table>
            <thead><tr>
              <th>符号</th><th>价格</th><th>最终状态</th><th>分数</th>
            </tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>`;
      grid.append(card);
    }
  } catch (e) {
    document.getElementById("boards-grid").innerHTML =
      `<div class="empty">加载失败：${escHtml(String(e))}</div>`;
  }
}

// ============================================================================
// Symbols 全币表
// ============================================================================
const SYM_COLS = [
  {key: "symbol", label: "符号", get: r => r.symbol, fmt: v => _short_sym(v),
   sort: (a, b) => a.localeCompare(b)},
  {key: "state", label: "最终状态", get: r => r.final_state, fmt: stateChip,
   sort: (a, b) => a.localeCompare(b)},
  {key: "watch", label: "观察标记", get: r => r.watchlist_status,
   fmt: v => v ? `<span class="chip ws-${v}">${WATCH_STATUS_LABELS[v]}</span>` : '<span class="muted">—</span>',
   sort: (a, b) => (a || "").localeCompare(b || "")},
  {key: "p1d", label: "1d 价格", get: r => r.p["1d"]?.close, fmt: num4},
  {key: "chg_1h", label: "1h 涨跌", get: r => r.p["1h"]?.change_pct, fmt: signedPct},
  {key: "chg_4h", label: "4h 涨跌", get: r => r.p["4h"]?.change_pct, fmt: signedPct},
  {key: "chg_1d", label: "1d 涨跌", get: r => r.p["1d"]?.change_pct, fmt: signedPct},
  {key: "atr_4h", label: "4h ATR%", get: r => r.p["4h"]?.atr_pct, fmt: num},
  {key: "atr_1d", label: "1d ATR%", get: r => r.p["1d"]?.atr_pct, fmt: num},
  {key: "pctB_1d", label: "1d %B", get: r => r.p["1d"]?.pctB, fmt: v => num(v, 3)},
  {key: "bw_r_1d", label: "1d 带宽位", get: r => r.p["1d"]?.bandwidth_pct_rank, fmt: v => num(v, 0)},
  {key: "mad21", label: "MAD21%", get: r => r.mad21_pct, fmt: signedPct},
  {key: "mad21_r", label: "MAD21位", get: r => r.mad21_pct_rank, fmt: v => num(v, 0)},
  {key: "fr", label: "资金费率%", get: r => r.funding_rate == null ? null : r.funding_rate * 100, fmt: signedPct},
  {key: "anom", label: "异常分", get: r => r.scores?.anomaly_score, fmt: v => num(v, 0)},
  {key: "imp", label: "冲击分", get: r => r.scores?.impulse_score, fmt: v => num(v, 0)},
  {key: "comp", label: "压缩分", get: r => r.scores?.compression_score, fmt: v => num(v, 0)},
  {key: "up_ex", label: "上涨衰竭分", get: r => r.scores?.up_exhaustion_score, fmt: v => num(v, 0)},
  {key: "dn_ex", label: "下跌衰竭分", get: r => r.scores?.down_exhaustion_score, fmt: v => num(v, 0)},
];

// ── 全币表栏位自定义 ──
const LS_COLS_KEY = "fx_sym_cols";
const DEFAULT_COLS = ["symbol", "state", "watch", "p1d", "chg_1h", "chg_4h", "chg_1d", "anom", "imp", "fr"];
let _visibleCols = new Set(loadColPref());

function loadColPref() {
  try {
    const raw = localStorage.getItem(LS_COLS_KEY);
    if (raw) return JSON.parse(raw);
  } catch {}
  return DEFAULT_COLS;
}

function saveColPref(keys) {
  try { localStorage.setItem(LS_COLS_KEY, JSON.stringify(keys)); } catch {}
}

function getVisibleCols() {
  return SYM_COLS.filter(c => _visibleCols.has(c.key));
}

function toggleColsPanel() {
  const panel = document.getElementById("sym-cols-panel");
  if (panel.style.display !== "block") {
    panel.innerHTML = SYM_COLS.map(c => {
      const checked = _visibleCols.has(c.key) ? "checked" : "";
      return `<label style="display:block;white-space:nowrap;font-size:10px;padding:1px 0;cursor:pointer">
        <input type="checkbox" data-col="${c.key}" ${checked} onchange="toggleCol('${c.key}')"> ${c.label}
      </label>`;
    }).join("");
    panel.style.display = "block";
  } else {
    panel.style.display = "none";
  }
}

function toggleCol(key) {
  if (_visibleCols.has(key)) _visibleCols.delete(key);
  else _visibleCols.add(key);
  saveColPref([..._visibleCols]);
  renderSymbolsVirtual();
}
const LS_SORT_KEY = "fx_sym_sort";
let symSortKey = localStorage.getItem(LS_SORT_KEY + "_key") || "anom";
let symSortDesc = localStorage.getItem(LS_SORT_KEY + "_desc") !== "false";

function saveSortPref() {
  try {
    localStorage.setItem(LS_SORT_KEY + "_key", symSortKey);
    localStorage.setItem(LS_SORT_KEY + "_desc", String(symSortDesc));
  } catch {}
}

function symbolsRows() {
  if (!latest || !latest.metrics) return [];
  const composites = latest.composites || {};
  return Object.entries(latest.metrics).map(([k, m]) => {
    const c = composites[k] || {};
    return {
      key: k,
      symbol: (m.exchange ? m.exchange + ":" : "") + m.symbol,
      final_state: c.final_state || "INSUFFICIENT_DATA",
      p: m.periods || {},
      mad21_pct: m.mad21_pct,
      mad21_pct_rank: m.mad21_pct_rank,
      funding_rate: m.funding_rate,
      scores: c.scores || null,
      watchlist_status: m.watchlist_status || null,  // 后端直接带
    };
  });
}

function populateStateFilter() {
  const sel = document.getElementById("state-filter");
  if (sel.options.length > 1) return;
  for (const st of STATE_ORDER) {
    const o = document.createElement("option");
    o.value = st; o.textContent = STATE_LABELS[st];
    sel.appendChild(o);
  }
  sel.onchange = renderSymbolsVirtual;
  document.getElementById("watch-filter").onchange = renderSymbolsVirtual;
  document.getElementById("sym-filter").oninput = renderSymbolsVirtual;
}

function renderSymbolsHead() {
  const tr = document.getElementById("sym-head");
  tr.innerHTML = "";
  const cols = getVisibleCols();
  for (let i = 0; i < cols.length; i++) {
    const c = cols[i];
    const th = document.createElement("th");
    th.textContent = c.label;
    // 前兩列（symbol + 最終状态）固定
    if (i < 2 && (c.key === "symbol" || c.key === "state")) th.classList.add("sticky-col");
    if (c.key === symSortKey) { th.classList.add("sorted"); if (!symSortDesc) th.classList.add("asc"); }
    th.onclick = () => {
      if (symSortKey === c.key) symSortDesc = !symSortDesc;
      else { symSortKey = c.key; symSortDesc = true; }
      saveSortPref();
      renderSymbolsVirtual();
    };
    tr.append(th);
  }
}

function renderSymbols() {
  if (!latest) return;
  populateStateFilter();
  renderSymbolsHead();
  let rs = symbolsRows();
  // 填充 watchlist
  for (const r of rs) r.watchlist_status = _watchlistCache[r.symbol] || null;

  const text = document.getElementById("sym-filter").value.trim().toUpperCase();
  const stf = document.getElementById("state-filter").value;
  const wsf = document.getElementById("watch-filter").value;

  if (text) rs = rs.filter(r => r.symbol.toUpperCase().includes(text));
  if (stf) rs = rs.filter(r => r.final_state === stf);
  if (wsf === "any") rs = rs.filter(r => r.watchlist_status);
  else if (wsf === "unmarked") rs = rs.filter(r => !r.watchlist_status);
  else if (wsf) rs = rs.filter(r => r.watchlist_status === wsf);

  const col = SYM_COLS.find(c => c.key === symSortKey);
  if (col) {
    rs.sort((a, b) => {
      const va = col.get(a), vb = col.get(b);
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      if (col.sort) return symSortDesc ? col.sort(vb, va) : col.sort(va, vb);
      return symSortDesc ? (vb - va) : (va - vb);
    });
  }
  document.getElementById("sym-count").textContent = rs.length;
  document.getElementById("sym-total").textContent = Object.keys(latest.metrics || {}).length;
  const tbody = document.getElementById("sym-body");
  tbody.innerHTML = "";
}

// ============================================================================
// Watchlist 观察列表
// ============================================================================
async function loadWatchlist() {
  document.getElementById("wl-group").onchange = loadWatchlist;
  const group = document.getElementById("wl-group").value;
  const root = document.getElementById("wl-list");
  root.innerHTML = '<p class="muted">读取中…</p>';
  try {
    const r = await fetch("/api/watchlist" + (group ? `?status=${group}` : ""));
    const j = await r.json();
    const items = j.items || [];
    document.getElementById("wl-count").textContent = items.length;
    if (!items.length) {
      root.innerHTML = '<div class="empty">暂无观察标记。点击全币表或榜单中的币种，在抽屉里加观察备注。</div>';
      return;
    }
    root.innerHTML = "";
    for (const it of items) {
      const card = document.createElement("div");
      card.className = "card row-clickable";
      card.dataset.symbol = it.symbol;
      card.onclick = () => openDrawer(it.symbol);
      card.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
          <div><b>${_short_sym(it.symbol)}</b> <span class="muted" style="font-size:11px">${escHtml(it.symbol)}</span></div>
          <span class="chip ws-${it.status}">${WATCH_STATUS_LABELS[it.status] || it.status}</span>
        </div>
        <div style="font-size:12px;white-space:pre-wrap;margin-bottom:6px">${escHtml(it.note || "（无备注）")}</div>
        <div class="muted" style="font-size:10px">更新时间：${fmtTime(it.updated_at)}</div>`;
      root.appendChild(card);
    }
  } catch (e) {
    root.innerHTML = `<div class="empty">📡 数据加载出錯（可能 API 正在忙，請稍後重試）<br><button class="btn-link" onclick="location.reload()">⇢ 刷新</button></div>`;
  }
}

// ============================================================================
// Validation 验证统计
// ============================================================================
function sampleChip(status) {
  if (!status) return '<span class="muted">—</span>';
  const label = SAMPLE_STATUS_LABELS[status] || status;
  const cls = status === "STABLE" ? "pos"
            : status === "USABLE" ? "warn" : "muted";
  return `<span class="chip ${cls}">${label}</span>`;
}

async function loadValidation() {
  try {
    const r = await fetch("/api/state/validation");
    const j = await r.json();
    const rows = j.summary || [];
    const tb = document.getElementById("val-body");
    tb.innerHTML = "";
    const status = document.getElementById("val-status");
    if (!rows.length) {
      status.textContent = "尚无 outcome 数据（首次扫描后 26h 才能验证）";
      return;
    }
    status.textContent = "共 " + rows.reduce((a, r) => a + (r.cnt || 0), 0) + " 条 outcome";
    for (const r of rows) {
      const tr = document.createElement("tr");
      const reliable = r.sample_status === "USABLE" || r.sample_status === "STABLE";
      const hr = r.hit_rate;
      const hrHtml = hr == null ? '<span class="muted">—</span>'
        : (reliable && hr >= 0.55 ? `<span class="pos">${(hr*100).toFixed(0)}%</span>`
                                   : `<span class="muted">${(hr*100).toFixed(0)}%</span>`);
      tr.innerHTML = `
        <td>${stateChip(r.final_state)}</td>
        <td>${r.cnt}</td>
        <td>${sampleChip(r.sample_status)}</td>
        <td>${hrHtml}</td>
        <td>${signedPct(r.avg_return_24h)}</td>
        <td>${num(r.avg_amp_24h, 2)}%</td>
        <td>${signedPct(r.avg_max_up_24h)}</td>
        <td>${signedPct(r.avg_max_down_24h)}</td>
        <td><span class="muted" style="font-size:10px">${r.state_version}<br>${r.outcome_version}</span></td>`;
      tb.append(tr);
    }
  } catch (e) {
    document.getElementById("val-status").textContent = "加载失败：" + e;
  }
}

async function runValidation() {
  const s = document.getElementById("val-status");
  s.textContent = "回填中（按需拉未来 1h K 线）…";
  try {
    const r = await fetch("/api/state/run-validation", { method: "POST", headers: authHeaders() });
    if (r.status === 401) {
      const k = prompt("此服务需要 API key（FX_API_KEY）：");
      if (k) { localStorage.setItem("fx_api_key", k); s.textContent = "已存 key，请重试"; return; }
      throw new Error("API key 无效");
    }
    if (!r.ok) throw new Error("HTTP " + r.status);
    const j = await r.json();
    s.textContent = `待回填 ${j.pending} / 写入 ${j.written} / 数据不足 ${j.skipped_insufficient_future} / 错误 ${j.errors}`;
    await loadValidation();
  } catch (e) {
    s.textContent = "失败：" + e;
  }
}

// ============================================================================
// System 系统状态
// ============================================================================
async function loadSystemQuiet() {
  // 立刻刷新顶栏假数据（显示读取中）
  const tbScan = document.getElementById("tb-scan");
  const tbDiscord = document.getElementById("tb-discord");
  const tbBackfill = document.getElementById("tb-backfill");
  if (tbScan && tbScan.textContent === "—") {
    tbScan.textContent = "读取中…"; tbScan.className = "v muted";
  }
  try {
    const r = await fetch("/api/system/status");
    const j = await r.json();
    updateTopbar(j);
    return j;
  } catch { return null; }
}

const JOB_LABELS = {
  scan: "扫描任务",
  backfill: "outcome 回填",
  discord: "Discord 推送",
  validate: "outcome 回填",
};

const HB_STATUS_LABELS = {
  ok: "正常",
  error: "失败",
  running: "运行中",
};

const QUALITY_LABELS = {
  snapshot_freshness: "最新扫描时间",
  stale_klines: "snapshot K 线",
  insufficient_data: "数据不足比例",
  funding_missing: "资金费率缺失",
  rank_missing: "百分位缺失",
};

function hbCard(hb) {
  if (!hb) return '<span class="muted">—</span>';
  const status = hb.last_status || "—";
  const cls = status === "ok" ? "pos"
            : status === "error" ? "neg" : "warn-text";
  const label = HB_STATUS_LABELS[status] || status;
  const start = hb.last_started_at ? fmtTimeShort(hb.last_started_at) : "—";
  const finish = hb.last_finished_at ? fmtTimeShort(hb.last_finished_at) : "—";
  const err = hb.last_error
    ? `<div class="muted" style="font-size:10px;color:var(--err);margin-top:4px">${escHtml(hb.last_error)}</div>`
    : "";
  return `<span class="${cls}">${label}</span>
    <div class="muted" style="font-size:10px">开始 ${start} · 结束 ${finish}</div>${err}`;
}

function qualityRow(key, check) {
  const label = QUALITY_LABELS[key] || key;
  const ok = check.ok;
  const cls = ok ? "pos" : "neg";
  const okLabel = ok ? "正常" : "异常";
  let detail = "";
  if (check.age_minutes != null) {
    detail = `${check.age_minutes} 分钟前（阈值 ${check.threshold_minutes || '—'} 分钟）`;
  } else if (check.ratio != null) {
    detail = `${check.count || 0}/${check.total || 0}（${(check.ratio * 100).toFixed(1)}%，阈值 ${(check.threshold * 100).toFixed(0)}%）`;
  } else if (check.reason) {
    detail = check.reason;
  }
  return `<div class="board-row">
    <span class="nm">${label}</span>
    <span class="rk"><span class="${cls}">${okLabel}</span>
      <span class="muted" style="font-size:10px">${escHtml(detail)}</span></span>
  </div>`;
}

async function loadSystem() {
  const root = document.getElementById("sys-content");
  root.innerHTML = '<p class="muted">读取中…</p>';
  const s = await loadSystemQuiet();
  if (!s) {
    root.innerHTML = '<div class="empty">系统状态读取失败</div>';
    return;
  }
  const dc = s.discord || {};
  const jobs = s.scheduler_jobs || [];
  const pushes = s.recent_pushes || [];
  const hbs = {};
  for (const hb of (s.heartbeats || [])) hbs[hb.job_name] = hb;
  const quality = (s.data_quality && s.data_quality.checks) || {};
  const qualityOk = s.data_quality && s.data_quality.ok;
  const errors = s.recent_errors || [];

  const jobsHtml = jobs.map(j => `<div class="board-row">
    <span class="nm">${escHtml(j.id)} <span class="muted">${escHtml(j.description || "")}</span></span>
    <span class="rk">${escHtml(j.schedule)}</span></div>`).join("");

  const pushesRows = pushes.length ? pushes.map(p => `<tr class="row-clickable" data-symbol="${escHtml(p.symbol)}">
    <td>${fmtTimeShort(p.sent_at_ms)}</td>
    <td>${_short_sym(p.symbol)}</td>
    <td>${escHtml(ALERT_TYPE_LABELS[p.alert_type] || p.alert_type)}</td>
  </tr>`).join("") : '<tr><td colspan="3" class="muted" style="text-align:center;padding:10px">暂无推送记录</td></tr>';

  const errorsRows = errors.length ? errors.map(e => `<tr>
    <td>${fmtTimeShort(e.created_at)}</td>
    <td>${escHtml(e.event_type)}</td>
    <td><span class="neg">${escHtml(e.message)}</span></td>
  </tr>`).join("") : '<tr><td colspan="3" class="muted" style="text-align:center;padding:10px">暂无错误记录</td></tr>';

  root.innerHTML = `
    <div class="summary-grid">
      <div class="stat-card">
        <div class="label">最近扫描</div>
        <div class="value ok" style="font-size:14px">${fmtTime(s.last_scan_at_ms)}</div>
        <div class="sub">scan_snapshot 表</div>
      </div>
      <div class="stat-card">
        <div class="label">最近回填</div>
        <div class="value" style="font-size:14px">${s.last_backfill_at_ms ? fmtTime(s.last_backfill_at_ms) : '<span class="muted">未启动</span>'}</div>
        <div class="sub">state_outcome 表</div>
      </div>
      <div class="stat-card">
        <div class="label">Discord 状态</div>
        <div class="value ${dc.configured ? 'ok' : 'muted'}" style="font-size:14px">${dc.configured ? '已配置' : '未配置'}</div>
        <div class="sub">${dc.configured ? `今日 ${dc.alerts_today || 0} 条推送 · 冷却 ${dc.cooldown_minutes} 分钟 · 前 ${dc.top_n}` : '设置 DISCORD_WEBHOOK_URL 启用'}</div>
      </div>
      <div class="stat-card">
        <div class="label">数据质量</div>
        <div class="value ${qualityOk ? 'ok' : 'warn'}" style="font-size:14px">${qualityOk ? '正常' : '需关注'}</div>
        <div class="sub">共 ${Object.keys(quality).length} 项检查</div>
      </div>
    </div>

    <div class="card">
      <h3>任务心跳</h3>
      <div class="board-row">
        <span class="nm">scanner 扫描</span><span class="rk">${hbCard(hbs.scan)}</span>
      </div>
      <div class="board-row">
        <span class="nm">backfill 回填</span><span class="rk">${hbCard(hbs.backfill)}</span>
      </div>
      <div class="board-row">
        <span class="nm">discord 推送</span><span class="rk">${hbCard(hbs.discord)}</span>
      </div>
    </div>

    <div class="card">
      <h3>数据质量摘要</h3>
      ${Object.entries(quality).map(([k, v]) => qualityRow(k, v)).join("")}
    </div>

    <div class="card">
      <h3>定时任务</h3>
      ${jobsHtml || '<div class="muted">未启动</div>'}
    </div>

    <div class="card">
      <h3>最近错误（最多 10 条）</h3>
      <div class="tbl-wrap">
        <table>
          <thead><tr><th>时间</th><th>事件类型</th><th>消息</th></tr></thead>
          <tbody>${errorsRows}</tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <h3>最近推送（最多 20 条）</h3>
      <div class="tbl-wrap">
        <table>
          <thead><tr><th>时间</th><th>符号</th><th>类型</th></tr></thead>
          <tbody id="sys-pushes">${pushesRows}</tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <h3>数据异常币种</h3>
      <div id="sys-quality"><p class="muted">读取中…</p></div>
    </div>

    <div class="card">
      <h3>API 状态</h3>
      <div class="muted">/api/scan/latest, /api/boards, /api/symbol-detail, /api/watchlist, /api/state/validation, /api/system/status, /api/system/quality</div>
    </div>`;

  document.getElementById("sys-pushes").addEventListener("click", e => {
    const tr = e.target.closest("tr[data-symbol]");
    if (tr) openDrawer(tr.dataset.symbol);
  });

  // 异步填充数据异常币种表
  loadQualityIssues();
}

async function loadQualityIssues() {
  try {
    const r = await fetch("/api/system/quality?limit=100");
    const j = await r.json();
    const items = j.items || [];
    const root = document.getElementById("sys-quality");
    if (!items.length) {
      root.innerHTML = '<div class="muted">全部 symbol 数据正常</div>';
      return;
    }
    const rows = items.map(it => {
      const missing = (it.missing_fields || []).slice(0, 3).join(", ");
      const moreCnt = Math.max(0, (it.missing_fields || []).length - 3);
      const missText = missing + (moreCnt > 0 ? ` (+${moreCnt})` : '');
      return `<tr class="row-clickable" data-symbol="${escHtml(it.symbol)}">
        <td>${_short_sym(it.symbol)}</td>
        <td><span class="chip dq-${it.status}">${QUALITY_STATUS_LABELS[it.status] || it.status}</span></td>
        <td class="muted" style="font-size:11px">${escHtml(it.reason || '—')}</td>
        <td class="muted" style="font-size:10px">${escHtml(missText)}</td>
        <td class="muted" style="font-size:10px">${fmtTimeShort(it.updated_at)}</td>
      </tr>`;
    }).join("");
    root.innerHTML = `
      <div class="muted" style="font-size:11px;margin-bottom:6px">
        共 ${items.length} 个 symbol 数据状态异常。STALE_DATA / QUARANTINED / RANK_INCOMPLETE 不会进入榜单和 Discord 推送。
      </div>
      <div class="tbl-wrap">
        <table>
          <thead><tr>
            <th>符号</th><th>状态</th><th>原因</th><th>缺失字段</th><th>更新时间</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
    root.querySelectorAll("tr[data-symbol]").forEach(tr => {
      tr.onclick = () => openDrawer(tr.dataset.symbol);
    });
  } catch (e) {
    document.getElementById("sys-quality").innerHTML =
      `<div class="empty">加载失败：${escHtml(String(e))}</div>`;
  }
}

// ============================================================================
// Drilldown 抽屉（中文化区块）
// ============================================================================
function openDrawer(symbolKey) {
  drawerOpenSymbol = symbolKey;
  document.getElementById("drawer").classList.add("show");
  document.getElementById("drawer-overlay").classList.add("show");
  document.getElementById("drawer-symbol").textContent = _short_sym(symbolKey) + " ";
  document.getElementById("drawer-symbol").title = symbolKey;
  document.getElementById("drawer-state").innerHTML = "";
  document.getElementById("drawer-body").innerHTML = '<p class="muted">读取中…</p>';
  fetch(`/api/symbol-detail?symbol=${encodeURIComponent(symbolKey)}&history_hours=72`)
    .then(r => r.status === 404 ? null : r.json())
    .then(d => {
      if (!d) {
        document.getElementById("drawer-body").innerHTML =
          '<p class="muted">该币种暂无 snapshot 历史。</p>';
        return;
      }
      renderDrawer(d);
    })
    .catch(e => {
      document.getElementById("drawer-body").innerHTML =
        `<p class="empty">加载失败：${escHtml(String(e))}</p>`;
    });
}

function navDrawer(dir) {
  // 从 _filteredRows（当前过滤后的全币表列表）中找当前 symbol 的相邻项
  if (!_filteredRows.length || !drawerOpenSymbol) return;
  const idx = _filteredRows.findIndex(r => r.key === drawerOpenSymbol);
  if (idx === -1) return;
  const next = idx + dir;
  if (next < 0 || next >= _filteredRows.length) return;
  openDrawer(_filteredRows[next].key);
}

function closeDrawer() {
  drawerOpenSymbol = null;
  document.getElementById("drawer").classList.remove("show");
  document.getElementById("drawer-overlay").classList.remove("show");
}

document.addEventListener("keydown", e => {
  if (e.key === "Escape" && drawerOpenSymbol) closeDrawer();
  if (e.key === "ArrowLeft" && drawerOpenSymbol) navDrawer(-1);
  if (e.key === "ArrowRight" && drawerOpenSymbol) navDrawer(1);
});

function pLabel(labels, v) { return v == null ? '<span class="muted">—</span>' : (labels[v] || v); }
function periodRow(tf, ps) {
  if (!ps) return `<tr><th>${tf}</th><td colspan="4" class="muted">—</td></tr>`;
  return `<tr>
    <th>${tf}</th>
    <td>${pLabel(PERIOD_VOL_LABELS, ps.vol_state)}</td>
    <td>${pLabel(PERIOD_MOVE_LABELS, ps.move_state)}</td>
    <td>${pLabel(PERIOD_LOCATION_LABELS, ps.location_state)}</td>
    <td>${pLabel(PERIOD_ENERGY_LABELS, ps.energy_state)}</td>
  </tr>`;
}

function scoreCellHtml(label, value, threshold) {
  const v = value == null ? "—" : value.toFixed(0);
  const hi = value != null && value >= threshold ? " hi" : "";
  return `<div class="score-cell${hi}"><span class="lbl">${label}</span><span>${v}</span></div>`;
}

function renderDrawer(d) {
  const l = d.latest, ps = l.period_states, ss = l.symbol_state, sc = l.scores;
  document.getElementById("drawer-state").innerHTML =
    `<span class="chip sd-${l.final_state}">${STATE_LABELS[l.final_state] || l.final_state}</span>`;

  const headerHtml = `
    <h3>基本信息</h3>
    <div class="kv">
      <span class="k">符号</span><span>${escHtml(l.symbol)}</span>
      <span class="k">价格</span><span>${num(l.price, 6)}</span>
      <span class="k">最终状态</span><span><span class="chip sd-${l.final_state}">${STATE_LABELS[l.final_state] || l.final_state}</span></span>
      <span class="k">主周期</span><span>${l.main_tf}</span>
      <span class="k">规则版本</span><span class="muted">${l.state_version}</span>
      <span class="k">更新时间</span><span>${fmtTime(l.timestamp)}</span>
    </div>`;

  const tfsHtml = `
    <h3>三周期状态</h3>
    <table>
      <thead><tr><th>周期</th><th>波动</th><th>方向</th><th>位置</th><th>动能</th></tr></thead>
      <tbody>
        ${periodRow("1h", ps["1h"])}
        ${periodRow("4h", ps["4h"])}
        ${periodRow("1d", ps["1d"])}
      </tbody>
    </table>`;

  const scoresHtml = `
    <h3>分数面板</h3>
    <div class="scores-grid">
      ${scoreCellHtml("异常分", sc.anomaly_score, 60)}
      ${scoreCellHtml("冲击分", sc.impulse_score, 60)}
      ${scoreCellHtml("MAD 分", sc.mad_score, 60)}
      ${scoreCellHtml("压缩分", sc.compression_score, 60)}
      ${scoreCellHtml("上涨衰竭", sc.up_exhaustion_score, 70)}
      ${scoreCellHtml("下跌衰竭", sc.down_exhaustion_score, 70)}
    </div>`;

  const filterLabel = (labels, v) => v == null ? '<span class="muted">—</span>' : (labels[v] || v);
  const symStateHtml = `
    <h3>单币状态</h3>
    <div class="kv">
      <span class="k">日线位置</span><span>${filterLabel(SYM_POSITION_LABELS, ss.daily_position_state)}</span>
      <span class="k">MAD 状态</span><span>${filterLabel(SYM_MAD_LABELS, ss.mad_state)}</span>
      <span class="k">MA72 背景</span><span>${filterLabel(SYM_MAD72_LABELS, ss.mad72_context)}</span>
      <span class="k">资金费率</span><span>${filterLabel(SYM_FUNDING_LABELS, ss.funding_state)}</span>
      <span class="k">4h ATR%</span><span>${num(l.current_4h_atr_pct, 2)}</span>
    </div>`;

  const m = d.board_membership || {};
  const membershipHtml = `
    <h3>所属榜单</h3>
    ${BOARD_ORDER.map(name => {
      const v = m[name] || {};
      const rk = v.rank == null ? '<span class="rk miss">—</span>'
        : `<span class="rk">第 ${v.rank} 位 · 分数 ${v.score == null ? '—' : v.score.toFixed(0)}${v.direction ? ' [' + (v.direction === 'up' ? '↑' : '↓') + ']' : ''}</span>`;
      return `<div class="board-row"><span class="nm">${BOARD_LABELS[name]}</span>${rk}</div>`;
    }).join("")}`;

  const path = d.state_path || [];
  const pathHtml = path.length === 0
    ? '<p class="muted">暂无状态变化（首次进入此状态或未积累足够历史）</p>'
    : `<div class="path">${path.map((p, i) => {
        const label = STATE_LABELS[p.final_state] || p.final_state;
        const time = `<span class="muted" style="font-size:10px"> ${fmtTimeShort(p.timestamp)}</span>`;
        const arrow = i < path.length - 1 ? '<span class="arrow">→</span>' : '';
        return `<span class="chip sd-${p.final_state}">${label}</span>${time}${arrow}`;
      }).join("")}</div>`;
  const pathSection = `
    <h3>状态路径（最近 ${d.history_hours} 小时）</h3>
    ${pathHtml}
    <p class="muted" style="font-size:10px;margin-top:4px">共 ${d.history.length} 个 snapshot 数据点</p>`;

  // 人工观察
  const watch = d.watchlist || {};
  const cur = watch.status || "NEW";
  const note = watch.note || "";
  const statuses = ["NEW", "REVIEWED", "WATCHING", "IMPORTANT", "IGNORED"];
  const wlHtml = `
    <h3>人工观察</h3>
    <div class="wl-row" id="wl-buttons">
      ${statuses.map(s => `<button class="${s}${s === cur ? ' active' : ''}" data-status="${s}">${WATCH_STATUS_LABELS[s]}</button>`).join("")}
      <span id="wl-saved" class="wl-saved"></span>
    </div>
    <textarea id="wl-note" class="wl-note" placeholder="人工备注（例如：暴拉过热，等待 1h 回落确认）">${escHtml(note)}</textarea>
    <div class="wl-row">
      <button onclick="saveWatchlist()">保存备注</button>
      <button class="danger" onclick="deleteWatchlist()">删除标记</button>
    </div>
    <p class="muted" style="font-size:10px;margin-top:4px">已忽略：不再推送 Discord。重点关注：进入 上涨/下跌衰竭 状态时即便不在前列也推送。</p>`;

  document.getElementById("drawer-body").innerHTML =
    headerHtml + tfsHtml + scoresHtml + symStateHtml + membershipHtml + pathSection + wlHtml;

  document.querySelectorAll("#wl-buttons button[data-status]").forEach(btn => {
    btn.onclick = () => setWatchlistStatus(btn.dataset.status);
  });
}

async function setWatchlistStatus(status) {
  if (!drawerOpenSymbol) return;
  const note = document.getElementById("wl-note").value;
  await putWatchlist(status, note);
}

async function saveWatchlist() {
  if (!drawerOpenSymbol) return;
  const active = document.querySelector("#wl-buttons button.active");
  const status = active ? active.dataset.status : "REVIEWED";
  const note = document.getElementById("wl-note").value;
  await putWatchlist(status, note);
}

async function putWatchlist(status, note) {
  const saved = document.getElementById("wl-saved");
  saved.className = "wl-saved";
  saved.textContent = "保存中…";
  try {
    const r = await fetch(`/api/watchlist?symbol=${encodeURIComponent(drawerOpenSymbol)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json", ...authHeaders() },
      body: JSON.stringify({ status, note }),
    });
    if (r.status === 401) {
      const k = prompt("此服务需要 API key（FX_API_KEY）：");
      if (k) { localStorage.setItem("fx_api_key", k); saved.textContent = "已保存 key，请重试"; return; }
      throw new Error("无效的 API key");
    }
    if (!r.ok) throw new Error("HTTP " + r.status);
    saved.textContent = "✓ 已保存";
    document.querySelectorAll("#wl-buttons button[data-status]").forEach(b => {
      b.classList.toggle("active", b.dataset.status === status);
    });
    // 全币表下次 loadLatest 时会自动带新的 watchlist 状态
  } catch (e) {
    saved.className = "wl-saved err";
    saved.textContent = "保存失败：" + e;
  }
}

async function deleteWatchlist() {
  if (!drawerOpenSymbol) return;
  const saved = document.getElementById("wl-saved");
  try {
    const r = await fetch(`/api/watchlist?symbol=${encodeURIComponent(drawerOpenSymbol)}`, {
      method: "DELETE", headers: authHeaders(),
    });
    if (!r.ok && r.status !== 401) throw new Error("HTTP " + r.status);
    saved.className = "wl-saved";
    saved.textContent = "已删除标记";
    document.querySelectorAll("#wl-buttons button[data-status]").forEach(b => {
      b.classList.toggle("active", b.dataset.status === "NEW");
    });
    document.getElementById("wl-note").value = "";
    // 全币表下次 loadLatest 时会自动带新的 watchlist 状态
  } catch (e) {
    saved.className = "wl-saved err";
    saved.textContent = "删除失败：" + e;
  }
}

// ============================================================================
// 启动
// ============================================================================
function deepLinkSymbol() {
  const params = new URLSearchParams(window.location.search);
  return params.get("symbol");
}

(function init() {
  tick(); setInterval(tick, 1000);
  // 1️⃣ 从 localStorage 拿旧数据 => 秒出画面
  const cached = loadFromCache();
  if (cached) {
    latest = cached;
    lastRenderedAsOf = cached.as_of;
    handleHash();
    const sym = deepLinkSymbol();
    if (sym) openDrawer(sym);
  }
  // 2️⃣ 并行拉新数据
  loadLatest();
  // 3️⃣ 没 cache 时的兜底
  if (!cached) {
    const iv = setInterval(() => {
      if (latest) {
        clearInterval(iv);
        handleHash();
        const sym = deepLinkSymbol();
        if (sym) openDrawer(sym);
      }
    }, 150);
  }
  setInterval(loadLatest, 5000);
})();
</script>
</body>
</html>
"""
