"""Risk guards — pre-trade checks + circuit breakers.

Phase 2 additions:
- DB-backed risk_daily integration
- BTC hysteresis circuit breaker (trigger >3% 5min drop, release <1.5% 30min max)
- PAUSE file check (data/PAUSE)
- Symbol cooldown via risk_symbol_cooldown table
"""

from __future__ import annotations

import datetime
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)


@dataclass
class RiskConfig:
    max_symbol_notional_usd: float = 300.0
    max_open_positions: int = 5
    # Plan H (2026-05-24): per-symbol concurrent position cap. Empirical:
    # 05-19 → 05-24 window had BSBUSDT accumulate 21 positions with median
    # re-entry gap 0.06h (3.6 min!), 17/20 gaps under 2h — i.e. up to 4
    # concurrent BSB shorts at once. When the symbol rallied back through
    # entries, all concurrent positions stopped out together (pos 214 BSB
    # max_hold −$7.16 on a single bar). Cap=1 forces serial entries per
    # symbol so a single bad squeeze doesn't take out a stack.
    max_open_positions_per_symbol: int = 1
    max_daily_loss_usd: float = 60.0
    max_consecutive_losses: int = 4
    max_estimated_slippage_bps: float = 90.0
    min_depth_usd: float = 15_000.0
    cooldown_bars: int = 2

    # BTC hysteresis
    btc_drop_trigger_pct: float = 3.0     # trigger if BTC 5min drop > 3%
    btc_release_pct: float = 1.5          # release if max 5min drop < 1.5% over 30min
    btc_max_pause_hours: float = 4.0      # max auto-pause duration


@dataclass
class RiskState:
    daily_realized_pnl_usd: float = 0.0
    consecutive_losses: int = 0
    trade_count: int = 0
    open_positions_by_symbol: dict[str, int] = field(default_factory=dict)
    last_entry_bar_by_symbol: dict[str, int] = field(default_factory=dict)

    @property
    def open_position_count(self) -> int:
        return sum(self.open_positions_by_symbol.values())


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    reasons: tuple[str, ...]


class RiskGuard:
    def __init__(self, config: Optional[RiskConfig] = None) -> None:
        self.config = config or RiskConfig()

    def can_open(
        self,
        *,
        symbol: str,
        notional_usd: float,
        depth_usd: Optional[float],
        estimated_slippage_bps: float,
        has_missing_data: bool,
        current_bar_index: int,
        state: RiskState,
    ) -> RiskDecision:
        reasons: list[str] = []
        cfg = self.config
        if has_missing_data:
            reasons.append("missing_required_data")
        if notional_usd > cfg.max_symbol_notional_usd:
            reasons.append("symbol_notional_limit")
        if state.open_position_count >= cfg.max_open_positions:
            reasons.append("max_open_positions")
        if (
            state.open_positions_by_symbol.get(symbol, 0)
            >= cfg.max_open_positions_per_symbol
        ):
            reasons.append("max_open_positions_per_symbol")
        if state.daily_realized_pnl_usd <= -cfg.max_daily_loss_usd:
            reasons.append("daily_loss_circuit_breaker")
        if state.consecutive_losses >= cfg.max_consecutive_losses:
            reasons.append("consecutive_loss_cooldown")
        if depth_usd is not None and depth_usd < cfg.min_depth_usd:
            reasons.append("insufficient_depth")
        if estimated_slippage_bps > cfg.max_estimated_slippage_bps:
            reasons.append("slippage_too_high")
        last_entry_bar = state.last_entry_bar_by_symbol.get(symbol)
        if last_entry_bar is not None and current_bar_index - last_entry_bar <= cfg.cooldown_bars:
            reasons.append("symbol_cooldown")
        return RiskDecision(allowed=not reasons, reasons=tuple(reasons))

    def register_open(self, state: RiskState, symbol: str, current_bar_index: int) -> None:
        state.open_positions_by_symbol[symbol] = state.open_positions_by_symbol.get(symbol, 0) + 1
        state.last_entry_bar_by_symbol[symbol] = current_bar_index
        state.trade_count += 1

    def register_close(self, state: RiskState, symbol: str, realized_pnl_usd: float) -> None:
        current = state.open_positions_by_symbol.get(symbol, 0)
        if current <= 1:
            state.open_positions_by_symbol.pop(symbol, None)
        else:
            state.open_positions_by_symbol[symbol] = current - 1
        state.daily_realized_pnl_usd += realized_pnl_usd
        if realized_pnl_usd < 0:
            state.consecutive_losses += 1
        else:
            state.consecutive_losses = 0


# ---------------------------------------------------------------------------
# BTC Hysteresis Circuit Breaker
# ---------------------------------------------------------------------------

