import sqlite3
from datetime import datetime, timezone

from crime_perp_lab.state.migrations import apply_migrations
from crime_perp_lab.risk.guards import (
    RiskConfig,
    RiskGuard,
    RiskState,
    is_paused,
    load_risk_state_from_db,
    request_pause,
    sync_risk_state_to_db,
)
from crime_perp_lab.state.store import StateStore


# ---------------------------------------------------------------------------
# request_pause / is_paused (naked-position safety latch)
# ---------------------------------------------------------------------------

def test_request_pause_latches_and_is_detected(tmp_path):
    assert is_paused(tmp_path) == (False, "")
    request_pause(tmp_path, "naked_position TESTUSDT")
    paused, reason = is_paused(tmp_path)
    assert paused is True
    assert reason == "manual_pause"
    assert (tmp_path / "PAUSE").exists()


def test_request_pause_is_idempotent_and_appends(tmp_path):
    assert request_pause(tmp_path, "first reason") is True
    assert request_pause(tmp_path, "second reason") is True
    # Still paused, and the operator's context is preserved (both appended).
    assert is_paused(tmp_path)[0] is True
    body = (tmp_path / "PAUSE").read_text()
    assert "first reason" in body
    assert "second reason" in body


def test_request_pause_returns_false_when_unwritable(tmp_path):
    # data_dir under a regular file -> mkdir/open fails; must report failure so
    # the caller falls back to an in-memory hard stop rather than assuming the
    # scanner is halted.
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    bad_dir = blocker / "sub"
    assert request_pause(bad_dir, "cannot write") is False


# ---------------------------------------------------------------------------
# Plan H: per-symbol concurrent position cap
# ---------------------------------------------------------------------------


def _can_open(guard: RiskGuard, state: RiskState, symbol: str = "TESTUSDT"):
    """Shorthand for the common can_open call shape."""
    return guard.can_open(
        symbol=symbol, notional_usd=100.0, depth_usd=100_000.0,
        estimated_slippage_bps=20.0, has_missing_data=False,
        current_bar_index=10_000,  # large so symbol_cooldown is irrelevant
        state=state,
    )


def test_per_symbol_cap_first_entry_allowed() -> None:
    """Empty state passes the per-symbol gate (0 < 1)."""
    guard = RiskGuard(RiskConfig(max_open_positions_per_symbol=1))
    state = RiskState()
    decision = _can_open(guard, state)
    assert decision.allowed
    assert "max_open_positions_per_symbol" not in decision.reasons


def test_per_symbol_cap_blocks_second_entry_default_one() -> None:
    """With default cap=1, a second open on the same symbol is rejected.

    This is the Plan H core behavior: BSBUSDT in the 05-19 → 05-24 window
    accumulated 21 positions with up to 4 concurrent — when the symbol
    rallied back, the whole stack lost together. Cap=1 forces serial.
    """
    guard = RiskGuard(RiskConfig(max_open_positions_per_symbol=1))
    state = RiskState()
    guard.register_open(state, "TESTUSDT", current_bar_index=1)

    decision = _can_open(guard, state)
    assert not decision.allowed
    assert "max_open_positions_per_symbol" in decision.reasons


def test_per_symbol_cap_does_not_block_different_symbol() -> None:
    """The per-symbol gate is scoped per symbol, not global.

    Global max_open_positions still enforces the overall cap; the per-symbol
    one only blocks repeats of the SAME symbol.
    """
    guard = RiskGuard(RiskConfig(max_open_positions_per_symbol=1))
    state = RiskState()
    guard.register_open(state, "AAAUSDT", current_bar_index=1)

    decision = _can_open(guard, state, symbol="BBBUSDT")
    assert decision.allowed


def test_per_symbol_cap_respects_higher_limit() -> None:
    """When the operator sets the cap to N > 1, exactly N concurrent are
    allowed before the gate fires. Validates the comparison uses >= cap."""
    guard = RiskGuard(RiskConfig(max_open_positions_per_symbol=2))
    state = RiskState()

    # 1 of 2 open → second allowed
    guard.register_open(state, "TESTUSDT", current_bar_index=1)
    assert _can_open(guard, state).allowed

    # 2 of 2 open → third blocked
    guard.register_open(state, "TESTUSDT", current_bar_index=2)
    decision = _can_open(guard, state)
    assert not decision.allowed
    assert "max_open_positions_per_symbol" in decision.reasons


