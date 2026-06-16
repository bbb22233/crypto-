"""Dashboard V2 结构 smoke tests。

只对 DASHBOARD_HTML 做字符串存在性检查，确保：
- 左侧导航 6 个入口
- 6 个 page 容器
- Boards 页含 5 个榜单 hook
- Drilldown 抽屉存在
- 中文状态映射存在
- 禁用词（买入/做空/止盈 等）不出现在前端
"""

from __future__ import annotations

from fx.output.web.dashboard import DASHBOARD_HTML


HTML = DASHBOARD_HTML


# ============================================================================
# 1. 左侧导航 6 入口（中文 + hash route）
# ============================================================================
SIDEBAR_LABELS = ["总览", "市场榜单", "全币表", "观察列表", "验证统计", "系统状态"]
HASH_ROUTES = ["#/overview", "#/boards", "#/symbols",
               "#/watchlist", "#/validation", "#/system"]


def test_sidebar_has_six_chinese_entries():
    for label in SIDEBAR_LABELS:
        assert f">{label}<" in HTML, f"侧栏缺少 {label}"


def test_sidebar_has_six_hash_routes():
    for route in HASH_ROUTES:
        assert f'href="{route}"' in HTML, f"缺少路由 {route}"


# ============================================================================
# 2. 6 个 page 容器存在
# ============================================================================
PAGE_IDS = ["page-overview", "page-boards", "page-symbols",
            "page-watchlist", "page-validation", "page-system"]


def test_all_six_pages_present():
    for pid in PAGE_IDS:
        assert f'id="{pid}"' in HTML, f"缺少页面 {pid}"


# ============================================================================
# 3. Boards 页：5 个榜单 label
# ============================================================================
BOARD_LABEL_TEXTS = ["异常榜", "冲击榜", "MAD 偏离榜", "衰竭榜", "压缩榜"]


def test_boards_page_includes_five_board_labels():
    # BOARD_LABELS JS 对象里有 5 个中文 label
    for label in BOARD_LABEL_TEXTS:
        assert label in HTML, f"看板缺少榜单 {label}"


def test_boards_page_has_unvalidated_disclaimer():
    """每个榜单标题下方应显示辅助分析免责文案。

    用「仅供市场观察」而不是「不作为交易信号」，避免「交易信号」字样出现在前端
    （即便是否定用法）—— 与文案审计规则一致。
    """
    assert "辅助分析榜单，仅供市场观察" in HTML


# ============================================================================
# 4. Symbols / Watchlist / Validation / System 页关键 UI 存在
# ============================================================================
def test_symbols_page_has_filters_and_table():
    assert 'id="state-filter"' in HTML
    assert 'id="watch-filter"' in HTML
    assert 'id="sym-filter"' in HTML
    assert 'id="sym-body"' in HTML


def test_watchlist_page_has_grouping():
    assert 'id="wl-group"' in HTML
    assert 'id="wl-list"' in HTML
    # 5 个分组选项中文化
    for label in ["重点关注", "观察中", "已查看", "未处理", "已忽略"]:
        assert label in HTML


def test_validation_page_has_table_and_run_button():
    assert 'id="val-body"' in HTML
    assert "命中率" in HTML
    assert "样本数" in HTML
    assert "样本状态" in HTML


def test_system_page_has_container():
    assert 'id="sys-content"' in HTML
    # System 页核心字段中文化
    for label in ["最近扫描", "最近回填", "Discord 状态", "定时任务", "最近推送"]:
        assert label in HTML


# ============================================================================
# 5. Drilldown 抽屉存在 + 7 个中文区块
# ============================================================================
def test_drawer_is_global():
    assert 'id="drawer"' in HTML
    assert 'id="drawer-overlay"' in HTML
    assert 'id="drawer-body"' in HTML


def test_drawer_sections_are_chinese():
    for label in ["基本信息", "三周期状态", "分数面板",
                  "单币状态", "所属榜单", "状态路径", "人工观察"]:
        assert label in HTML, f"抽屉缺少分区 {label}"


# ============================================================================
# 6. 中文状态 / Watchlist 映射存在
# ============================================================================
def test_state_chinese_mappings_present():
    mappings = [
        ('PANIC_DOWN:', '恐慌下跌'),
        ('BLOWOFF_UP:', '暴拉过热'),
        ('CHAOS_NO_TRADE:', '混乱观望'),
        ('UP_EXHAUSTION:', '上涨衰竭'),
        ('DOWN_EXHAUSTION:', '下跌衰竭'),
        ('UP_IMPULSE_EXPANSION:', '上行冲击'),
        ('DOWN_IMPULSE_EXPANSION:', '下行冲击'),
        ('LOW_VOL_COMPRESSION:', '低波压缩'),
        ('NORMAL_ROTATION:', '正常轮动'),
        ('INSUFFICIENT_DATA:', '数据不足'),
    ]
    for key, label in mappings:
        assert key in HTML and label in HTML, f"缺少 {key} → {label} 映射"


def test_watchlist_chinese_mappings_present():
    mappings = [
        ('NEW:', '未处理'),
        ('REVIEWED:', '已查看'),
        ('WATCHING:', '观察中'),
        ('IMPORTANT:', '重点关注'),
        ('IGNORED:', '已忽略'),
    ]
    for key, label in mappings:
        assert key in HTML and label in HTML, f"缺少 watchlist {key} → {label}"


def test_short_symbol_helper_handles_bybit():
    assert 'replace(/^(okx|binance|bybit):/' in HTML


# ============================================================================
# 7. 文案审计：禁止出现交易决策词
# ============================================================================
FORBIDDEN_TRADE_TERMS = [
    "买入", "卖出", "做多", "做空", "开仓", "平仓",
    "止盈", "止损", "交易信号",
]


def test_no_trading_action_terms_in_html():
    """系统是辅助分析，文案严禁出现买卖 / 做多做空 / 止盈止损 / 交易信号。"""
    for term in FORBIDDEN_TRADE_TERMS:
        assert term not in HTML, f"看板含禁用词「{term}」 — 仅可用「状态/观察/候选/风险升高」"


# ============================================================================
# 8. 顶部状态栏 + 全局扫描按钮
# ============================================================================
def test_topbar_has_status_strip_and_scan_button():
    assert 'id="tb-scan"' in HTML
    assert 'id="tb-discord"' in HTML
    assert 'id="tb-backfill"' in HTML
    assert 'id="scan-btn"' in HTML
    assert "立即扫描" in HTML
