"""Schema migration for the crime-perp-lab SQLite database.

Each migration is a (version, description, sql) tuple. ``apply_migrations``
runs them inside a transaction, bumping ``schema_version`` after each.

Before any destructive migration the database file is backed-up
(``shutil.copy2``), keeping the most recent 3 backups.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Sequence, Tuple

# (version, description, sql_statements)
Migration = Tuple[int, str, str]

MIGRATIONS: Sequence[Migration] = [
    (
        1,
        "Phase 1a baseline: market data, signals, positions, risk, scanner cursor",
        """
        -- market data ---------------------------------------------------------
        CREATE TABLE IF NOT EXISTS md_klines (
            symbol TEXT NOT NULL,
            interval TEXT NOT NULL,
            open_time INTEGER NOT NULL,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            volume REAL,
            quote_volume REAL,
            taker_buy_volume REAL,
            taker_buy_quote_volume REAL,
            close_time INTEGER NOT NULL,
            PRIMARY KEY (symbol, interval, open_time)
        );

        CREATE TABLE IF NOT EXISTS md_funding_rate (
            symbol TEXT NOT NULL,
            funding_time INTEGER NOT NULL,
            funding_rate REAL,
            mark_price REAL,
            PRIMARY KEY (symbol, funding_time)
        );

        CREATE TABLE IF NOT EXISTS md_open_interest (
            symbol TEXT NOT NULL,
            interval TEXT NOT NULL,
            timestamp INTEGER NOT NULL,
            sum_open_interest REAL,
            sum_open_interest_value REAL,
            PRIMARY KEY (symbol, interval, timestamp)
        );

        CREATE TABLE IF NOT EXISTS md_taker_ratio (
            symbol TEXT NOT NULL,
            interval TEXT NOT NULL,
            timestamp INTEGER NOT NULL,
            buy_sell_ratio REAL,
            buy_vol REAL,
            sell_vol REAL,
            PRIMARY KEY (symbol, interval, timestamp)
        );

        CREATE TABLE IF NOT EXISTS md_long_short_ratio (
            symbol TEXT NOT NULL,
            interval TEXT NOT NULL,
            timestamp INTEGER NOT NULL,
            ratio_type TEXT NOT NULL,
            long_short_ratio REAL,
            long_account REAL,
            short_account REAL,
            PRIMARY KEY (symbol, interval, timestamp, ratio_type)
        );

        CREATE TABLE IF NOT EXISTS md_depth_snapshot (
            symbol TEXT NOT NULL,
            captured_at INTEGER NOT NULL,
            capture_type TEXT NOT NULL DEFAULT 'periodic',
            bids_json TEXT NOT NULL,
            asks_json TEXT NOT NULL,
            bid_notional REAL,
            ask_notional REAL,
            PRIMARY KEY (symbol, captured_at, capture_type)
        );

        CREATE TABLE IF NOT EXISTS symbol_info (
            symbol TEXT NOT NULL PRIMARY KEY,
            status TEXT NOT NULL,
            price_precision INTEGER,
            quantity_precision INTEGER,
            tick_size REAL,
            step_size REAL,
            min_qty REAL,
            min_notional REAL,
            updated_at TEXT NOT NULL
        );

        -- scanner state -------------------------------------------------------
        CREATE TABLE IF NOT EXISTS scanner_cursor (
            symbol TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            last_fetched_ts INTEGER NOT NULL,
            PRIMARY KEY (symbol, endpoint, timeframe)
        );

        -- signal & position log -----------------------------------------------
        CREATE TABLE IF NOT EXISTS signal_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            scan_cycle_id TEXT,
            symbol TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            impl_version TEXT NOT NULL,
            config_hash TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            bar_close_time INTEGER NOT NULL,
            target_fill_bar_open_time INTEGER,
            signal_state TEXT NOT NULL,
            entry_price_expected REAL,
            entry_price_actual REAL,
            regime_score REAL,
            reason_codes TEXT,
            rejection_reason TEXT,
            depth_estimated INTEGER DEFAULT 0,
            fill_gap_bps REAL,
            UNIQUE(symbol, strategy_id, config_hash, impl_version, timeframe, bar_close_time)
        );

        CREATE TABLE IF NOT EXISTS position_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            signal_id INTEGER NOT NULL REFERENCES signal_log(id),
            opened_at TEXT NOT NULL,
            closed_at TEXT,
            symbol TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            exit_price REAL,
            notional_usd REAL NOT NULL,
            pnl_price_usd REAL,
            funding_cost_usd REAL DEFAULT 0,
            slippage_cost_usd REAL DEFAULT 0,
            fee_cost_usd REAL DEFAULT 0,
            pnl_total_usd REAL,
            exit_reason TEXT,
            trail_state TEXT NOT NULL DEFAULT 'INACTIVE',
            lowest_price_since_entry REAL,
            highest_unrealized_pnl_pct REAL,
            last_processed_bar_ts INTEGER,
            mode TEXT NOT NULL,
            client_order_id_open TEXT,
            client_order_id_close TEXT
        );

        CREATE TABLE IF NOT EXISTS execution_attempt_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            signal_id INTEGER NOT NULL REFERENCES signal_log(id),
            scan_cycle_id TEXT,
            attempted_at TEXT NOT NULL,
            attempt_type TEXT NOT NULL,
            attempt_state TEXT NOT NULL,
            client_order_id TEXT,
            exchange_response TEXT,
            error_detail TEXT
        );

        -- risk ----------------------------------------------------------------
        CREATE TABLE IF NOT EXISTS risk_daily (
            date TEXT NOT NULL PRIMARY KEY,
            pnl_usd REAL NOT NULL DEFAULT 0,
            trade_count INTEGER NOT NULL DEFAULT 0,
            total_open_positions INTEGER NOT NULL DEFAULT 0,
            consecutive_losses INTEGER NOT NULL DEFAULT 0,
            circuit_breaker_active INTEGER NOT NULL DEFAULT 0,
            btc_circuit_until INTEGER,
            manual_pause INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS risk_symbol_cooldown (
            symbol TEXT NOT NULL PRIMARY KEY,
            cooldown_until INTEGER NOT NULL,
            reason TEXT
        );

        -- watchlist -----------------------------------------------------------
        CREATE TABLE IF NOT EXISTS watchlist_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            scan_cycle_id TEXT,
            symbol TEXT NOT NULL,
            regime_score REAL NOT NULL,
            score_components TEXT NOT NULL,
            available_weight REAL NOT NULL,
            adjusted_threshold REAL NOT NULL,
            vol_oi_ratio REAL,
            wash_trading_flag INTEGER DEFAULT 0,
            coinglass_oi_share REAL,
            coinglass_stale_level TEXT
        );

        CREATE TABLE IF NOT EXISTS watchlist_truncation_log (
            scan_cycle_id TEXT NOT NULL,
            symbol TEXT NOT NULL,
            regime_score REAL NOT NULL,
            reason TEXT NOT NULL,
            PRIMARY KEY (scan_cycle_id, symbol)
        );

        CREATE TABLE IF NOT EXISTS watchlist_truncation_daily (
            date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            truncation_count INTEGER NOT NULL,
            avg_regime_score REAL,
            PRIMARY KEY (date, symbol)
        );

        CREATE TABLE IF NOT EXISTS strategy_readiness_log (
            scan_cycle_id TEXT NOT NULL,
            symbol TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            ready INTEGER NOT NULL,
            missing_inputs TEXT,
            PRIMARY KEY (scan_cycle_id, symbol, strategy_id)
        );

        -- backfill ------------------------------------------------------------
        CREATE TABLE IF NOT EXISTS backfill_progress (
            symbol TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            start_ts INTEGER NOT NULL,
            end_ts INTEGER NOT NULL,
            completed INTEGER DEFAULT 0,
            PRIMARY KEY (symbol, endpoint, start_ts)
        );

        -- alerts --------------------------------------------------------------
        CREATE TABLE IF NOT EXISTS sent_alerts (
            alert_id TEXT PRIMARY KEY,
            sent_at TEXT NOT NULL
        );

        -- schema version (self-referential) -----------------------------------
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        );
        """,
    ),
    (
        2,
        "Auto-discovery: universe_scan_state + watchlist_symbol_state + snapshot/truncation extensions",
        """
        -- Scout universe state (KV store for scout cursor, universe list, etc.)
        CREATE TABLE IF NOT EXISTS universe_scan_state (
            key TEXT NOT NULL,
            profile TEXT NOT NULL DEFAULT 'default',
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (key, profile)
        );

        -- Per-symbol watchlist tier state (orthogonal: base_tier × pin_sources)
        CREATE TABLE IF NOT EXISTS watchlist_symbol_state (
            symbol TEXT NOT NULL,
            profile TEXT NOT NULL DEFAULT 'default',
            base_tier TEXT NOT NULL,
            pin_sources TEXT NOT NULL DEFAULT '[]',
            scout_score REAL,
            regime_score REAL,
            first_observing_at TEXT,
            refresh_count_since_observing INTEGER DEFAULT 0,
            consecutive_low_count INTEGER DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (symbol, profile)
        );
        """,
    ),
    (
        3,
        "Position params persistence: stop_loss_pct, trail_rebound_pct, max_hold_bars, arm_threshold_pct",
        """
        -- No new tables — only ALTER TABLE additions handled in Python below.
        """,
    ),
    (
        4,
        "Position executed_qty: store exchange-confirmed open size for accurate close orders",
        """
        -- No new tables — only ALTER TABLE addition handled in Python below.
        -- executed_qty: the exact base-asset quantity filled by the exchange on open.
        -- Used by the live close path to send an order that exactly flattens the position,
        -- avoiding drift when avg_price != signal entry_reference (step-size rounding
        -- applied to different price can produce a different quantity).
        """,
    ),
    (
        5,
        "Risk mode isolation: add mode to risk_daily and risk_symbol_cooldown primary keys",
        """
        -- Table rebuild handled in Python to preserve data and switch PKs.
        """,
    ),
    (
        6,
        "Tiered max_hold: add bars_since_new_low to position_log for momentum-aware exit",
        """
        -- No new tables — only ALTER TABLE addition handled in Python below.
        -- bars_since_new_low: bars elapsed since lowest_price_since_entry last
        -- updated. When 0 or 1, position is still making new lows → extend
        -- max_hold; when stale, position has stalled → default max_hold applies.
        """,
    ),
    (
        7,
        "Signal strength features (record-only): qvol_ratio, pump_pct, pullback_pct, strong_signal on signal_log",
        """
        -- No new tables — only ALTER TABLE additions handled in Python below.
        -- Record-only strength features for out-of-sample validation of the
        -- strong-signal combo (qvol_ratio>=2.6 AND pump_pct>=0.20 AND
        -- pullback_pct<=0.10). RECORD-ONLY: NOT wired into sizing/notional/Plan-H.
        """,
    ),
    (
        8,
        "Live funding reconciliation status on position_log",
        """
        -- Column additions are handled in Python below so the migration is
        -- safe if a restored database retained the columns but lost its
        -- schema_version row.
        """,
    ),
]


def _add_column_if_missing(
    conn: sqlite3.Connection, table: str, column: str, col_type: str,
) -> bool:
    """Use PRAGMA table_info to check column existence before ALTER. Avoids catch-all."""
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column in existing:
        return False
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")
    return True


def _apply_migration_3_alters(conn: sqlite3.Connection) -> None:
    """Add strategy execution params to position_log for restart resilience."""
    for col, typ in [
        ("stop_loss_pct", "REAL"),
        ("trail_rebound_pct", "REAL"),
        ("max_hold_bars", "INTEGER"),
        ("arm_threshold_pct", "REAL"),
    ]:
        _add_column_if_missing(conn, "position_log", col, typ)


def _apply_migration_4_alters(conn: sqlite3.Connection) -> None:
    """Add executed_qty to position_log: exchange-confirmed base-asset quantity.

    Enables the live close path to flatten the exact quantity opened rather than
    recomputing from notional/entry_price (which can differ due to step-size rounding
    on a different reference price).
    """
    _add_column_if_missing(conn, "position_log", "executed_qty", "REAL")


def _apply_migration_6_alters(conn: sqlite3.Connection) -> None:
    """Add bars_since_new_low to position_log for momentum-aware max_hold."""
    _add_column_if_missing(conn, "position_log", "bars_since_new_low", "INTEGER")


def _apply_migration_7_alters(conn: sqlite3.Connection) -> None:
    """Add record-only signal-strength feature columns to signal_log.

    Persisted for out-of-sample validation of the strong-signal combo
    (qvol_ratio>=2.6 AND pump_pct>=0.20 AND pullback_pct<=0.10). RECORD-ONLY —
    these columns do NOT feed sizing, notional, leverage, or the Plan-H cap.
    """
    _add_column_if_missing(conn, "signal_log", "qvol_ratio", "REAL")
    _add_column_if_missing(conn, "signal_log", "pump_pct", "REAL")
    _add_column_if_missing(conn, "signal_log", "pullback_pct", "REAL")
    _add_column_if_missing(conn, "signal_log", "strong_signal", "INTEGER DEFAULT 0")


def _apply_migration_8_alters(conn: sqlite3.Connection) -> None:
    """Add funding reconciliation fields without assuming version metadata.

    Database restores can retain table columns while rolling back
    ``schema_version``. Guarding every addition keeps the upgrade resumable.
    """
    _add_column_if_missing(
        conn, "position_log", "funding_reconciled", "INTEGER NOT NULL DEFAULT 0",
    )
    _add_column_if_missing(conn, "position_log", "funding_reconciled_at", "TEXT")
    _add_column_if_missing(
        conn, "position_log", "funding_reconciliation_error", "TEXT",
    )


def _apply_migration_5_risk_mode_isolation(conn: sqlite3.Connection) -> None:
    """Rebuild risk tables with mode-aware primary keys.

    Existing rows are backfilled as mode='paper' because all pre-isolation
    historical state comes from paper/shadow usage.
    """
    risk_daily_cols = {row[1] for row in conn.execute("PRAGMA table_info(risk_daily)").fetchall()}
    if "mode" not in risk_daily_cols:
        conn.executescript(
            """
            CREATE TABLE risk_daily_new (
                date TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'paper',
                pnl_usd REAL NOT NULL DEFAULT 0,
                trade_count INTEGER NOT NULL DEFAULT 0,
                total_open_positions INTEGER NOT NULL DEFAULT 0,
                consecutive_losses INTEGER NOT NULL DEFAULT 0,
                circuit_breaker_active INTEGER NOT NULL DEFAULT 0,
                btc_circuit_until INTEGER,
                manual_pause INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (date, mode)
            );

            INSERT INTO risk_daily_new (
                date, mode, pnl_usd, trade_count, total_open_positions,
                consecutive_losses, circuit_breaker_active, btc_circuit_until,
                manual_pause, updated_at
            )
            SELECT
                date, 'paper', pnl_usd, trade_count, total_open_positions,
                consecutive_losses, circuit_breaker_active, btc_circuit_until,
                manual_pause, updated_at
            FROM risk_daily;

            DROP TABLE risk_daily;
            ALTER TABLE risk_daily_new RENAME TO risk_daily;
            """
        )

    cooldown_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(risk_symbol_cooldown)").fetchall()
    }
    if "mode" not in cooldown_cols:
        conn.executescript(
            """
            CREATE TABLE risk_symbol_cooldown_new (
                symbol TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'paper',
                cooldown_until INTEGER NOT NULL,
                reason TEXT,
                PRIMARY KEY (symbol, mode)
            );

            INSERT INTO risk_symbol_cooldown_new (symbol, mode, cooldown_until, reason)
            SELECT symbol, 'paper', cooldown_until, reason
            FROM risk_symbol_cooldown;

            DROP TABLE risk_symbol_cooldown;
            ALTER TABLE risk_symbol_cooldown_new RENAME TO risk_symbol_cooldown;
            """
        )


def _apply_migration_2_alters(conn: sqlite3.Connection) -> None:
    """Apply ALTER TABLE additions for Migration 2 (idempotent via PRAGMA check)."""
    # watchlist_snapshot extensions
    for col, typ in [
        ("base_tier", "TEXT"),
        ("scout_score", "REAL"),
        ("pin_sources", "TEXT"),
        ("score_type", "TEXT"),
        ("suspended", "INTEGER"),
    ]:
        _add_column_if_missing(conn, "watchlist_snapshot", col, typ)

    # watchlist_truncation_log extensions
    for col, typ in [
        ("truncation_stage", "TEXT"),
        ("scout_score", "REAL"),
    ]:
        _add_column_if_missing(conn, "watchlist_truncation_log", col, typ)


MAX_BACKUPS = 3


def _backup_db(db_path: Path) -> None:
    """Create a timestamped backup, keeping the most recent MAX_BACKUPS."""
    if not db_path.exists():
        return
    import datetime

    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S")
    backup_path = db_path.with_suffix(f".backup_{ts}.db")
    shutil.copy2(db_path, backup_path)

    # prune old backups
    pattern = f"{db_path.stem}.backup_*.db"
    backups = sorted(db_path.parent.glob(pattern), key=lambda p: p.stat().st_mtime)
    while len(backups) > MAX_BACKUPS:
        backups.pop(0).unlink()


def current_version(conn: sqlite3.Connection) -> int:
    """Return the highest applied migration version, or 0 if none."""
    try:
        row = conn.execute(
            "SELECT MAX(version) FROM schema_version"
        ).fetchone()
        return row[0] if row and row[0] is not None else 0
    except sqlite3.OperationalError:
        # schema_version table doesn't exist yet
        return 0


def apply_migrations(
    conn: sqlite3.Connection,
    db_path: Path | None = None,
) -> int:
    """Apply all pending migrations. Returns the new schema version.

    If *db_path* is given, a backup is created before any destructive
    migration (version > 1).
    """
    cur_ver = current_version(conn)
    pending = [(v, desc, sql) for v, desc, sql in MIGRATIONS if v > cur_ver]
    if not pending:
        return cur_ver

    import datetime

    for version, _desc, sql in pending:
        if version > 1 and db_path is not None:
            _backup_db(db_path)
        # Execute each statement separately (executescript commits implicitly)
        conn.executescript(sql)
        # Post-SQL Python logic for specific migrations
        if version == 2:
            _apply_migration_2_alters(conn)
        if version == 3:
            _apply_migration_3_alters(conn)
        if version == 4:
            _apply_migration_4_alters(conn)
        if version == 5:
            _apply_migration_5_risk_mode_isolation(conn)
        if version == 6:
            _apply_migration_6_alters(conn)
        if version == 7:
            _apply_migration_7_alters(conn)
        if version == 8:
            _apply_migration_8_alters(conn)
        conn.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
            (version, datetime.datetime.now(datetime.timezone.utc).isoformat()),
        )
        conn.commit()

    return pending[-1][0]