def test_per_symbol_cap_releases_on_register_close() -> None:
    """Closing a position must free its slot so the next entry is allowed.

    The grip on the symbol is bound to open_positions_by_symbol[sym], which
    register_close decrements (and drops to 0 → key removed).
    """
    guard = RiskGuard(RiskConfig(max_open_positions_per_symbol=1))
    state = RiskState()
    guard.register_open(state, "TESTUSDT", current_bar_index=1)
    assert not _can_open(guard, state).allowed

    guard.register_close(state, "TESTUSDT", realized_pnl_usd=-1.0)
    # Slot freed — second open is allowed again (modulo cooldown, which is
    # neutralized by current_bar_index=10_000 in the helper).
    assert _can_open(guard, state).allowed


def test_risk_guard_rejects_thin_depth() -> None:
    guard = RiskGuard(RiskConfig(min_depth_usd=20_000.0))
    decision = guard.can_open(
        symbol="TESTUSDT",
        notional_usd=100.0,
        depth_usd=5_000.0,
        estimated_slippage_bps=20.0,
        has_missing_data=False,
        current_bar_index=5,
        state=RiskState(),
    )
    assert not decision.allowed
    assert "insufficient_depth" in decision.reasons


def test_register_close_tracks_consecutive_losses() -> None:
    guard = RiskGuard()
    state = RiskState()
    guard.register_open(state, "TESTUSDT", 1)
    guard.register_close(state, "TESTUSDT", -10.0)
    assert state.daily_realized_pnl_usd == -10.0
    assert state.consecutive_losses == 1


# ---------------------------------------------------------------------------
# Red 3: trade_count tracking
# ---------------------------------------------------------------------------


def test_register_open_increments_trade_count() -> None:
    guard = RiskGuard()
    state = RiskState()
    assert state.trade_count == 0
    guard.register_open(state, "TESTUSDT", 1)
    assert state.trade_count == 1
    guard.register_open(state, "OTHERUSDT", 2)
    assert state.trade_count == 2


def test_register_close_does_not_decrement_trade_count() -> None:
    """trade_count is monotonic per day — close must not roll it back."""
    guard = RiskGuard()
    state = RiskState()
    guard.register_open(state, "TESTUSDT", 1)
    guard.register_close(state, "TESTUSDT", 5.0)
    assert state.trade_count == 1


def test_sync_and_load_risk_state_round_trips_trade_count(tmp_path) -> None:
    store = StateStore(tmp_path / "risk.db")
    now_iso = datetime.now(timezone.utc).isoformat()
    date_str = "2026-04-18"

    state = RiskState(
        daily_realized_pnl_usd=12.5,
        consecutive_losses=2,
        trade_count=7,
    )

    # Make sure today's row exists, then sync our state in.
    store.get_or_create_risk_daily(date_str, "paper", now_iso)
    sync_risk_state_to_db(store, state, date_str, "paper", now_iso)

    row = store.conn.execute(
        "SELECT pnl_usd, consecutive_losses, trade_count, total_open_positions "
        "FROM risk_daily WHERE date=? AND mode=?",
        (date_str, "paper"),
    ).fetchone()
    assert row["trade_count"] == 7
    assert row["pnl_usd"] == 12.5
    assert row["consecutive_losses"] == 2

    loaded = load_risk_state_from_db(store, date_str, "paper", now_iso)
    assert loaded.trade_count == 7
    assert loaded.daily_realized_pnl_usd == 12.5
    assert loaded.consecutive_losses == 2

    store.close()


def test_load_risk_state_defaults_trade_count_for_legacy_rows(tmp_path) -> None:
    """Existing rows where trade_count was never written keep DEFAULT 0."""
    store = StateStore(tmp_path / "risk2.db")
    now_iso = datetime.now(timezone.utc).isoformat()
    date_str = "2026-04-17"
    store.get_or_create_risk_daily(date_str, "paper", now_iso)
    # Simulate pre-fix sync (no trade_count key).
    store.update_risk_daily(date_str, "paper", {
        "pnl_usd": 1.0,
        "consecutive_losses": 0,
        "total_open_positions": 0,
        "updated_at": now_iso,
    })
    state = load_risk_state_from_db(store, date_str, "paper", now_iso)
    assert state.trade_count == 0
    assert state.daily_realized_pnl_usd == 1.0
    store.close()


