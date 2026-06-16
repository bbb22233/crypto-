"""Discord Bot V1 — slash command 定义（纯数据）。

被 ``fx discord-sync-commands`` 注册到 Discord，被 ``discord_interactions.py``
用于校验入参类型。所有展示文案中文。
"""

from __future__ import annotations

# Discord option type 枚举
_STR = 3
_USER = 6
_BOOL = 5


# 写权限命令（需要管理员）
ADMIN_COMMANDS = frozenset({
    "watch", "note", "ignore", "rescan", "backfill", "silence", "unsilence",
    "unquarantine",
})


COMMAND_DEFS = [
    # ---- 只读命令（所有授权频道可用）----
    {
        "name": "overview",
        "description": "查看市场总览：状态分布、异常数量",
        "type": 1,
    },
    {
        "name": "boards",
        "description": "查看所有 5 个市场榜单（Top 3）",
        "type": 1,
    },
    {
        "name": "board",
        "description": "查看单个榜单详情",
        "type": 1,
        "options": [
            {"name": "name", "type": _STR, "description": "榜单名",
             "required": True, "choices": [
                {"name": "异常榜", "value": "anomaly_board"},
                {"name": "冲击榜", "value": "impulse_board"},
                {"name": "衰竭榜", "value": "exhaustion_board"},
                {"name": "MAD 偏离榜", "value": "mad_board"},
                {"name": "压缩榜", "value": "compression_board"},
             ]},
            {"name": "top_n", "type": 4, "description": "前 N（默认 10）",
             "required": False},
        ],
    },
    {
        "name": "state",
        "description": "查看单币种最新状态详情",
        "type": 1,
        "options": [
            {"name": "symbol", "type": _STR,
             "description": "完整 symbol，例 okx:BTC/USDT:USDT",
             "required": True},
        ],
    },
    {
        "name": "quality",
        "description": "数据质量异常 symbol 列表",
        "type": 1,
    },
    {
        "name": "validation",
        "description": "状态识别 24h 后置验证统计",
        "type": 1,
    },
    {
        "name": "system",
        "description": "系统状态（扫描 / 回填 / Discord / 数据质量）",
        "type": 1,
    },
    {
        "name": "alerts",
        "description": "最近 N 条推送记录",
        "type": 1,
        "options": [
            {"name": "limit", "type": 4, "description": "条数（默认 10）",
             "required": False},
        ],
    },
    # ---- 写权限命令 ----
    {
        "name": "watch",
        "description": "设置 symbol 的人工观察状态",
        "type": 1,
        "options": [
            {"name": "symbol", "type": _STR, "description": "完整 symbol",
             "required": True},
            {"name": "status", "type": _STR, "description": "观察状态",
             "required": True, "choices": [
                {"name": "重点关注", "value": "IMPORTANT"},
                {"name": "观察中", "value": "WATCHING"},
                {"name": "已查看", "value": "REVIEWED"},
                {"name": "已忽略", "value": "IGNORED"},
                {"name": "未处理", "value": "NEW"},
             ]},
        ],
    },
    {
        "name": "note",
        "description": "为 symbol 添加 / 修改备注（弹出 modal 输入）",
        "type": 1,
        "options": [
            {"name": "symbol", "type": _STR, "description": "完整 symbol",
             "required": True},
        ],
    },
    {
        "name": "ignore",
        "description": "快捷将 symbol 标记为已忽略（不再推送）",
        "type": 1,
        "options": [
            {"name": "symbol", "type": _STR, "description": "完整 symbol",
             "required": True},
        ],
    },
    {
        "name": "silence",
        "description": "静音 symbol 的特定 alert 类型一段时间",
        "type": 1,
        "options": [
            {"name": "symbol", "type": _STR, "description": "完整 symbol",
             "required": True},
            {"name": "alert_type", "type": _STR, "description": "Alert 类型",
             "required": True, "choices": [
                {"name": "全部类型", "value": "ALL"},
                {"name": "暴拉过热 BLOWOFF_UP", "value": "BLOWOFF_UP"},
                {"name": "恐慌下跌 PANIC_DOWN", "value": "PANIC_DOWN"},
                {"name": "混乱观望 CHAOS_NO_TRADE", "value": "CHAOS_NO_TRADE"},
                {"name": "异常榜前列 anomaly_top", "value": "anomaly_top"},
                {"name": "衰竭榜前列 exhaustion_top", "value": "exhaustion_top"},
             ]},
            {"name": "minutes", "type": 4, "description": "静音分钟数（默认 60）",
             "required": False},
        ],
    },
    {
        "name": "rescan",
        "description": "立即触发一轮扫描",
        "type": 1,
    },
    {
        "name": "backfill",
        "description": "立即触发 outcome 回填",
        "type": 1,
    },
]


def command_index() -> dict:
    return {c["name"]: c for c in COMMAND_DEFS}
