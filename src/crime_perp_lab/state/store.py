"""SQLite-backed state store.

Single-writer, WAL mode.  All public methods are synchronous.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Optional, Sequence

from crime_perp_lab.state.migrations import apply_migrations


def _json_encode(obj: Any) -> str:
    """Canonical JSON encoding for SQLite TEXT columns."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class StateStore:
    """Thin wrapper around a single SQLite database.

    Provides helpers for the tables defined in ``migrations.py``.
    Higher-level orchestration (e.g. atomic signal-fill + position-insert)
    is done by callers using ``conn`` directly within a transaction.
    """

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(
            str(self.db_path),
            timeout=10,
            isolation_level="DEFERRED",
        )
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=10000")
        self.conn.row_factory = sqlite3.Row
        apply_migrations(self.conn, db_path=self.db_path)

    def close(self) -> None:
        self.conn.close()

    # -- market data helpers ------------------------------------------------

    def upsert_klines(self, rows: Sequence[dict[str, Any]]) -> int:
        """Bulk upsert kline rows.  Returns number of rows affected."""
        if not rows:
            return 0
        sql = """
            INSERT INTO md_klines (
                symbol, interval, open_time, open, high, low, close,
                volume, quote_volume, taker_buy_volume, taker_buy_quote_volume,
                close_time
            ) VALUES (
                :symbol, :interval, :open_time, :open, :high, :low, :close,
                :volume, :quote_volume, :taker_buy_volume, :taker_buy_quote_volume,
                :close_time
            ) ON CONFLICT(symbol, interval, open_time) DO UPDATE SET
                open=excluded.open, high=excluded.high, low=excluded.low,
                close=excluded.close, volume=excluded.volume,
                quote_volume=excluded.quote_volume,
                taker_buy_volume=excluded.taker_buy_volume,
                taker_buy_quote_volume=excluded.taker_buy_quote_volume,
                close_time=excluded.close_time
        """
        self.conn.executemany(sql, rows)
        count = len(rows)
        self.conn.commit()
        return count

    def upsert_funding_rates(self, rows: Sequence[dict[str, Any]]) -> int:
        if not rows:
            return 0
        sql = """
            INSERT INTO md_funding_rate (symbol, funding_time, funding_rate, mark_price)
            VALUES (:symbol, :funding_time, :funding_rate, :mark_price)
            ON CONFLICT(symbol, funding_time) DO UPDATE SET
                funding_rate=excluded.funding_rate, mark_price=excluded.mark_price
        """
        self.conn.executemany(sql, rows)
        self.conn.commit()
        return len(rows)

    def upsert_open_interest(self, rows: Sequence[dict[str, Any]]) -> int:
        if not rows:
            return 0
        sql = """
            INSERT INTO md_open_interest (
                symbol, interval, timestamp, sum_open_interest, sum_open_interest_value
            ) VALUES (
                :symbol, :interval, :timestamp, :sum_open_interest, :sum_open_interest_value
            ) ON CONFLICT(symbol, interval, timestamp) DO UPDATE SET
                sum_open_interest=excluded.sum_open_interest,
                sum_open_interest_value=excluded.sum_open_interest_value
        """
        self.conn.executemany(sql, rows)
        self.conn.commit()
        return len(rows)

    def upsert_taker_ratio(self, rows: Sequence[dict[str, Any]]) -> int:
        if not rows:
            return 0
        sql = """
            INSERT INTO md_taker_ratio (
                symbol, interval, timestamp, buy_sell_ratio, buy_vol, sell_vol
            ) VALUES (
                :symbol, :interval, :timestamp, :buy_sell_ratio, :buy_vol, :sell_vol
            ) ON CONFLICT(symbol, interval, timestamp) DO UPDATE SET
                buy_sell_ratio=excluded.buy_sell_ratio,
                buy_vol=excluded.buy_vol, sell_vol=excluded.sell_vol
        """
        self.conn.executemany(sql, rows)
        self.conn.commit()
        return len(rows)

    def upsert_long_short_ratio(self, rows: Sequence[dict[str, Any]]) -> int:
        if not rows:
            return 0
        sql = """
            INSERT INTO md_long_short_ratio (
                symbol, interval, timestamp, ratio_type,
                long_short_ratio, long_account, short_account
            ) VALUES (
                :symbol, :interval, :timestamp, :ratio_type,
                :long_short_ratio, :long_account, :short_account
            ) ON CONFLICT(symbol, interval, timestamp, ratio_type) DO UPDATE SET
                long_short_ratio=excluded.long_short_ratio,
                long_account=excluded.long_account,
                short_account=excluded.short_account
        """
        self.conn.executemany(sql, rows)
        self.conn.commit()
        return len(rows)

    def upsert_depth_snapshot(
        self,
        symbol: str,
        captured_at: int,
        bids: Any,
        asks: Any,
        *,
        capture_type: str = "periodic",
        bid_notional: Optional[float] = None,
        ask_notional: Optional[float] = None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO md_depth_snapshot (
                symbol, captured_at, capture_type, bids_json, asks_json,
                bid_notional, ask_notional
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol, captured_at, capture_type) DO UPDATE SET
                bids_json=excluded.bids_json, asks_json=excluded.asks_json,
                bid_notional=excluded.bid_notional, ask_notional=excluded.ask_notional
            """,
            (
                symbol, captured_at, capture_type,
                _json_encode(bids), _json_encode(asks),
                bid_notional, ask_notional,
            ),
        )
        self.conn.commit()

    # -- scanner cursor -----------------------------------------------------

    def update_cursor(self, symbol: str, endpoint: str, timeframe: str, ts: int) -> None:
        self.conn.execute(
            """
            INSERT INTO scanner_cursor (symbol, endpoint, timeframe, last_fetched_ts)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(symbol, endpoint, timeframe) DO UPDATE SET
                last_fetched_ts=excluded.last_fetched_ts
            """,
            (symbol, endpoint, timeframe, ts),
        )
        self.conn.commit()

    def get_cursor(self, symbol: str, endpoint: str, timeframe: str) -> Optional[int]:
        row = self.conn.execute(
            "SELECT last_fetched_ts FROM scanner_cursor WHERE symbol=? AND endpoint=? AND timeframe=?",
            (symbol, endpoint, timeframe),
        ).fetchone()
        return row[0] if row else None

    # -- signal log ---------------------------------------------------------

    def _signal_log_key(self, data: dict[str, Any]) -> tuple[Any, ...]:
        return (
            data["symbol"],
            data["strategy_id"],
            data["config_hash"],
            data["impl_version"],
            data["timeframe"],
            data["bar_close_time"],
        )

    def insert_signal_if_absent(self, data: dict[str, Any]) -> tuple[int, bool]:
        """Insert a signal_log row if absent.

        Returns ``(signal_id, inserted)`` where ``inserted`` is ``False`` when
        the unique signal key already exists and the existing row id is
        returned. This makes signal registration idempotent under repeated
        evaluations of the same closed bar.
        """
        if "reason_codes" in data and not isinstance(data["reason_codes"], str):
            data = {**data, "reason_codes": _json_encode(data["reason_codes"])}
        # Record-only strength features (migration v7). Default to NULL / 0 so
        # callers that don't supply them (older paths, tests) still bind cleanly.
        data = {**data}
        data.setdefault("qvol_ratio", None)
        data.setdefault("pump_pct", None)
        data.setdefault("pullback_pct", None)
        data.setdefault("strong_signal", 0)
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO signal_log (
                created_at, scan_cycle_id, symbol, strategy_id, impl_version,
                config_hash, timeframe, bar_close_time, target_fill_bar_open_time,
                signal_state, entry_price_expected, regime_score, reason_codes,
                depth_estimated, qvol_ratio, pump_pct, pullback_pct, strong_signal
            ) VALUES (
                :created_at, :scan_cycle_id, :symbol, :strategy_id, :impl_version,
                :config_hash, :timeframe, :bar_close_time, :target_fill_bar_open_time,
                :signal_state, :entry_price_expected, :regime_score, :reason_codes,
                :depth_estimated, :qvol_ratio, :pump_pct, :pullback_pct, :strong_signal
            )
            """,
            data,
        )
        if cur.rowcount == 1:
            return int(cur.lastrowid), True

        row = self.conn.execute(
            """
            SELECT id FROM signal_log
            WHERE symbol=? AND strategy_id=? AND config_hash=?
              AND impl_version=? AND timeframe=? AND bar_close_time=?
            """,
            self._signal_log_key(data),
        ).fetchone()
        if row is None:
            raise RuntimeError("signal_log INSERT OR IGNORE returned no row and no existing match")
        return int(row[0]), False

    def insert_signal(self, data: dict[str, Any]) -> int:
        """Insert a signal_log row. Returns the new or existing row id."""
        signal_id, _ = self.insert_signal_if_absent(data)
        # Don't commit here — caller manages the transaction boundary
        return signal_id

    def update_signal_state(
        self,
        signal_id: int,
        new_state: str,
        *,
        entry_price_actual: Optional[float] = None,
        rejection_reason: Optional[str] = None,
        fill_gap_bps: Optional[float] = None,
    ) -> None:
        sets = ["signal_state=?"]
        params: list[Any] = [new_state]
        if entry_price_actual is not None:
            sets.append("entry_price_actual=?")
            params.append(entry_price_actual)
        if rejection_reason is not None:
            sets.append("rejection_reason=?")
            params.append(rejection_reason)
        if fill_gap_bps is not None:
            sets.append("fill_gap_bps=?")
            params.append(fill_gap_bps)
        params.append(signal_id)
        self.conn.execute(
            f"UPDATE signal_log SET {', '.join(sets)} WHERE id=?",
            params,
        )
        # Don't commit — caller manages transaction

    # -- position log -------------------------------------------------------

    def insert_position(self, data: dict[str, Any]) -> int:
        # Provide defaults for strategy-param columns (backward compat with
        # callers that pre-date migration 3).
        data.setdefault("stop_loss_pct", None)
        data.setdefault("trail_rebound_pct", None)
        data.setdefault("max_hold_bars", None)
        data.setdefault("arm_threshold_pct", None)
        data.setdefault("executed_qty", None)   # exchange-confirmed open size (live only)
        # Audit-chain: persist the open client_order_id so position_log rows can
        # be joined back to execution_attempt_log without scanning by signal_id.
        # Paper mode has no coid and leaves this NULL; live mode passes the
        # exchange-confirmed coid from LiveOrderResult.client_order_id.
        data.setdefault("client_order_id_open", None)
        cur = self.conn.execute(
            """
            INSERT INTO position_log (
                signal_id, opened_at, symbol, strategy_id, side,
                entry_price, notional_usd, mode, trail_state,
                lowest_price_since_entry,
                stop_loss_pct, trail_rebound_pct, max_hold_bars, arm_threshold_pct,
                executed_qty, client_order_id_open
            ) VALUES (
                :signal_id, :opened_at, :symbol, :strategy_id, :side,
                :entry_price, :notional_usd, :mode, :trail_state,
                :lowest_price_since_entry,
                :stop_loss_pct, :trail_rebound_pct, :max_hold_bars, :arm_threshold_pct,
                :executed_qty, :client_order_id_open
            )
            """,
            data,
        )
        return cur.lastrowid  # type: ignore[return-value]

    def update_position_close(
        self,
        position_id: int,
        *,
        closed_at: str,
        exit_price: float,
        exit_reason: str,
        pnl_price_usd: float,
        funding_cost_usd: float,
        slippage_cost_usd: float,
        fee_cost_usd: float,
        pnl_total_usd: float,
        client_order_id_close: Optional[str] = None,
        funding_reconciled: bool = True,
        funding_reconciliation_error: Optional[str] = None,
    ) -> None:
        # client_order_id_close is optional so paper mode (which has no coid)
        # leaves the column NULL. Live mode passes LiveOrderResult.client_order_id
        # from the close attempt to complete the audit chain.
        self.conn.execute(
            """
            UPDATE position_log SET
                closed_at=?, exit_price=?, exit_reason=?,
                pnl_price_usd=?, funding_cost_usd=?, slippage_cost_usd=?,
                fee_cost_usd=?, pnl_total_usd=?,
                client_order_id_close=COALESCE(?, client_order_id_close),
                funding_reconciled=?,
                funding_reconciled_at=CASE WHEN ? THEN ? ELSE NULL END,
                funding_reconciliation_error=?
            WHERE id=?
            """,
            (
                closed_at, exit_price, exit_reason,
                pnl_price_usd, funding_cost_usd, slippage_cost_usd,
                fee_cost_usd, pnl_total_usd,
                client_order_id_close,
                int(funding_reconciled),
                int(funding_reconciled),
                closed_at,
                funding_reconciliation_error,
                position_id,
            ),
        )

    def update_position_trail(
        self,
        position_id: int,
        *,
        trail_state: str,
        lowest_price_since_entry: Optional[float] = None,
        highest_unrealized_pnl_pct: Optional[float] = None,
        last_processed_bar_ts: Optional[int] = None,
        bars_since_new_low: Optional[int] = None,
    ) -> None:
        sets = ["trail_state=?"]
        params: list[Any] = [trail_state]
        if lowest_price_since_entry is not None:
            sets.append("lowest_price_since_entry=?")
            params.append(lowest_price_since_entry)
        if highest_unrealized_pnl_pct is not None:
            sets.append("highest_unrealized_pnl_pct=?")
            params.append(highest_unrealized_pnl_pct)
        if last_processed_bar_ts is not None:
            sets.append("last_processed_bar_ts=?")
            params.append(last_processed_bar_ts)
        if bars_since_new_low is not None:
            sets.append("bars_since_new_low=?")
            params.append(bars_since_new_low)
        params.append(position_id)
        self.conn.execute(
            f"UPDATE position_log SET {', '.join(sets)} WHERE id=?",
            params,
        )

    # -- risk ---------------------------------------------------------------

    def get_or_create_risk_daily(
        self, date_str: str, mode: str, now_iso: str
    ) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM risk_daily WHERE date=? AND mode=?", (date_str, mode)
        ).fetchone()
        if row:
            return dict(row)
        self.conn.execute(
            """
            INSERT INTO risk_daily (date, mode, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(date, mode) DO NOTHING
            """,
            (date_str, mode, now_iso),
        )
        row = self.conn.execute(
            "SELECT * FROM risk_daily WHERE date=? AND mode=?", (date_str, mode)
        ).fetchone()
        return dict(row)

    def update_risk_daily(self, date_str: str, mode: str, updates: dict[str, Any]) -> None:
        if not updates:
            return
        sets = [f"{k}=?" for k in updates]
        params = list(updates.values())
        params.extend([date_str, mode])
        self.conn.execute(
            f"UPDATE risk_daily SET {', '.join(sets)} WHERE date=? AND mode=?",
            params,
        )

    def set_symbol_cooldown(
        self, symbol: str, mode: str, cooldown_until: int, reason: str
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO risk_symbol_cooldown (symbol, mode, cooldown_until, reason)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(symbol, mode) DO UPDATE SET
                cooldown_until=excluded.cooldown_until, reason=excluded.reason
            """,
            (symbol, mode, cooldown_until, reason),
        )
        self.conn.commit()

    def is_symbol_cooled_down(self, symbol: str, mode: str, now_ms: int) -> bool:
        row = self.conn.execute(
            "SELECT cooldown_until FROM risk_symbol_cooldown WHERE symbol=? AND mode=?",
            (symbol, mode),
        ).fetchone()
        if not row:
            return False
        return now_ms < row[0]

    # -- queries ------------------------------------------------------------

    def get_cumulative_realized_pnl(self, mode: str) -> float:
        """Sum of pnl_usd across risk_daily rows for the given mode.

        Used by the equity-pct sizing model to compute current virtual equity:
            equity = initial_equity + get_cumulative_realized_pnl()
        """
        row = self.conn.execute(
            "SELECT COALESCE(SUM(pnl_usd), 0.0) FROM risk_daily WHERE mode=?",
            (mode,),
        ).fetchone()
        return float(row[0]) if row else 0.0

    def get_pending_signals(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM signal_log WHERE signal_state='PENDING'"
        ).fetchall()
        return [dict(r) for r in rows]

    def get_open_positions(self, mode: Optional[str] = None) -> list[dict[str, Any]]:
        if mode is None:
            rows = self.conn.execute(
                "SELECT * FROM position_log WHERE closed_at IS NULL"
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM position_log WHERE closed_at IS NULL AND mode=?",
                (mode,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_signal_by_id(self, signal_id: int) -> Optional[dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM signal_log WHERE id=?", (signal_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_position_by_id(self, position_id: int) -> Optional[dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM position_log WHERE id=?", (position_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_symbol_info(self, symbol: str) -> Optional[dict[str, Any]]:
        """Return symbol_info row as dict, or None if not in DB."""
        row = self.conn.execute(
            "SELECT * FROM symbol_info WHERE symbol=?", (symbol.upper(),)
        ).fetchone()
        return dict(row) if row else None

    def upsert_symbol_info_batch(self, rows: list[dict[str, Any]]) -> int:
        """Upsert multiple symbol_info rows atomically.

        Parses LOT_SIZE / PRICE_FILTER / MIN_NOTIONAL from exchangeInfo and
        stores per-symbol trading constraints used by compute_quantity().
        Returns number of rows inserted/updated.
        """
        if not rows:
            return 0
        for row in rows:
            self.conn.execute(
                """
                INSERT INTO symbol_info (
                    symbol, status, price_precision, quantity_precision,
                    tick_size, step_size, min_qty, min_notional, updated_at
                ) VALUES (
                    :symbol, :status, :price_precision, :quantity_precision,
                    :tick_size, :step_size, :min_qty, :min_notional, :updated_at
                ) ON CONFLICT(symbol) DO UPDATE SET
                    status=excluded.status,
                    price_precision=excluded.price_precision,
                    quantity_precision=excluded.quantity_precision,
                    tick_size=excluded.tick_size,
                    step_size=excluded.step_size,
                    min_qty=excluded.min_qty,
                    min_notional=excluded.min_notional,
                    updated_at=excluded.updated_at
                """,
                row,
            )
        self.conn.commit()
        return len(rows)

    def signal_exists(
        self,
        symbol: str,
        strategy_id: str,
        config_hash: str,
        impl_version: str,
        timeframe: str,
        bar_close_time: int,
    ) -> bool:
        """Check dedup key existence."""
        row = self.conn.execute(
            """
            SELECT 1 FROM signal_log
            WHERE symbol=? AND strategy_id=? AND config_hash=?
              AND impl_version=? AND timeframe=? AND bar_close_time=?
            """,
            (symbol, strategy_id, config_hash, impl_version, timeframe, bar_close_time),
        ).fetchone()
        return row is not None

    def load_klines(
        self,
        symbol: str,
        interval: str,
        *,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        """Load klines ordered by open_time ASC.

        When ``limit`` is provided, return the most recent ``limit`` rows
        within the requested time window, but still sort the final result in
        ascending order so downstream consumers see a normal time series.
        """
        conditions = ["symbol=?", "interval=?"]
        params: list[Any] = [symbol, interval]
        if start_time is not None:
            conditions.append("open_time>=?")
            params.append(start_time)
        if end_time is not None:
            conditions.append("open_time<=?")
            params.append(end_time)
        if limit is not None:
            sql = (
                f"SELECT * FROM ("
                f"SELECT * FROM md_klines WHERE {' AND '.join(conditions)} "
                f"ORDER BY open_time DESC LIMIT {limit}"
                f") AS recent ORDER BY open_time ASC"
            )
        else:
            sql = f"SELECT * FROM md_klines WHERE {' AND '.join(conditions)} ORDER BY open_time ASC"
        rows = self.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