@dataclass
class BTCCircuitBreaker:
    """BTC hysteresis-based circuit breaker.

    Trigger: BTC 5min price drop > btc_drop_trigger_pct%.
    Release: max 5min drop over last 30min < btc_release_pct%.
    Max auto-pause: btc_max_pause_hours → needs manual clear (delete data/BTC_CIRCUIT).
    """

    config: RiskConfig = field(default_factory=RiskConfig)
    data_dir: Path = field(default_factory=lambda: Path("data"))

    _active: bool = field(default=False, init=False)
    _triggered_at_ms: int = field(default=0, init=False)

    @property
    def circuit_file(self) -> Path:
        return self.data_dir / "BTC_CIRCUIT"

    @property
    def is_active(self) -> bool:
        return self._active or self.circuit_file.exists()

    def check_trigger(self, btc_bars_5min: list[dict[str, Any]], now_ms: int) -> bool:
        """Check if BTC 5min bars trigger the circuit breaker.

        Args:
            btc_bars_5min: Recent BTC 5min bars with 'open', 'close', 'open_time' keys.
            now_ms: Current server time.

        Returns True if circuit breaker should activate.
        """
        if not btc_bars_5min:
            return False

        # Check latest bar for trigger
        latest = btc_bars_5min[-1]
        drop_pct = (float(latest["open"]) - float(latest["close"])) / float(latest["open"]) * 100
        if drop_pct > self.config.btc_drop_trigger_pct:
            self._activate(now_ms)
            return True

        return False

    def check_release(self, btc_bars_5min: list[dict[str, Any]], now_ms: int) -> bool:
        """Check if conditions allow releasing the circuit breaker.

        Returns True if released.
        """
        if not self._active:
            return False

        # Check max auto-pause duration
        max_pause_ms = int(self.config.btc_max_pause_hours * 3_600_000)
        if now_ms - self._triggered_at_ms > max_pause_ms:
            # Exceeded max auto-pause → needs manual clear
            logger.warning(
                "BTC circuit breaker exceeded max auto-pause (%.1fh). "
                "Manual clear required: delete %s",
                self.config.btc_max_pause_hours, self.circuit_file,
            )
            return False

        # Check if max 5min drop over last 30min < release threshold
        # Need at least 6 bars (30min of 5min bars)
        recent = btc_bars_5min[-6:] if len(btc_bars_5min) >= 6 else btc_bars_5min
        max_drop = 0.0
        for bar in recent:
            drop = (float(bar["open"]) - float(bar["close"])) / float(bar["open"]) * 100
            max_drop = max(max_drop, drop)

        if max_drop < self.config.btc_release_pct:
            self._deactivate()
            return True

        return False

    def _activate(self, now_ms: int) -> None:
        self._active = True
        self._triggered_at_ms = now_ms
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.circuit_file.write_text(str(now_ms))
        logger.critical("BTC circuit breaker ACTIVATED at %d", now_ms)

    def _deactivate(self) -> None:
        self._active = False
        self._triggered_at_ms = 0
        if self.circuit_file.exists():
            self.circuit_file.unlink()
        logger.info("BTC circuit breaker released")


# ---------------------------------------------------------------------------
# Pause File Check
# ---------------------------------------------------------------------------

def is_paused(data_dir: Path) -> tuple[bool, str]:
    """Check if system is paused via file-based signals.

    Returns (paused, reason).
    Priority order per plan:
    1. DB unwritable (checked elsewhere)
    2. data/PAUSE
    3. data/BTC_CIRCUIT
    """
    pause_file = data_dir / "PAUSE"
    if pause_file.exists():
        return True, "manual_pause"

    circuit_file = data_dir / "BTC_CIRCUIT"
    if circuit_file.exists():
        return True, "btc_circuit_breaker"

    return False, ""


def request_pause(data_dir: Path, reason: str) -> bool:
    """Latch the manual-pause file so the scanner stops opening new positions
    on its next cycle. Used as a hard safety stop when a naked (unprotected)
    exchange position cannot be flattened or confirmed — we must never keep
    scanning while real capital sits without a native stop.

    Idempotent: appends the reason if the file already exists so we never
    clobber an operator's existing pause note, and always leaves PAUSE present.

    Returns True if the PAUSE file was durably written, False otherwise. A
    False return is a hard problem: the disk-based resume mechanism could not
    be latched, so the caller MUST fall back to an in-memory hard stop (and
    make it loud) rather than assume scanning is halted.
    """
    pause_file = data_dir / "PAUSE"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        line = f"{stamp} {reason}\n"
        with open(pause_file, "a") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
        logger.critical("PAUSE latched: %s", reason)
        return True
    except Exception:
        # Cannot latch the resume mechanism to disk — scream. The caller is
        # responsible for the in-memory hard stop; we must not report success.
        logger.exception("FAILED to write PAUSE file (%s): %s", pause_file, reason)
        return False


# ---------------------------------------------------------------------------
# DB-backed Risk State Sync
# ---------------------------------------------------------------------------

def load_risk_state_from_db(
    store: Any, date_str: str, mode: str, now_iso: str
) -> RiskState:
    """Load today's risk state from risk_daily table.

    Merges DB state with open positions count.
    """
    daily = store.get_or_create_risk_daily(date_str, mode, now_iso)
    store.conn.commit()

    open_positions = store.get_open_positions(mode=mode)
    positions_by_symbol: dict[str, int] = {}
    for pos in open_positions:
        sym = pos["symbol"]
        positions_by_symbol[sym] = positions_by_symbol.get(sym, 0) + 1

    return RiskState(
        daily_realized_pnl_usd=daily.get("pnl_usd", 0.0),
        consecutive_losses=daily.get("consecutive_losses", 0),
        trade_count=daily.get("trade_count", 0),
        open_positions_by_symbol=positions_by_symbol,
    )


def sync_risk_state_to_db(
    store: Any, state: RiskState, date_str: str, mode: str, now_iso: str
) -> None:
    """Persist current risk state back to risk_daily table."""
    store.update_risk_daily(date_str, mode, {
        "pnl_usd": state.daily_realized_pnl_usd,
        "consecutive_losses": state.consecutive_losses,
        "trade_count": state.trade_count,
        "total_open_positions": state.open_position_count,
        "updated_at": now_iso,
    })
    store.conn.commit()