def test_risk_daily_mode_isolation(tmp_path) -> None:
    store = StateStore(tmp_path / "risk_mode.db")
    now_iso = datetime.now(timezone.utc).isoformat()
    store.get_or_create_risk_daily("2026-04-19", "paper", now_iso)
    store.update_risk_daily("2026-04-19", "paper", {"pnl_usd": -50.0, "updated_at": now_iso})
    live = load_risk_state_from_db(store, "2026-04-19", "live", now_iso)
    assert live.daily_realized_pnl_usd == 0.0
    store.close()


def test_risk_daily_consecutive_losses_isolated(tmp_path) -> None:
    store = StateStore(tmp_path / "risk_losses.db")
    now_iso = datetime.now(timezone.utc).isoformat()
    store.get_or_create_risk_daily("2026-04-19", "paper", now_iso)
    store.update_risk_daily(
        "2026-04-19", "paper",
        {"consecutive_losses": 3, "updated_at": now_iso},
    )
    live = load_risk_state_from_db(store, "2026-04-19", "live", now_iso)
    assert live.consecutive_losses == 0
    store.close()


def test_symbol_cooldown_mode_isolated(tmp_path) -> None:
    store = StateStore(tmp_path / "risk_cd.db")
    now_ms = 1_700_000_000_000
    store.set_symbol_cooldown("BTCUSDT", "paper", now_ms + 60_000, "paper_test")
    assert store.is_symbol_cooled_down("BTCUSDT", "paper", now_ms + 1_000)
    assert not store.is_symbol_cooled_down("BTCUSDT", "live", now_ms + 1_000)
    store.close()


def test_get_cumulative_pnl_mode_filter(tmp_path) -> None:
    store = StateStore(tmp_path / "risk_pnl.db")
    now_iso = datetime.now(timezone.utc).isoformat()
    for date_str, mode, pnl in [
        ("2026-04-19", "paper", -12.5),
        ("2026-04-20", "live", 7.25),
        ("2026-04-21", "live", 2.75),
    ]:
        store.get_or_create_risk_daily(date_str, mode, now_iso)
        store.update_risk_daily(date_str, mode, {"pnl_usd": pnl, "updated_at": now_iso})
    assert store.get_cumulative_realized_pnl("paper") == -12.5
    assert store.get_cumulative_realized_pnl("live") == 10.0
    store.close()


def test_get_open_positions_mode_filter(tmp_path) -> None:
    store = StateStore(tmp_path / "risk_openpos.db")
    base = {
        "opened_at": "2026-04-19T00:00:00Z",
        "symbol": "BTCUSDT",
        "strategy_id": "s",
        "side": "short",
        "entry_price": 100.0,
        "notional_usd": 50.0,
        "trail_state": "INACTIVE",
        "lowest_price_since_entry": 100.0,
        "signal_id": 1,
    }
    store.conn.execute(
        "INSERT INTO signal_log (id, created_at, symbol, strategy_id, impl_version, config_hash, timeframe, bar_close_time, signal_state) "
        "VALUES (1,'2026-04-19T00:00:00Z','BTCUSDT','s','1','cfg','30m',1,'FILLED')"
    )
    store.insert_position({**base, "mode": "paper"})
    store.insert_position({**base, "signal_id": 1, "mode": "live"})
    assert len(store.get_open_positions(mode="paper")) == 1
    assert len(store.get_open_positions(mode="live")) == 1
    assert len(store.get_open_positions()) == 2
    store.close()


