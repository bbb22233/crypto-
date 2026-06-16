"""持久化层（stdlib sqlite3，零额外依赖）。

存三类数据：
- 最近一轮扫描结果快照（JSON），供看板/重启后查询。
- 订阅（用户 → 关注的清单或币种），供命中时 @ 推送。
- 历史 scan_snapshot：每轮每币的状态/分数时序记录，用于追溯/回测。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple


# 样本数门槛：hit_rate 在样本数不够时没有统计意义，看板需明确标注。
SAMPLE_STATUS_TOO_SMALL = "TOO_SMALL"
SAMPLE_STATUS_EARLY = "EARLY"
SAMPLE_STATUS_USABLE = "USABLE"
SAMPLE_STATUS_STABLE = "STABLE"


# Watchlist 状态枚举
WATCH_STATUS_NEW = "NEW"
WATCH_STATUS_REVIEWED = "REVIEWED"
WATCH_STATUS_WATCHING = "WATCHING"
WATCH_STATUS_IMPORTANT = "IMPORTANT"
WATCH_STATUS_IGNORED = "IGNORED"
WATCH_STATUS_VALUES = {
    WATCH_STATUS_NEW, WATCH_STATUS_REVIEWED, WATCH_STATUS_WATCHING,
    WATCH_STATUS_IMPORTANT, WATCH_STATUS_IGNORED,
}


def _decode_quality_row(row) -> dict:
    missing = []
    if row["missing_fields_json"]:
        try:
            missing = json.loads(row["missing_fields_json"])
        except Exception:
            missing = []
    return {
        "symbol": row["symbol"],
        "status": row["status"],
        "reason": row["reason"],
        "missing_fields": missing,
        "first_seen_at": row["first_seen_at"],
        "updated_at": row["updated_at"],
    }


def _decode_watchlist_row(row) -> dict:
    """SQLite row → JSON-friendly dict（解析 tags_json）。"""
    tags = []
    if row["tags_json"]:
        try:
            tags = json.loads(row["tags_json"])
        except Exception:
            tags = []
    return {
        "symbol": row["symbol"],
        "status": row["status"],
        "note": row["note"],
        "tags": tags,
        "updated_at": row["updated_at"],
    }


def _normalize_subscription_target(target: str) -> str:
    """订阅目标统一口径：symbol 大写，普通列表名保持原样。"""
    return target.upper() if "/" in target or target.isupper() else target


def sample_status(count: int) -> str:
    """count → sample_status: <20 TOO_SMALL / 20-99 EARLY / 100-499 USABLE / >=500 STABLE。"""
    if count < 20:
        return SAMPLE_STATUS_TOO_SMALL
    if count < 100:
        return SAMPLE_STATUS_EARLY
    if count < 500:
        return SAMPLE_STATUS_USABLE
    return SAMPLE_STATUS_STABLE


class Store:
    def __init__(self, path: str = "fx.db"):
        self.path = path
        self._closed = False
        # check_same_thread=False: FastAPI 把同步路由丢进 threadpool，连接需跨线程复用。
        # 配合 self._lock 串行化访问，避免跨线程交叠事务。
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        # RLock 允许 transaction() 嵌套调用 save_*：transaction() 持锁后，被它
        # 包裹的 save_* 方法重新进入 with self._lock 不会死锁。普通 Lock 在
        # 同一线程二次 acquire 即 hang。
        self._lock = threading.RLock()
        # 进入 transaction() 时置 True，告知被包裹的 save_* 跳过自身 commit。
        self._in_transaction = False
        self._configure_connection()
        self._init()

    @contextmanager
    def transaction(self):
        """把多个写操作打包成单一原子事务。

        被包裹的 ``save_result`` / ``save_snapshots`` /
        ``upsert_symbol_quality_many`` 会跳过各自的 ``commit()``；事务在退出
        时统一 ``commit``，任一异常 ``rollback`` 全部撤销。

        ``with self._lock`` 用 RLock，重入安全；不支持自身嵌套 (会抛错)。
        """
        with self._lock:
            if self._in_transaction:
                raise RuntimeError("Store.transaction() is not re-entrant")
            self._in_transaction = True
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            finally:
                self._in_transaction = False

    def _configure_connection(self) -> None:
        """SQLite 生产向连接参数：WAL 提升读写并发，busy_timeout 避免瞬时锁失败。"""
        # :memory: 会保持 journal_mode=memory；文件库会切到 WAL。
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._conn.execute("PRAGMA foreign_keys=ON")

    def _init(self):
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS scan_result (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    as_of TEXT, payload TEXT
                );
                CREATE TABLE IF NOT EXISTS subscription (
                    user_id TEXT, target TEXT,
                    PRIMARY KEY (user_id, target)
                );
                CREATE TABLE IF NOT EXISTS scan_snapshot (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    timestamp INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    price REAL,
                    final_state TEXT NOT NULL,
                    main_tf TEXT NOT NULL,
                    anomaly_score REAL,
                    impulse_score REAL,
                    compression_score REAL,
                    mad_score REAL,
                    up_exhaustion_score REAL,
                    down_exhaustion_score REAL,
                    period_states_json TEXT NOT NULL,
                    symbol_state_json TEXT NOT NULL,
                    scores_json TEXT NOT NULL,
                    state_version TEXT NOT NULL,
                    current_4h_atr_pct REAL,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_scan_snapshot_ts
                    ON scan_snapshot(timestamp);
                CREATE INDEX IF NOT EXISTS idx_scan_snapshot_symbol_ts
                    ON scan_snapshot(symbol, timestamp);
                CREATE INDEX IF NOT EXISTS idx_scan_snapshot_state_ts
                    ON scan_snapshot(final_state, timestamp);
                CREATE INDEX IF NOT EXISTS idx_scan_snapshot_run_id
                    ON scan_snapshot(run_id);
                CREATE TABLE IF NOT EXISTS state_outcome (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    snapshot_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    snapshot_ts INTEGER NOT NULL,
                    final_state TEXT NOT NULL,
                    state_version TEXT NOT NULL,
                    outcome_version TEXT NOT NULL DEFAULT 'outcome_v1.0.0',
                    future_return_1h REAL,
                    future_return_4h REAL,
                    future_return_12h REAL,
                    future_return_24h REAL,
                    future_max_up_24h REAL,
                    future_max_down_24h REAL,
                    future_amp_24h REAL,
                    is_up_reversal_24h INTEGER,
                    is_down_reversal_24h INTEGER,
                    is_vol_expansion_24h INTEGER,
                    is_up_continuation_4h INTEGER,
                    is_down_continuation_4h INTEGER,
                    is_state_valid INTEGER,
                    created_at INTEGER NOT NULL,
                    FOREIGN KEY (snapshot_id) REFERENCES scan_snapshot(id)
                );
                CREATE INDEX IF NOT EXISTS idx_state_outcome_state_ts
                    ON state_outcome(final_state, snapshot_ts);
                CREATE INDEX IF NOT EXISTS idx_state_outcome_symbol_ts
                    ON state_outcome(symbol, snapshot_ts);
                CREATE INDEX IF NOT EXISTS idx_state_outcome_version
                    ON state_outcome(state_version);
                CREATE TABLE IF NOT EXISTS alert_send_log (
                    symbol TEXT NOT NULL,
                    alert_type TEXT NOT NULL,
                    sent_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (symbol, alert_type)
                );
                CREATE TABLE IF NOT EXISTS symbol_watchlist (
                    symbol TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    note TEXT,
                    tags_json TEXT,
                    updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_symbol_watchlist_status
                    ON symbol_watchlist(status);
                /* ---- Ops / Reliability V1 ---- */
                CREATE TABLE IF NOT EXISTS system_event (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL,
                    payload_json TEXT,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_system_event_ts
                    ON system_event(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_system_event_level_ts
                    ON system_event(level, created_at DESC);
                CREATE TABLE IF NOT EXISTS job_heartbeat (
                    job_name TEXT PRIMARY KEY,
                    last_started_at INTEGER,
                    last_finished_at INTEGER,
                    last_status TEXT,
                    last_error TEXT,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS alert_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    alert_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_alert_log_ts
                    ON alert_log(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_alert_log_symbol_ts
                    ON alert_log(symbol, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_alert_log_status_ts
                    ON alert_log(status, created_at DESC);
                /* ---- Data Quality Remediation V1 ---- */
                CREATE TABLE IF NOT EXISTS symbol_data_quality (
                    symbol TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    reason TEXT,
                    missing_fields_json TEXT,
                    first_seen_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_symbol_data_quality_status
                    ON symbol_data_quality(status);
                /* ---- Discord Bot V1 ---- */
                CREATE TABLE IF NOT EXISTS discord_interaction_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    interaction_type INTEGER NOT NULL,
                    command_or_id TEXT NOT NULL,
                    user_id TEXT,
                    payload_json TEXT,
                    response_json TEXT,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_discord_interaction_log_ts
                    ON discord_interaction_log(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_discord_interaction_log_user_ts
                    ON discord_interaction_log(user_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS discord_silence (
                    symbol TEXT NOT NULL,
                    alert_type TEXT NOT NULL,
                    silenced_until_ms INTEGER NOT NULL,
                    set_by TEXT,
                    set_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (symbol, alert_type)
                );
                CREATE INDEX IF NOT EXISTS idx_discord_silence_until
                    ON discord_silence(silenced_until_ms);
                """
            )
            # 升级旧库：用 ADD COLUMN 补齐新字段（幂等）。必须在依赖新字段的索引之前。
            self._ensure_column("scan_snapshot", "current_4h_atr_pct",
                                 "current_4h_atr_pct REAL")
            self._ensure_column("state_outcome", "outcome_version",
                                 "outcome_version TEXT NOT NULL DEFAULT 'outcome_v1.0.0'")
            self._migrate_state_outcome_unique_key()
            self._ensure_state_outcome_indexes()
            self._conn.commit()

    def _ensure_column(self, table: str, column: str, ddl: str) -> None:
        """如果 ``table`` 不存在 ``column``，执行 ALTER TABLE ADD COLUMN ``ddl``。

        SQLite 没有 IF NOT EXISTS 的 ADD COLUMN，所以靠 PRAGMA 查询。
        """
        cols = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")

    def _state_outcome_has_snapshot_unique(self) -> bool:
        """Detect old schema with UNIQUE(snapshot_id) instead of versioned key."""
        for idx in self._conn.execute("PRAGMA index_list(state_outcome)"):
            if not idx["unique"]:
                continue
            cols = [r["name"] for r in self._conn.execute(
                f"PRAGMA index_info({idx['name']})")]
            if cols == ["snapshot_id"]:
                return True
        return False

    def _migrate_state_outcome_unique_key(self) -> None:
        """Upgrade old DBs so one snapshot can have multiple outcome versions."""
        if not self._state_outcome_has_snapshot_unique():
            return
        self._conn.execute("ALTER TABLE state_outcome RENAME TO state_outcome_old")
        self._conn.execute(
            """
            CREATE TABLE state_outcome (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_id INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                snapshot_ts INTEGER NOT NULL,
                final_state TEXT NOT NULL,
                state_version TEXT NOT NULL,
                outcome_version TEXT NOT NULL DEFAULT 'outcome_v1.0.0',
                future_return_1h REAL,
                future_return_4h REAL,
                future_return_12h REAL,
                future_return_24h REAL,
                future_max_up_24h REAL,
                future_max_down_24h REAL,
                future_amp_24h REAL,
                is_up_reversal_24h INTEGER,
                is_down_reversal_24h INTEGER,
                is_vol_expansion_24h INTEGER,
                is_up_continuation_4h INTEGER,
                is_down_continuation_4h INTEGER,
                is_state_valid INTEGER,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (snapshot_id) REFERENCES scan_snapshot(id)
            )
            """
        )
        self._conn.execute(
            """
            INSERT INTO state_outcome(
                id, snapshot_id, symbol, snapshot_ts, final_state,
                state_version, outcome_version,
                future_return_1h, future_return_4h, future_return_12h,
                future_return_24h, future_max_up_24h, future_max_down_24h,
                future_amp_24h, is_up_reversal_24h, is_down_reversal_24h,
                is_vol_expansion_24h, is_up_continuation_4h,
                is_down_continuation_4h, is_state_valid, created_at
            )
            SELECT
                id, snapshot_id, symbol, snapshot_ts, final_state,
                state_version, outcome_version,
                future_return_1h, future_return_4h, future_return_12h,
                future_return_24h, future_max_up_24h, future_max_down_24h,
                future_amp_24h, is_up_reversal_24h, is_down_reversal_24h,
                is_vol_expansion_24h, is_up_continuation_4h,
                is_down_continuation_4h, is_state_valid, created_at
            FROM state_outcome_old
            """
        )
        self._conn.execute("DROP TABLE state_outcome_old")

    def _ensure_state_outcome_indexes(self) -> None:
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_state_outcome_state_ts "
            "ON state_outcome(final_state, snapshot_ts)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_state_outcome_symbol_ts "
            "ON state_outcome(symbol, snapshot_ts)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_state_outcome_version "
            "ON state_outcome(state_version)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_state_outcome_outcome_version "
            "ON state_outcome(outcome_version)"
        )
        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_state_outcome_snapshot_version "
            "ON state_outcome(snapshot_id, outcome_version)"
        )

    # ---- 扫描结果（最新快照）----
    def save_result(self, summary: dict):
        with self._lock:
            self._conn.execute(
                "INSERT INTO scan_result(id, as_of, payload) VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET as_of=excluded.as_of, payload=excluded.payload",
                (summary.get("as_of"), json.dumps(summary, ensure_ascii=False)),
            )
            if not self._in_transaction:
                self._conn.commit()

    def load_result(self) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute("SELECT payload FROM scan_result WHERE id=1").fetchone()
        return json.loads(row["payload"]) if row else None

    # ---- 状态时序快照 ----
    def save_snapshots(self, run_id: str, timestamp_ms: int,
                       rows: Iterable[dict]) -> int:
        """批量插入 scan_snapshot。``rows`` 每项必须包含：

        symbol, price, final_state, main_tf, scores(dict),
        period_states_json(str), symbol_state_json(str), scores_json(str),
        state_version, current_4h_atr_pct(可选 None)
        """
        now = int(time.time())
        params = []
        for r in rows:
            scores = r.get("scores") or {}
            params.append((
                run_id, timestamp_ms, r["symbol"], r.get("price"),
                r["final_state"], r.get("main_tf", "4h"),
                scores.get("anomaly_score"), scores.get("impulse_score"),
                scores.get("compression_score"), scores.get("mad_score"),
                scores.get("up_exhaustion_score"), scores.get("down_exhaustion_score"),
                r["period_states_json"], r["symbol_state_json"], r["scores_json"],
                r["state_version"], r.get("current_4h_atr_pct"), now,
            ))
        if not params:
            return 0
        with self._lock:
            self._conn.executemany(
                """INSERT INTO scan_snapshot(
                    run_id, timestamp, symbol, price,
                    final_state, main_tf,
                    anomaly_score, impulse_score, compression_score, mad_score,
                    up_exhaustion_score, down_exhaustion_score,
                    period_states_json, symbol_state_json, scores_json,
                    state_version, current_4h_atr_pct, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                params,
            )
            if not self._in_transaction:
                self._conn.commit()
        return len(params)

    def fetch_snapshots(self, symbol: Optional[str] = None,
                        final_state: Optional[str] = None,
                        since_ms: Optional[int] = None,
                        limit: int = 500) -> List[dict]:
        """查询历史 snapshot。供后续榜单 / 状态变化追溯用。"""
        clauses, params = [], []
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(symbol)
        if final_state is not None:
            clauses.append("final_state = ?")
            params.append(final_state)
        if since_ms is not None:
            clauses.append("timestamp >= ?")
            params.append(since_ms)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (f"SELECT * FROM scan_snapshot {where} "
               f"ORDER BY timestamp DESC LIMIT ?")
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def fetch_latest_snapshots(self) -> List[dict]:
        """取最新一轮 scan_snapshot 全部行（timestamp = MAX(timestamp)）。

        Market Boards 用：从这批行直接派生 5 个榜单。
        """
        sql = ("SELECT * FROM scan_snapshot "
               "WHERE timestamp = (SELECT MAX(timestamp) FROM scan_snapshot)")
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [dict(r) for r in rows]

    # ---- 状态结果验证 ----
    def fetch_pending_snapshots(self, before_ts_ms: int,
                                 outcome_version: Optional[str] = None,
                                 limit: int = 500) -> List[dict]:
        """取成熟且尚未有指定 outcome_version 记录的 snapshot。

        before_ts_ms 应等于 now - lookahead（保证 24h 已过）。
        outcome_version 为 None 时保持旧语义：任何 outcome 存在即不再 pending。
        """
        join = "LEFT JOIN state_outcome o ON o.snapshot_id = s.id "
        params: list = []
        if outcome_version is not None:
            join = ("LEFT JOIN state_outcome o ON o.snapshot_id = s.id "
                    "AND o.outcome_version = ? ")
            params.append(outcome_version)
        params.extend([before_ts_ms, limit])
        sql = (
            "SELECT s.id, s.run_id, s.timestamp, s.symbol, s.price, "
            "       s.final_state, s.state_version, s.current_4h_atr_pct "
            "FROM scan_snapshot s "
            f"{join}"
            "WHERE s.timestamp <= ? AND o.id IS NULL "
            "ORDER BY s.timestamp ASC LIMIT ?"
        )
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def _outcome_insert_sql(self) -> str:
        return (
            "INSERT OR IGNORE INTO state_outcome("
            "snapshot_id, symbol, snapshot_ts, final_state, state_version, outcome_version, "
            "future_return_1h, future_return_4h, future_return_12h, future_return_24h, "
            "future_max_up_24h, future_max_down_24h, future_amp_24h, "
            "is_up_reversal_24h, is_down_reversal_24h, is_vol_expansion_24h, "
            "is_up_continuation_4h, is_down_continuation_4h, is_state_valid, "
            "created_at"
            ") VALUES (?,?,?,?,?,?, ?,?,?,?, ?,?,?, ?,?,?, ?,?,?, ?)"
        )

    def _outcome_params(self, record: dict) -> tuple:
        return (
            record["snapshot_id"], record["symbol"], record["snapshot_ts"],
            record["final_state"], record["state_version"],
            record.get("outcome_version", "outcome_v1.0.0"),
            record.get("future_return_1h"), record.get("future_return_4h"),
            record.get("future_return_12h"), record.get("future_return_24h"),
            record.get("future_max_up_24h"), record.get("future_max_down_24h"),
            record.get("future_amp_24h"),
            record.get("is_up_reversal_24h"), record.get("is_down_reversal_24h"),
            record.get("is_vol_expansion_24h"),
            record.get("is_up_continuation_4h"), record.get("is_down_continuation_4h"),
            record.get("is_state_valid"),
            int(time.time()),
        )

    def save_outcome(self, record: dict) -> bool:
        """幂等插入一条 outcome。重复同 (snapshot_id, outcome_version) 会被忽略。

        ``outcome_version`` 必传，标记规则版本；后续 hit_rate 按版本隔离统计。
        返回 True 表示新增；False 表示已存在（被跳过）。
        """
        sql = self._outcome_insert_sql()
        params = self._outcome_params(record)
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur.rowcount > 0

    def save_outcomes(self, records: Iterable[dict]) -> int:
        """批量幂等插入 outcome，返回实际新增条数。"""
        params = [self._outcome_params(r) for r in records]
        if not params:
            return 0
        with self._lock:
            before = self._conn.total_changes
            self._conn.executemany(self._outcome_insert_sql(), params)
            self._conn.commit()
            return self._conn.total_changes - before

    def validation_summary(self, state_version: Optional[str] = None,
                            outcome_version: Optional[str] = None,
                            since_ms: Optional[int] = None) -> List[dict]:
        """按 (state_version, outcome_version, final_state) 聚合 outcome 统计。

        每行附 ``sample_status`` (TOO_SMALL/EARLY/USABLE/STABLE)。
        hit_rate = is_state_valid=1 占 (is_state_valid IS NOT NULL) 的比例。
        分组要带版本号，否则改阈值后历史和新规则的 hit_rate 会混在一起。
        """
        clauses, params = [], []
        if state_version is not None:
            clauses.append("state_version = ?")
            params.append(state_version)
        if outcome_version is not None:
            clauses.append("outcome_version = ?")
            params.append(outcome_version)
        if since_ms is not None:
            clauses.append("snapshot_ts >= ?")
            params.append(since_ms)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            f"SELECT state_version, outcome_version, final_state, "
            f"       COUNT(*) AS cnt, "
            f"       AVG(future_return_24h) AS avg_return_24h, "
            f"       AVG(future_amp_24h) AS avg_amp_24h, "
            f"       AVG(future_max_up_24h) AS avg_max_up_24h, "
            f"       AVG(future_max_down_24h) AS avg_max_down_24h, "
            f"       SUM(CASE WHEN is_state_valid=1 THEN 1 ELSE 0 END) AS valid_count, "
            f"       SUM(CASE WHEN is_state_valid IS NOT NULL THEN 1 ELSE 0 END) AS judged_count "
            f"FROM state_outcome {where} "
            f"GROUP BY state_version, outcome_version, final_state "
            f"ORDER BY state_version DESC, outcome_version DESC, cnt DESC"
        )
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            jc = d.get("judged_count") or 0
            d["hit_rate"] = (d["valid_count"] / jc) if jc else None
            d["sample_status"] = sample_status(d["cnt"])
            out.append(d)
        return out

    def fetch_state_transitions(self, symbol: Optional[str] = None,
                                  since_ms: Optional[int] = None,
                                  state_version: Optional[str] = None) -> Dict[str, int]:
        """聚合连续 snapshot 间的状态变迁："PREV -> CUR" -> count。

        - 跨 ``state_version`` 的相邻 snapshot 不算 transition（规则换了）。
        - 单币种内按 timestamp 升序两两配对。
        - 同 state 自环也记录，看板可以选择过滤。
        """
        clauses, params = [], []
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(symbol)
        if since_ms is not None:
            clauses.append("timestamp >= ?")
            params.append(since_ms)
        if state_version is not None:
            clauses.append("state_version = ?")
            params.append(state_version)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        # SQLite 3.25+ 窗口函数
        sql = (
            f"WITH ordered AS ("
            f"  SELECT symbol, timestamp, final_state, state_version, "
            f"         LAG(final_state) OVER (PARTITION BY symbol ORDER BY timestamp) AS prev_state, "
            f"         LAG(state_version) OVER (PARTITION BY symbol ORDER BY timestamp) AS prev_version "
            f"  FROM scan_snapshot {where}"
            f") "
            f"SELECT prev_state, final_state, COUNT(*) AS cnt "
            f"FROM ordered "
            f"WHERE prev_state IS NOT NULL AND prev_version = state_version "
            f"GROUP BY prev_state, final_state "
            f"ORDER BY cnt DESC"
        )
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return {f"{r['prev_state']} -> {r['final_state']}": r["cnt"] for r in rows}

    # ---- Ops V1：事件日志 / 心跳 / Alert 日志 / 通用清理 ----
    def write_event(self, event_type: str, level: str, message: str,
                     payload: Optional[dict] = None) -> int:
        """写一条系统事件。level 自由文本（info/warning/error 习惯用）。

        失败抛出 —— 调用方决定要不要吞掉（避免事件写入失败掩盖更上层问题）。
        """
        now = int(time.time() * 1000)
        payload_json = json.dumps(payload, ensure_ascii=False) if payload else None
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO system_event(event_type, level, message, "
                "payload_json, created_at) VALUES (?,?,?,?,?)",
                (event_type, level, message, payload_json, now))
            self._conn.commit()
            return cur.lastrowid

    def list_events(self, level: Optional[str] = None,
                     since_ms: Optional[int] = None,
                     limit: int = 100) -> List[dict]:
        clauses, params = [], []
        if level is not None:
            clauses.append("level = ?")
            params.append(level)
        if since_ms is not None:
            clauses.append("created_at >= ?")
            params.append(since_ms)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (f"SELECT id, event_type, level, message, payload_json, created_at "
                f"FROM system_event {where} ORDER BY created_at DESC LIMIT ?")
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if d.get("payload_json"):
                try:
                    d["payload"] = json.loads(d["payload_json"])
                except Exception:
                    d["payload"] = None
            out.append(d)
        return out

    def heartbeat_start(self, job_name: str, ts_ms: Optional[int] = None) -> None:
        """记录 job 开始时刻，状态为 running。"""
        now = ts_ms if ts_ms is not None else int(time.time() * 1000)
        with self._lock:
            self._conn.execute(
                "INSERT INTO job_heartbeat(job_name, last_started_at, last_status, "
                "updated_at) VALUES (?,?,?,?) "
                "ON CONFLICT(job_name) DO UPDATE SET "
                "last_started_at=excluded.last_started_at, "
                "last_status=excluded.last_status, "
                "last_error=NULL, updated_at=excluded.updated_at",
                (job_name, now, "running", now))
            self._conn.commit()

    def heartbeat_finish(self, job_name: str, status: str,
                          error: Optional[str] = None,
                          ts_ms: Optional[int] = None) -> None:
        """记录 job 完成时刻 + 最终 status (ok / error / ...)。"""
        now = ts_ms if ts_ms is not None else int(time.time() * 1000)
        with self._lock:
            self._conn.execute(
                "UPDATE job_heartbeat SET last_finished_at=?, last_status=?, "
                "last_error=?, updated_at=? WHERE job_name=?",
                (now, status, error, now, job_name))
            # job 未起过先 insert（避免 finish 在 start 之前的边界）
            if self._conn.total_changes == 0 or not self._conn.execute(
                    "SELECT 1 FROM job_heartbeat WHERE job_name=?",
                    (job_name,)).fetchone():
                self._conn.execute(
                    "INSERT OR REPLACE INTO job_heartbeat("
                    "job_name, last_started_at, last_finished_at, last_status, "
                    "last_error, updated_at) VALUES (?,?,?,?,?,?)",
                    (job_name, None, now, status, error, now))
            self._conn.commit()

    def list_heartbeats(self) -> List[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM job_heartbeat ORDER BY job_name").fetchall()
        return [dict(r) for r in rows]

    def alert_log_write(self, symbol: str, alert_type: str, status: str,
                         message: Optional[str] = None) -> int:
        """Alert 状态变化落库（sent / cooldown / failed / skipped）。

        与 alert_send_log（冷却时戳 UPSERT）的区别：本表是 append-only 全历史。
        """
        now = int(time.time() * 1000)
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO alert_log(symbol, alert_type, status, message, "
                "created_at) VALUES (?,?,?,?,?)",
                (symbol, alert_type, status, message, now))
            self._conn.commit()
            return cur.lastrowid

    def list_alert_log(self, symbol: Optional[str] = None,
                        status: Optional[str] = None,
                        since_ms: Optional[int] = None,
                        limit: int = 200) -> List[dict]:
        clauses, params = [], []
        if symbol is not None:
            clauses.append("symbol = ?"); params.append(symbol)
        if status is not None:
            clauses.append("status = ?"); params.append(status)
        if since_ms is not None:
            clauses.append("created_at >= ?"); params.append(since_ms)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (f"SELECT * FROM alert_log {where} "
                f"ORDER BY created_at DESC LIMIT ?")
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def delete_old_rows(self, table: str, ts_column: str, older_than_ms: int) -> int:
        """通用清理：删除 ``table.ts_column < older_than_ms`` 的行。

        表名 / 列名硬白名单（避免 SQL 注入）。
        """
        allowed = {
            ("scan_snapshot", "timestamp"),
            ("state_outcome", "snapshot_ts"),
            ("system_event", "created_at"),
            ("alert_log", "created_at"),
            ("alert_send_log", "sent_at_ms"),
        }
        if (table, ts_column) not in allowed:
            raise ValueError(f"不允许对 {table}.{ts_column} 做清理 "
                              f"（symbol_watchlist 永不删除）")
        sql = f"DELETE FROM {table} WHERE {ts_column} < ?"
        with self._lock:
            cur = self._conn.execute(sql, (older_than_ms,))
            self._conn.commit()
            return cur.rowcount

    def backup_to(self, dst_path: str) -> str:
        """SQLite online backup API：在不停服的前提下做完整一致性拷贝。

        返回备份文件绝对路径。``backups/`` 目录自动创建。
        """
        from pathlib import Path as _P
        dst = _P(dst_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            # backup() 是原子操作；目标 db 在写入完成前对外不可见
            other = sqlite3.connect(str(dst))
            try:
                self._conn.backup(other)
            finally:
                other.close()
        return str(dst.resolve())

    # ---- Discord Bot：静音 / 交互日志 ----
    def silence_add(self, symbol: str, alert_type: str,
                     duration_minutes: int, set_by: Optional[str] = None,
                     now_ms: Optional[int] = None) -> int:
        """新增/延长静音；返回静音到期时戳（毫秒）。"""
        now = now_ms if now_ms is not None else int(time.time() * 1000)
        until = now + duration_minutes * 60_000
        with self._lock:
            self._conn.execute(
                "INSERT INTO discord_silence(symbol, alert_type, silenced_until_ms, "
                "set_by, set_at_ms) VALUES (?,?,?,?,?) "
                "ON CONFLICT(symbol, alert_type) DO UPDATE SET "
                "silenced_until_ms=excluded.silenced_until_ms, "
                "set_by=excluded.set_by, set_at_ms=excluded.set_at_ms",
                (symbol, alert_type, until, set_by, now))
            self._conn.commit()
        return until

    def silence_until(self, symbol: str, alert_type: str) -> Optional[int]:
        """返回**存储的**静音到期时戳，不在此处比较 wall clock。

        调用方（AlertRouter 用注入的 clock）自己判断 ``until > now`` 决定生效。
        这样测试里可以用 deterministic clock。
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT silenced_until_ms FROM discord_silence "
                "WHERE symbol=? AND alert_type=?",
                (symbol, alert_type)).fetchone()
        return row["silenced_until_ms"] if row else None

    def silence_clear(self, symbol: str, alert_type: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM discord_silence WHERE symbol=? AND alert_type=?",
                (symbol, alert_type))
            self._conn.commit()
            return cur.rowcount > 0

    def silence_list_active(self, now_ms: Optional[int] = None) -> List[dict]:
        now = now_ms if now_ms is not None else int(time.time() * 1000)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM discord_silence "
                "WHERE silenced_until_ms > ? ORDER BY silenced_until_ms DESC",
                (now,)).fetchall()
        return [dict(r) for r in rows]

    def log_discord_interaction(self, interaction_type: int,
                                  command_or_id: str,
                                  user_id: Optional[str] = None,
                                  payload: Optional[dict] = None,
                                  response: Optional[dict] = None) -> int:
        now = int(time.time() * 1000)
        p_json = json.dumps(payload, ensure_ascii=False) if payload else None
        r_json = json.dumps(response, ensure_ascii=False) if response else None
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO discord_interaction_log("
                "interaction_type, command_or_id, user_id, payload_json, "
                "response_json, created_at) VALUES (?,?,?,?,?,?)",
                (interaction_type, command_or_id, user_id, p_json, r_json, now))
            self._conn.commit()
            return cur.lastrowid

    def list_discord_interactions(self, user_id: Optional[str] = None,
                                    limit: int = 100) -> List[dict]:
        clauses, params = [], []
        if user_id is not None:
            clauses.append("user_id = ?"); params.append(user_id)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (f"SELECT * FROM discord_interaction_log {where} "
                f"ORDER BY created_at DESC LIMIT ?")
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    # ---- 系统状态（dashboard System 页用）----
    def last_backfill_at_ms(self) -> Optional[int]:
        """state_outcome 表里最近一次写入时间（ms）。无数据返回 None。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(created_at) AS ts FROM state_outcome").fetchone()
        return (row["ts"] * 1000) if row and row["ts"] else None

    def recent_alert_sends(self, limit: int = 20) -> List[dict]:
        """最近 N 条实际推送记录，时间倒序。

        ``alert_send_log`` 是 cooldown 状态表，按 (symbol, alert_type) UPSERT；
        历史展示必须读 append-only 的 ``alert_log``。
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT symbol, alert_type, created_at AS sent_at_ms "
                "FROM alert_log WHERE status='sent' "
                "ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def alert_send_count_since(self, since_ms: int) -> int:
        """自 since_ms 起的实际推送条数（System 页「今日推送」统计用）。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM alert_log "
                "WHERE status='sent' AND created_at >= ?",
                (since_ms,)).fetchone()
        return row["cnt"] if row else 0

    # ---- Discord Alert 冷却 ----
    def alert_last_sent_at(self, symbol: str, alert_type: str) -> Optional[int]:
        """返回 (symbol, alert_type) 最后一次推送的毫秒时戳；从未推送返回 None。

        持久化保证重启后不会刷屏（冷却窗内的重发会被 mark 拒掉）。
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT sent_at_ms FROM alert_send_log "
                "WHERE symbol=? AND alert_type=?",
                (symbol, alert_type)).fetchone()
        return row["sent_at_ms"] if row else None

    def alert_mark_sent(self, symbol: str, alert_type: str, ts_ms: int) -> None:
        """记录推送时戳；同主键 UPSERT。"""
        with self._lock:
            self._conn.execute(
                "INSERT INTO alert_send_log(symbol, alert_type, sent_at_ms) "
                "VALUES (?,?,?) ON CONFLICT(symbol, alert_type) "
                "DO UPDATE SET sent_at_ms=excluded.sent_at_ms",
                (symbol, alert_type, ts_ms))
            self._conn.commit()

    # ---- Symbol Data Quality V1 ----
    def upsert_symbol_quality(self, symbol: str, status: str,
                                reason: Optional[str] = None,
                                missing_fields: Optional[List[str]] = None,
                                now_ms: Optional[int] = None) -> dict:
        """新建或覆盖 symbol 数据质量。``first_seen_at`` 在 INSERT 时写入，
        UPDATE 时**不**变（用于 WARMING_UP 判断「新上市」）。"""
        now = now_ms if now_ms is not None else int(time.time() * 1000)
        mj = json.dumps(missing_fields, ensure_ascii=False) if missing_fields else None
        with self._lock:
            self._conn.execute(
                "INSERT INTO symbol_data_quality(symbol, status, reason, "
                "missing_fields_json, first_seen_at, updated_at) "
                "VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(symbol) DO UPDATE SET "
                "status=excluded.status, reason=excluded.reason, "
                "missing_fields_json=excluded.missing_fields_json, "
                "updated_at=excluded.updated_at",
                (symbol, status, reason, mj, now, now))
            self._conn.commit()
        return {"symbol": symbol, "status": status, "reason": reason,
                "missing_fields": missing_fields or [],
                "first_seen_at": now, "updated_at": now}

    def upsert_symbol_quality_many(self, entries: Iterable[dict],
                                   now_ms: Optional[int] = None) -> int:
        """批量刷新 symbol 数据质量；UPDATE 保留 first_seen_at。"""
        now = now_ms if now_ms is not None else int(time.time() * 1000)
        params = []
        for e in entries:
            missing = e.get("missing_fields") or []
            mj = json.dumps(missing, ensure_ascii=False) if missing else None
            params.append((
                e["symbol"], e["status"], e.get("reason"), mj, now, now))
        if not params:
            return 0
        with self._lock:
            self._conn.executemany(
                "INSERT INTO symbol_data_quality(symbol, status, reason, "
                "missing_fields_json, first_seen_at, updated_at) "
                "VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(symbol) DO UPDATE SET "
                "status=excluded.status, reason=excluded.reason, "
                "missing_fields_json=excluded.missing_fields_json, "
                "updated_at=excluded.updated_at",
                params)
            if not self._in_transaction:
                self._conn.commit()
        return len(params)

    def fetch_symbol_quality(self,
                               symbol: Optional[str] = None) -> "dict | list | None":
        """单 symbol 返回 dict（不存在返回 None），不传则返回 list。"""
        if symbol is not None:
            with self._lock:
                row = self._conn.execute(
                    "SELECT * FROM symbol_data_quality WHERE symbol=?",
                    (symbol,)).fetchone()
            return _decode_quality_row(row) if row else None
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM symbol_data_quality "
                "ORDER BY updated_at DESC").fetchall()
        return [_decode_quality_row(r) for r in rows]

    def fetch_quality_map(self) -> Dict[str, dict]:
        """{symbol: quality_dict} 批量查询；boards/alert 都用这个。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM symbol_data_quality").fetchall()
        return {r["symbol"]: _decode_quality_row(r) for r in rows}

    def fetch_quality_issues(self, limit: int = 200) -> List[dict]:
        """非 DATA_OK 的全部 symbol（按 updated_at 倒序）。System 页面用。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM symbol_data_quality "
                "WHERE status != 'DATA_OK' "
                "ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        return [_decode_quality_row(r) for r in rows]

    # ---- Watchlist / Notes ----
    def upsert_watchlist_entry(self, symbol: str, status: str,
                                note: Optional[str] = None,
                                tags: Optional[List[str]] = None) -> dict:
        """新建或覆盖 symbol 的人工状态 + 备注。

        status 必须在 ``WATCH_STATUS_VALUES`` 内（ValueError 否则）。
        返回写入后的完整 entry dict。
        """
        if status not in WATCH_STATUS_VALUES:
            raise ValueError(f"无效 watchlist status: {status!r}，"
                             f"必须是 {sorted(WATCH_STATUS_VALUES)} 之一")
        now = int(time.time() * 1000)
        tags_json = json.dumps(list(tags), ensure_ascii=False) if tags else None
        with self._lock:
            self._conn.execute(
                "INSERT INTO symbol_watchlist(symbol, status, note, tags_json, updated_at) "
                "VALUES (?,?,?,?,?) "
                "ON CONFLICT(symbol) DO UPDATE SET "
                "status=excluded.status, note=excluded.note, "
                "tags_json=excluded.tags_json, updated_at=excluded.updated_at",
                (symbol, status, note, tags_json, now))
            self._conn.commit()
        return {"symbol": symbol, "status": status, "note": note,
                "tags": list(tags) if tags else [], "updated_at": now}

    def get_watchlist_entry(self, symbol: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM symbol_watchlist WHERE symbol=?",
                (symbol,)).fetchone()
        return _decode_watchlist_row(row) if row else None

    def list_watchlist(self, status: Optional[str] = None) -> List[dict]:
        sql = "SELECT * FROM symbol_watchlist"
        params: tuple = ()
        if status is not None:
            sql += " WHERE status=?"
            params = (status,)
        sql += " ORDER BY updated_at DESC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_decode_watchlist_row(r) for r in rows]

    def delete_watchlist_entry(self, symbol: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM symbol_watchlist WHERE symbol=?", (symbol,))
            self._conn.commit()
            return cur.rowcount > 0

    def get_watchlist_map(self, symbols: Optional[Iterable[str]] = None
                           ) -> Dict[str, dict]:
        """批量查询：``{symbol: entry_dict}``。

        Boards 装饰、AlertRouter 过滤都用这个，避免对 N 个 symbol 各打一次 SQL。
        ``symbols`` 缺省返回全表。
        """
        if symbols is None:
            sql = "SELECT * FROM symbol_watchlist"
            params: tuple = ()
        else:
            syms = list(symbols)
            if not syms:
                return {}
            placeholders = ",".join("?" * len(syms))
            sql = f"SELECT * FROM symbol_watchlist WHERE symbol IN ({placeholders})"
            params = tuple(syms)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return {r["symbol"]: _decode_watchlist_row(r) for r in rows}

    # ---- 订阅 ----
    def add_subscription(self, user_id: str, target: str) -> bool:
        target = _normalize_subscription_target(target)
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO subscription(user_id, target) VALUES (?, ?)",
                    (user_id, target),
                )
                self._conn.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    def remove_subscription(self, user_id: str, target: str) -> bool:
        target = _normalize_subscription_target(target)
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM subscription WHERE user_id=? AND target=?",
                (user_id, target),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def list_subscriptions(self, user_id: str) -> List[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT target FROM subscription WHERE user_id=? ORDER BY target",
                (user_id,),
            ).fetchall()
        return [r["target"] for r in rows]

    def all_subscriptions(self) -> List[Tuple[str, str]]:
        with self._lock:
            rows = self._conn.execute("SELECT user_id, target FROM subscription").fetchall()
        return [(r["user_id"], r["target"]) for r in rows]

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._conn.close()
            self._closed = True