def test_load_risk_state_passes_mode(tmp_path) -> None:
    store = StateStore(tmp_path / "risk_mode_pass.db")
    now_iso = datetime.now(timezone.utc).isoformat()
    store.get_or_create_risk_daily("2026-04-19", "paper", now_iso)
    store.update_risk_daily("2026-04-19", "paper", {"pnl_usd": -10.0, "updated_at": now_iso})
    store.get_or_create_risk_daily("2026-04-19", "live", now_iso)
    store.update_risk_daily("2026-04-19", "live", {"pnl_usd": 5.0, "updated_at": now_iso})
    assert load_risk_state_from_db(store, "2026-04-19", "paper", now_iso).daily_realized_pnl_usd == -10.0
    assert load_risk_state_from_db(store, "2026-04-19", "live", now_iso).daily_realized_pnl_usd == 5.0
    store.close()


def test_migration_5_backfills_paper(tmp_path) -> None:
    db = tmp_path / "mig5_backfill.db"
    store = StateStore(db)
    store.close()
    conn = sqlite3.connect(str(db))
    conn.execute("DROP TABLE risk_daily")
    conn.execute("DROP TABLE risk_symbol_cooldown")
    conn.execute("DELETE FROM schema_version WHERE version >= 5")
    conn.executescript(
        """
        CREATE TABLE risk_daily (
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
        CREATE TABLE risk_symbol_cooldown (
            symbol TEXT NOT NULL PRIMARY KEY,
            cooldown_until INTEGER NOT NULL,
            reason TEXT
        );
        INSERT INTO risk_daily (date, pnl_usd, updated_at) VALUES ('2026-04-19', -12.5, '2026-04-19T00:00:00Z');
        INSERT INTO risk_symbol_cooldown (symbol, cooldown_until, reason) VALUES ('BTCUSDT', 123, 'x');
        """
    )
    conn.commit()
    apply_migrations(conn, db)
    row = conn.execute("SELECT mode, pnl_usd FROM risk_daily WHERE date='2026-04-19'").fetchone()
    cd = conn.execute("SELECT mode, cooldown_until FROM risk_symbol_cooldown WHERE symbol='BTCUSDT'").fetchone()
    assert row == ("paper", -12.5)
    assert cd == ("paper", 123)
    conn.close()


def test_migration_5_idempotent(tmp_path) -> None:
    db = tmp_path / "mig5_idempotent.db"
    store = StateStore(db)
    store.close()
    conn = sqlite3.connect(str(db))
    v1 = apply_migrations(conn, db)
    v2 = apply_migrations(conn, db)
    assert v1 == v2 == 8
    conn.close()


def test_migration_5_preserves_data(tmp_path) -> None:
    store = StateStore(tmp_path / "mig5_preserve.db")
    now_iso = datetime.now(timezone.utc).isoformat()
    store.get_or_create_risk_daily("2026-04-19", "paper", now_iso)
    store.update_risk_daily(
        "2026-04-19", "paper",
        {"pnl_usd": -7.0, "consecutive_losses": 2, "updated_at": now_iso},
    )
    row = store.conn.execute(
        "SELECT pnl_usd, consecutive_losses FROM risk_daily WHERE date=? AND mode=?",
        ("2026-04-19", "paper"),
    ).fetchone()
    assert row["pnl_usd"] == -7.0
    assert row["consecutive_losses"] == 2
    store.close()


def test_daily_loss_circuit_per_mode(tmp_path) -> None:
    store = StateStore(tmp_path / "risk_circuit.db")
    now_iso = datetime.now(timezone.utc).isoformat()
    store.get_or_create_risk_daily("2026-04-19", "paper", now_iso)
    store.update_risk_daily("2026-04-19", "paper", {"pnl_usd": -80.0, "updated_at": now_iso})
    paper = load_risk_state_from_db(store, "2026-04-19", "paper", now_iso)
    live = load_risk_state_from_db(store, "2026-04-19", "live", now_iso)
    guard = RiskGuard()
    assert not guard.can_open(
        symbol="BTCUSDT", notional_usd=50.0, depth_usd=20_000.0,
        estimated_slippage_bps=10.0, has_missing_data=False,
        current_bar_index=1, state=paper,
    ).allowed
    assert guard.can_open(
        symbol="BTCUSDT", notional_usd=50.0, depth_usd=20_000.0,
        estimated_slippage_bps=10.0, has_missing_data=False,
        current_bar_index=1, state=live,
    ).allowed
    store.close()
