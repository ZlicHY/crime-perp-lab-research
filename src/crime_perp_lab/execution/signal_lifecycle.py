"""Shared signal lifecycle state machine.

Used by backtest and paper evaluation. Both delegate to this module for
consistent PENDING → FILLED / REJECTED / EXPIRED logic.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Protocol, Sequence

from crime_perp_lab.core.hashing import config_hash  # re-export for backward compat
from crime_perp_lab.domain.models import AlignedMarketFrame, PriceBar

# Defer SignalEvent import to avoid circular import
# signal_lifecycle uses SignalEvent only in type hints and runtime references
# We import it at module level but after signals.base no longer depends on us
from crime_perp_lab.signals.base import SignalEvent

# ---------------------------------------------------------------------------
# Interval helpers
# ---------------------------------------------------------------------------

_INTERVAL_MS = {
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
}


def interval_to_ms(interval: str) -> int:
    """Convert Binance interval string to milliseconds."""
    ms = _INTERVAL_MS.get(interval)
    if ms is None:
        raise ValueError(f"Unknown interval: {interval}")
    return ms


# Pre-fill adverse-gap reject for the public research model. If the next-bar
# open has already moved materially against the signal entry reference, the
# simulated fill is rejected. This fixed research assumption is documented
# here rather than controlled by an environment variable.
def _adverse_gap_threshold_bps() -> float:
    return 120.0


# ---------------------------------------------------------------------------
# FillProvider protocol
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FillResult:
    """Outcome of a fill attempt."""
    filled: bool
    fill_price: float = 0.0
    rejection_reason: str = ""
    depth_estimated: bool = False
    slippage_cost_usd: float = 0.0
    fee_cost_usd: float = 0.0


class FillProvider(Protocol):
    """Abstraction over how fills happen in backtest / paper / live."""

    def try_fill(
        self,
        signal: SignalEvent,
        target_bar: PriceBar,
        notional_usd: float,
    ) -> FillResult:
        """Attempt to fill *signal* on *target_bar*.

        Returns FillResult indicating success/failure.
        """
        ...


# ---------------------------------------------------------------------------
# Position tracking (in-memory, for lifecycle use)
# ---------------------------------------------------------------------------

@dataclass
class TrackedPosition:
    """In-memory position tracked by the lifecycle manager."""
    position_id: int
    signal_id: int
    symbol: str
    strategy_id: str
    side: str  # "short" / "long"
    entry_price: float
    notional_usd: float
    stop_loss_pct: float
    trail_rebound_pct: float
    max_hold_bars: int
    bars_held: int = 0
    trail_state: str = "INACTIVE"  # INACTIVE / ARMED / TRAILING
    lowest_price_since_entry: float = 0.0
    highest_unrealized_pnl_pct: float = 0.0
    mode: str = "backtest"
    entry_ts: int = 0

    # Exchange-confirmed open quantity (base asset, e.g. BTC for BTCUSDT).
    # Set from order.executed_qty on live fills.  0.0 = not known (paper / legacy).
    # Used by live close path to flatten the exact opened size, avoiding drift when
    # the open fill price differs from the signal reference price (step-size
    # rounding on a different price may produce a different quantity).
    executed_qty: float = 0.0

    # Config for trailing stop arming
    arm_threshold_pct: float = 0.01  # arm trailing when unrealized > 1%

    # Bars elapsed since lowest_price_since_entry last updated.
    # 0 = this bar made a new low. Used by tiered max_hold:
    # if still making recent new lows, position is working → extend hold.
    bars_since_new_low: int = 0

    # Last bar close_time evaluated for exits. Live scanner cycles can see the
    # same latest closed 30m bar multiple times before the next bar closes; exit
    # state must advance once per bar, not once per scan cycle.
    last_exit_eval_bar_close_time: int = 0

    # Plan G (2026-05-23): consecutive bars where unrealized_pnl_pct fell at or
    # below `_TRAIL_BREAKEVEN_FLOOR_PCT` while in TRAILING. Used to require N
    # consecutive bars (default 2) before firing trailing_breakeven, so a
    # single noisy close at the floor doesn't pull the rip cord on a position
    # that would have continued in our direction. Resets to 0 on any bar
    # where unrealized_pnl_pct is back above the floor.
    bars_below_breakeven_floor: int = 0

    # Long-side favorable-extreme tracking — mirror of lowest_price_since_entry /
    # bars_since_new_low. A long profits as price RISES, so its favorable extreme
    # is the highest price and "momentum" is a new high (phase_b_design §6). Unused
    # by short positions.
    highest_price_since_entry: float = 0.0
    bars_since_new_high: int = 0

    def __post_init__(self) -> None:
        if self.lowest_price_since_entry == 0.0:
            self.lowest_price_since_entry = self.entry_price
        if self.highest_price_since_entry == 0.0:
            self.highest_price_since_entry = self.entry_price


@dataclass(frozen=True)
class ExitDecision:
    """Result of checking whether a position should exit."""
    should_exit: bool
    exit_reason: str = ""
    exit_price: float = 0.0


def evaluate_intraminute_protection(
    pos: TrackedPosition,
    bar: PriceBar,
    *,
    profit_lock_pct: float = 0.003,
) -> tuple[ExitDecision, bool]:
    """Return a 1m safety decision without changing the 30m strategy state.

    The regular lifecycle remains responsible for alpha exits, trailing, and
    max-hold. This layer only catches a close-confirmed hard stop or prevents
    an already-armed winner from turning into a loss between 30m closes.
    """
    if not 0.0 <= profit_lock_pct < 1.0:
        raise ValueError("profit_lock_pct must be in [0, 1)")
    if pos.entry_price <= 0:
        return ExitDecision(False), False

    entry = pos.entry_price
    if pos.side == "short":
        hit_hard_stop = bar.close >= entry * (1.0 + pos.stop_loss_pct)
        intraminute_peak = (entry - bar.low) / entry
        profit_lock_armed = max(
            pos.highest_unrealized_pnl_pct, intraminute_peak,
        ) >= pos.arm_threshold_pct
        lost_profit_lock = (
            profit_lock_armed
            and bar.close >= entry * (1.0 - profit_lock_pct)
        )
    elif pos.side == "long":
        hit_hard_stop = bar.close <= entry * (1.0 - pos.stop_loss_pct)
        intraminute_peak = (bar.high - entry) / entry
        profit_lock_armed = max(
            pos.highest_unrealized_pnl_pct, intraminute_peak,
        ) >= pos.arm_threshold_pct
        lost_profit_lock = (
            profit_lock_armed
            and bar.close <= entry * (1.0 + profit_lock_pct)
        )
    else:
        return ExitDecision(False), False

    if hit_hard_stop:
        return ExitDecision(True, "intraminute_stop_loss", bar.close), profit_lock_armed
    if lost_profit_lock:
        return ExitDecision(True, "intraminute_profit_lock", bar.close), profit_lock_armed
    return ExitDecision(False), profit_lock_armed


# ---------------------------------------------------------------------------
# Pending signal tracking
# ---------------------------------------------------------------------------

@dataclass
class PendingSignal:
    """A signal waiting to be filled on the next bar.

    ``notional_usd`` and ``leverage`` are locked at signal-registration time
    (not at fill time) so that the exchange leverage written before the
    order matches the margin that was budgeted when risk was checked.  If
    equity drifts between PENDING and FILLED the original tier's numbers
    are honored for that single trade.
    """
    signal_id: int
    signal_event: SignalEvent
    config_hash: str
    impl_version: str
    timeframe: str
    bar_close_time: int
    target_fill_bar_open_time: int
    notional_usd: float
    leverage: int = 1
    tier_name: str = ""


# ---------------------------------------------------------------------------
# SignalLifecycle — the core orchestrator
# ---------------------------------------------------------------------------

class SignalLifecycle:
    """Manages signal → fill → position → exit across all modes.

    Callers drive the lifecycle by calling methods in order each bar:
    1. ``try_fill_pending()``    — attempt fills for pending signals
    2. ``check_exits()``         — check stop/trail/max_hold for open positions
    3. ``register_signal()``     — create new PENDING signals from strategy output
    """

    def __init__(
        self,
        fill_provider: FillProvider,
        *,
        dynamic_giveback_enabled: Optional[bool] = None,
        wide_stop_close_cat_enabled: Optional[bool] = None,
    ) -> None:
        self.fill_provider = fill_provider
        self.pending: dict[int, PendingSignal] = {}      # signal_id -> PendingSignal
        self.positions: dict[int, TrackedPosition] = {}   # position_id -> TrackedPosition
        # Config-gated dynamic high-peak giveback (default OFF). An explicit
        # bool may enable it for a declared research experiment.
        self.dynamic_giveback_enabled: bool = (
            False if dynamic_giveback_enabled is None else bool(dynamic_giveback_enabled)
        )
        # Config-gated wider-stop + close-confirm catastrophic (default OFF).
        # An explicit bool may enable it for a declared research experiment.
        self.wide_stop_close_cat_enabled: bool = (
            False if wide_stop_close_cat_enabled is None else bool(wide_stop_close_cat_enabled)
        )

    @property
    def pending_signals(self) -> dict[int, PendingSignal]:
        """Backward-compatible alias for older scanner/executor call sites."""
        return self.pending

    def register_signal(
        self,
        signal: SignalEvent,
        signal_id: int,
        config_hash_val: str,
        impl_version: str,
        timeframe: str,
        bar_close_time: int,
        notional_usd: float,
        leverage: int = 1,
        tier_name: str = "",
    ) -> PendingSignal:
        """Register a new PENDING signal. Returns the PendingSignal."""
        target_open = bar_close_time + 1  # next bar open_time = close_time + 1ms
        ps = PendingSignal(
            signal_id=signal_id,
            signal_event=signal,
            config_hash=config_hash_val,
            impl_version=impl_version,
            timeframe=timeframe,
            bar_close_time=bar_close_time,
            target_fill_bar_open_time=target_open,
            notional_usd=notional_usd,
            leverage=leverage,
            tier_name=tier_name,
        )
        self.pending[signal_id] = ps
        return ps

    def try_fill_pending(
        self,
        current_bar: PriceBar,
        now_ms: int,
    ) -> list[tuple[PendingSignal, FillResult]]:
        """Try to fill pending signals for *current_bar*'s symbol.

        Only signals whose symbol matches ``current_bar.symbol`` are
        considered.  Returns list of (PendingSignal, FillResult) for each
        attempted fill.
        Expired signals get FillResult(filled=False, rejection_reason="expired").
        """
        results: list[tuple[PendingSignal, FillResult]] = []
        to_remove: list[int] = []

        for sig_id, ps in list(self.pending.items()):
            # Only process signals for the bar's symbol
            if ps.signal_event.symbol != current_bar.symbol:
                continue

            # Check if this bar is the target fill bar
            if current_bar.open_time < ps.target_fill_bar_open_time:
                # Not yet the target bar — keep pending
                continue

            # Check expiry: if current bar open_time > target, expired
            interval_ms = interval_to_ms(ps.timeframe)
            if current_bar.open_time > ps.target_fill_bar_open_time + interval_ms:
                results.append((
                    ps,
                    FillResult(filled=False, rejection_reason="expired"),
                ))
                to_remove.append(sig_id)
                continue

            # Attempt fill
            fr = self.fill_provider.try_fill(
                ps.signal_event,
                current_bar,
                ps.notional_usd,
            )

            # Pre-fill adverse-gap reject (Plan ①): if the next-bar open has
            # already moved meaningfully against the signal's thesis, refuse the
            # fill here — before the simulated position is registered.
            # Adverse direction is side-aware: a SHORT's thesis is price falling,
            # so a fill ABOVE entry_reference is adverse; a LONG's thesis is price
            # rising, so a fill BELOW entry_reference is adverse. (A long that
            # gaps UP is a favorable entry and must NOT be rejected.) Backtest /
            # paper inherits the same rejection so offline metrics match the
            # declared research assumption.
            if fr.filled:
                threshold_bps = _adverse_gap_threshold_bps()
                ref = ps.signal_event.entry_reference
                if threshold_bps > 0 and ref > 0:
                    raw_bps = (fr.fill_price - ref) / ref * 10_000.0
                    adverse_bps = raw_bps if ps.signal_event.side == "short" else -raw_bps
                    if adverse_bps > threshold_bps:
                        fr = FillResult(
                            filled=False,
                            rejection_reason=f"adverse_gap_{int(adverse_bps)}bps",
                        )

            results.append((ps, fr))
            to_remove.append(sig_id)

        for sig_id in to_remove:
            del self.pending[sig_id]

        return results

    def add_position(self, pos: TrackedPosition) -> None:
        """Register a filled position for exit tracking."""
        self.positions[pos.position_id] = pos

    def check_exits(
        self,
        current_bar: PriceBar,
    ) -> list[tuple[TrackedPosition, ExitDecision]]:
        """Check exit conditions for positions matching *current_bar*'s symbol.

        Only positions whose symbol matches ``current_bar.symbol`` are
        evaluated.  Returns list of (position, ExitDecision) for those that
        should exit.
        """
        exits: list[tuple[TrackedPosition, ExitDecision]] = []

        for pos in list(self.positions.values()):
            if pos.symbol != current_bar.symbol:
                continue
            if current_bar.close_time <= pos.last_exit_eval_bar_close_time:
                continue
            decision = self._evaluate_exit(pos, current_bar)
            pos.last_exit_eval_bar_close_time = current_bar.close_time
            pos.bars_held += 1
            if decision.should_exit:
                exits.append((pos, decision))

        # Remove exited positions
        for pos, _ in exits:
            del self.positions[pos.position_id]

        return exits

    # ------------------------------------------------------------------
    # Chandelier-style trailing giveback (Plan D)
    # ------------------------------------------------------------------
    # Previous logic (Plan B) used a tiered rebound-from-intrabar-low, which
    # had two defects: (1) a single downside wick set an artificially deep
    # "low", so any normal bar above that wick fired trailing_stop; and (2)
    # the fixed tier table exited in the peak 1–3% band at or below break-
    # even, banking almost nothing.  Plan D replaces both with a proportional
    # giveback rule driven by *close-based* unrealized PnL:
    #
    #   exit when (peak_unrealized - current_unrealized) ≥ peak_unrealized * k
    #
    # where k = _TRAIL_GIVEBACK_RATIO (0.5).  Equivalently, exit when the
    # position has given back half of its best close-based profit.  Because
    # both peak and current are close-based, intrabar wicks don't trigger.
    # The minimum peak for firing is implicit: TRAILING is only reachable
    # after peak ≥ arm_threshold_pct, so the smallest possible trigger
    # point is arm_threshold / 2 — still strictly profitable after fees.
    _TRAIL_GIVEBACK_RATIO: float = 0.5

    # Dynamic high-peak giveback (config-gated via DYNAMIC_GIVEBACK_ENABLED,
    # default OFF). When OFF, `_giveback_ratio` returns `_TRAIL_GIVEBACK_RATIO`
    # unchanged (byte-identical flat-0.50 chandelier). When ON, the giveback
    # tightens once a position is a CONFIRMED big winner (peak>=20%); peak<20% is
    # untouched — structurally avoiding the disproven ratchet's modest-winner
    # mis-kill. Tiers (peak_threshold, ratio), checked high→low. Backtested
    # 2026-06-03 (+$30.88 reliable, zero super-waterfall mis-kill); see
    # docs/execution_roadmap.md "Open hypotheses". Not auto-enabled.
    _DYNAMIC_GIVEBACK_TIERS: tuple[tuple[float, float], ...] = (
        (0.50, 0.25),
        (0.30, 0.30),
        (0.20, 0.35),
    )

    # Break-even floor — Plan E. Once armed (peak ≥ arm_threshold_pct), never
    # let the trade close in the red. Live data (2026-04 first sample): 2/2
    # trailing_stop exits had peaks >3% but realized ≈ 0 or negative because
    # the close-to-close giveback check fires a bar LATE on meme-coin volatility.
    # Floor caps that leak: the moment unrealized PnL retreats below this pct
    # during TRAILING, we flatten at bar.close regardless of giveback.  0.3 %
    # leaves room for round-trip fees (~12 bps) + a slippage buffer (~18 bps).
    _TRAIL_BREAKEVEN_FLOOR_PCT: float = 0.003

    # Plan G (2026-05-23) — 1-bar grace before trailing_breakeven fires.
    # Empirical: 18 trailing_breakeven exits over 2026-05-19 → 05-23 had
    # 16/18 (89%) continue ≥3% in our direction within 15 bars after exit,
    # median favorable +8.80%. The floor was cutting positions on a single
    # noisy close-below-floor bar; requiring 2 consecutive bars lets a
    # single dip recover without triggering an exit. Backstop: chandelier
    # giveback (_TRAIL_GIVEBACK_RATIO) still fires whenever peak-to-current
    # giveback exceeds k × peak, so a real reversal still cuts the trade.
    _TRAIL_BREAKEVEN_GRACE_BARS: int = 2

    # Rebound-confirmation guard — Plan F. A giveback immediately after a new
    # low is often just a pause before continuation (the OPGUSDT 2026-04-24
    # case: small cover, then immediate dump). Require at least N bars without
    # a fresh low before honoring chandelier giveback. The break-even floor
    # above still exits immediately, so this only risks holding profitable
    # positions longer; it does not allow an armed trade to bleed red.
    _TRAIL_EXIT_CONFIRM_BARS_SINCE_LOW: int = 2

    # ------------------------------------------------------------------
    # Tiered max_hold (Plan C) — replaces the old flat "max_hold_bars cap".
    # ------------------------------------------------------------------
    # Flat max_hold=4 was cutting signals that were on-track but slow: meme
    # breakdowns often take 4–8 hours to develop, and a position at +0.9%
    # peak (just below the 1% arm threshold) is very different from one at
    # +0.2% peak. We replace the single cap with a 3-tier ladder keyed by
    # how close the position got to arming, plus a momentum bonus when
    # still making new lows, plus an absolute cap once ARMED/TRAILING so
    # zombie positions can't occupy a slot forever.
    #
    #   peak_progress = highest_unrealized_pnl_pct / arm_threshold_pct
    #     < 0.30     → cut early  (base * 0.75, floor 2 bars)  — dud signal
    #     0.30–0.70  → baseline   (base * 1.00)                — normal
    #     ≥ 0.70     → extend     (base * 2.00)                — almost armed
    #
    #   Momentum: if bars_since_new_low ≤ 1 (low updated this or last bar),
    #   add _MOMENTUM_EXTENSION_BARS — position is still working in our favor.
    #
    #   ARMED/TRAILING absolute cap: base * _ARMED_CAP_MULTIPLIER bars.
    _MAX_HOLD_DUD_MULT: float = 0.75
    _MAX_HOLD_MID_MULT: float = 1.0
    _MAX_HOLD_NEAR_MULT: float = 2.0
    _PROGRESS_TIER_DUD: float = 0.30   # peak / arm_threshold below this = dud
    _PROGRESS_TIER_NEAR: float = 0.70  # peak / arm_threshold above this = near-armed
    _MOMENTUM_LOOKBACK_BARS: int = 1   # new low within last N bars → extend
    _MOMENTUM_EXTENSION_BARS: int = 2
    _ARMED_CAP_MULTIPLIER: int = 12    # ARMED/TRAILING hard cap = base * 12
    # Stop-loss wick filter (Plan F, 2026-05): require bar.close to confirm
    # the stop, not just bar.high. Empirical: 12/13 stop_loss + max_hold exits
    # in the 04-29 → 05-05 window had >3% continuation in our direction
    # within 15 bars after exit — i.e. wick-trigger fills + stale max_hold
    # were prematurely cutting trades that subsequently ran. Catastrophic
    # backup at _CATASTROPHIC_STOP_MULT × stop_loss_pct still fires off
    # bar.high so a real squeeze isn't ignored.
    _CATASTROPHIC_STOP_MULT: float = 2.5
    # Config-gated wider-stop + close-confirm catastrophic (WIDE_STOP_CLOSE_CAT,
    # default OFF). When ON: the effective stop_loss_pct is widened by this delta
    # AND the catastrophic backup switches from a bar.high (wick) trigger to a
    # bar.close confirm, realizing at that close. Backtest 2026-06-16 (read-only,
    # validated): +1pp wider stop + close-confirm passed the pre-registered bar and
    # the concentration drill-down (stop_loss bucket +$23, tail-safe, winner-safe).
    # Default OFF is byte-identical to the pre-change wick-triggered stop.
    _WIDE_STOP_DELTA: float = 0.01
    # Max-hold trending grace (Plan F): defer max_hold_no_profit when the
    # position is still making intra-bar new lows within the grace window.
    # Backstop is _ARMED_CAP_MULTIPLIER (base × 12) which always fires.
    _MAX_HOLD_TRENDING_GRACE_BARS: int = 3

    @classmethod
    def _effective_max_hold(
        cls, pos: "TrackedPosition", *, bars_since_new_extreme: Optional[int] = None,
    ) -> int:
        """Compute the tiered max_hold for *pos* right now (INACTIVE path).

        Returns an integer bar count. Momentum bonus is additive on top of
        the tier multiplier; minimum floor is 2 bars so nothing instant-exits.

        ``bars_since_new_extreme`` defaults to the short ``bars_since_new_low``;
        the long mirror passes ``bars_since_new_high`` (favorable extreme flips).
        """
        base = max(1, pos.max_hold_bars)
        if pos.arm_threshold_pct > 0:
            progress = pos.highest_unrealized_pnl_pct / pos.arm_threshold_pct
        else:
            progress = 0.0

        if progress >= cls._PROGRESS_TIER_NEAR:
            mult = cls._MAX_HOLD_NEAR_MULT
        elif progress >= cls._PROGRESS_TIER_DUD:
            mult = cls._MAX_HOLD_MID_MULT
        else:
            mult = cls._MAX_HOLD_DUD_MULT

        effective = int(round(base * mult))
        bse = pos.bars_since_new_low if bars_since_new_extreme is None else bars_since_new_extreme
        if bse <= cls._MOMENTUM_LOOKBACK_BARS:
            effective += cls._MOMENTUM_EXTENSION_BARS
        return max(2, effective)

    def _giveback_ratio(self, peak: float) -> float:
        """Chandelier giveback ratio for the current running peak.

        OFF (default): always ``_TRAIL_GIVEBACK_RATIO`` (0.50) — byte-identical to
        the previous flat chandelier. ON: tightened for CONFIRMED big winners only
        (peak>=20%); peak<20% still gets 0.50, so modest winners are untouched.
        """
        if not self.dynamic_giveback_enabled:
            return self._TRAIL_GIVEBACK_RATIO
        for threshold, ratio in self._DYNAMIC_GIVEBACK_TIERS:
            if peak >= threshold:
                return ratio
        return self._TRAIL_GIVEBACK_RATIO

    def _evaluate_exit(
        self,
        pos: TrackedPosition,
        bar: PriceBar,
    ) -> ExitDecision:
        """Evaluate exit conditions for a short position.

        Exit priority (Plan A+C+D):
          1. ``stop_loss``         — hard stop on adverse move
          2. ``trailing_stop``     — chandelier giveback from close-based peak
                                      (when TRAILING, Plan D)
          3. ``max_hold_no_profit`` — tiered time cap when INACTIVE (Plan C)
          4. ``max_hold_armed_cap`` — absolute cap once ARMED/TRAILING to
                                      prevent zombie positions occupying a
                                      slot indefinitely (Plan C)
        """
        if pos.side == "long":
            return self._evaluate_exit_long(pos, bar)
        if pos.side != "short":
            raise ValueError(f"Only short/long positions supported, got {pos.side}")

        entry = pos.entry_price

        # Update lowest price tracking + bars_since_new_low counter (Plan C).
        # bars_since_new_low reflects bars elapsed since the last new low.
        if bar.low < pos.lowest_price_since_entry:
            pos.lowest_price_since_entry = bar.low
            pos.bars_since_new_low = 0
        else:
            pos.bars_since_new_low += 1

        # Unrealized PnL % (short: profit when price drops)
        unrealized_pnl_pct = (entry - bar.close) / entry
        if unrealized_pnl_pct > pos.highest_unrealized_pnl_pct:
            pos.highest_unrealized_pnl_pct = unrealized_pnl_pct

        # 1. Stop loss — close-confirmed (Plan F wick filter) + catastrophic
        #    backup. Skip on entry bar (bars_held == 0): entry is at bar.open,
        #    so checking the entry bar creates a look-ahead bias.
        #
        #    Two-tier: a normal stop requires bar.close to confirm (so a
        #    transient wick doesn't cut a position that recovers in the same
        #    bar), but an extreme intra-bar move (bar.high beyond
        #    _CATASTROPHIC_STOP_MULT × stop_loss_pct) still flattens
        #    immediately as a black-swan / squeeze guard.
        if self.wide_stop_close_cat_enabled:
            # ON: widen the stop by _WIDE_STOP_DELTA and require bar.close to
            # confirm the catastrophic backup (no wick trigger), realizing at
            # that confirming close.
            eff_stop = pos.stop_loss_pct + self._WIDE_STOP_DELTA
            stop_price = entry * (1.0 + eff_stop)
            catastrophic_price = entry * (
                1.0 + eff_stop * self._CATASTROPHIC_STOP_MULT
            )
            if pos.bars_held > 0:
                if bar.close >= catastrophic_price:
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="catastrophic_stop",
                        exit_price=bar.close,
                    )
                if bar.close >= stop_price:
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="stop_loss",
                        exit_price=bar.close,
                    )
        else:
            stop_price = entry * (1.0 + pos.stop_loss_pct)
            catastrophic_price = entry * (
                1.0 + pos.stop_loss_pct * self._CATASTROPHIC_STOP_MULT
            )
            if pos.bars_held > 0:
                if bar.high >= catastrophic_price:
                    max_slip = catastrophic_price * 1.005
                    exit_price = min(
                        (catastrophic_price + bar.high) / 2.0, max_slip
                    )
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="catastrophic_stop",
                        exit_price=exit_price,
                    )
                if bar.close >= stop_price:
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="stop_loss",
                        exit_price=bar.close,
                    )

        # 2. Trailing stop logic (checked BEFORE max_hold — Plan A).
        if pos.trail_state == "INACTIVE":
            if unrealized_pnl_pct >= pos.arm_threshold_pct:
                pos.trail_state = "ARMED"

        elif pos.trail_state == "ARMED":
            pos.trail_state = "TRAILING"

        elif pos.trail_state == "TRAILING":
            # Plan D chandelier: exit when we've given back k * peak of the
            # best close-based unrealized PnL. Uses close-based current and
            # peak throughout, so downside wicks can't artificially deepen
            # the reference and trigger on noise.
            peak = pos.highest_unrealized_pnl_pct
            giveback = peak - unrealized_pnl_pct
            # Plan E break-even floor + Plan G grace: once armed, don't let
            # the trade close below the fee/slip buffer — but only fire after
            # _TRAIL_BREAKEVEN_GRACE_BARS consecutive bars below the floor.
            # Single noisy close-below-floor bars were causing 89% of these
            # exits to fire prematurely (continuation analysis 2026-05-23:
            # 16/18 continued ≥3% in our direction, median +$8.80% — system
            # was bailing on positions that subsequently extended). Grace
            # counter resets to 0 on any bar back above floor.
            if unrealized_pnl_pct <= self._TRAIL_BREAKEVEN_FLOOR_PCT:
                pos.bars_below_breakeven_floor += 1
                if pos.bars_below_breakeven_floor >= self._TRAIL_BREAKEVEN_GRACE_BARS:
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="trailing_breakeven",
                        exit_price=bar.close,
                    )
            else:
                pos.bars_below_breakeven_floor = 0
            if peak > 0 and giveback >= peak * self._giveback_ratio(peak):
                if pos.bars_since_new_low >= self._TRAIL_EXIT_CONFIRM_BARS_SINCE_LOW:
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="trailing_stop",
                        exit_price=bar.close,
                    )

        # 3. Max hold (INACTIVE) — tiered by peak progress + momentum (Plan C),
        #    with Plan F trending grace: defer the cut while the position is
        #    still making new intra-bar lows within the grace window.
        if pos.trail_state == "INACTIVE":
            effective_max_hold = self._effective_max_hold(pos)
            if pos.bars_held >= effective_max_hold:
                if pos.bars_since_new_low > self._MAX_HOLD_TRENDING_GRACE_BARS:
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="max_hold_no_profit",
                        exit_price=bar.close,
                    )

        # 4. Armed cap — absolute upper bound regardless of trail_state.
        #    Plan F change: previously only applied to ARMED/TRAILING, but the
        #    trending-grace extension means an INACTIVE position making
        #    perpetual micro-new-lows could otherwise never exit. Cap fires
        #    for every state so the slot is always reclaimed eventually.
        armed_cap = max(pos.max_hold_bars, 1) * self._ARMED_CAP_MULTIPLIER
        if pos.bars_held >= armed_cap:
            return ExitDecision(
                should_exit=True,
                exit_reason="max_hold_armed_cap",
                exit_price=bar.close,
            )

        return ExitDecision(should_exit=False)

    def _evaluate_exit_long(
        self,
        pos: TrackedPosition,
        bar: PriceBar,
    ) -> ExitDecision:
        """Long mirror of ``_evaluate_exit`` (phase_b_design §6).

        Only the direction-specific projections flip vs short:
          * pnl = (close - entry)/entry          (profit when price RISES)
          * stop = entry * (1 - stop_loss_pct)   (below entry)
          * catastrophic triggers on bar.LOW     (vs short's high)
          * favorable extreme = highest price; momentum = new high
        The arming / chandelier giveback / tiered max_hold / armed-cap machinery
        is pnl-based and reused verbatim via the shared helpers + constants.

        NOTE (Q4): the Plan A–G constants are short-derived; the long desk must
        re-derive its own from long paper data. Reused here as a structural
        placeholder for the B.4 skeleton, not a tuned long exit policy.
        """
        entry = pos.entry_price

        # Favorable extreme = highest price; bars_since_new_high momentum (Plan C/F).
        if bar.high > pos.highest_price_since_entry:
            pos.highest_price_since_entry = bar.high
            pos.bars_since_new_high = 0
        else:
            pos.bars_since_new_high += 1

        # Unrealized PnL % (long: profit when price rises)
        unrealized_pnl_pct = (bar.close - entry) / entry
        if unrealized_pnl_pct > pos.highest_unrealized_pnl_pct:
            pos.highest_unrealized_pnl_pct = unrealized_pnl_pct

        # 1. Stop loss — close-confirmed (Plan F) + catastrophic backup on bar.low.
        if self.wide_stop_close_cat_enabled:
            # ON (long mirror): widen the stop and require bar.close to confirm
            # the catastrophic backup (no wick trigger on bar.low).
            eff_stop = pos.stop_loss_pct + self._WIDE_STOP_DELTA
            stop_price = entry * (1.0 - eff_stop)
            catastrophic_price = entry * (
                1.0 - eff_stop * self._CATASTROPHIC_STOP_MULT
            )
            if pos.bars_held > 0:
                if bar.close <= catastrophic_price:
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="catastrophic_stop",
                        exit_price=bar.close,
                    )
                if bar.close <= stop_price:
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="stop_loss",
                        exit_price=bar.close,
                    )
        else:
            stop_price = entry * (1.0 - pos.stop_loss_pct)
            catastrophic_price = entry * (
                1.0 - pos.stop_loss_pct * self._CATASTROPHIC_STOP_MULT
            )
            if pos.bars_held > 0:
                if bar.low <= catastrophic_price:
                    min_slip = catastrophic_price * 0.995
                    exit_price = max(
                        (catastrophic_price + bar.low) / 2.0, min_slip
                    )
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="catastrophic_stop",
                        exit_price=exit_price,
                    )
                if bar.close <= stop_price:
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="stop_loss",
                        exit_price=bar.close,
                    )

        # 2. Trailing stop logic (pnl-based — reused verbatim).
        if pos.trail_state == "INACTIVE":
            if unrealized_pnl_pct >= pos.arm_threshold_pct:
                pos.trail_state = "ARMED"
        elif pos.trail_state == "ARMED":
            pos.trail_state = "TRAILING"
        elif pos.trail_state == "TRAILING":
            peak = pos.highest_unrealized_pnl_pct
            giveback = peak - unrealized_pnl_pct
            if unrealized_pnl_pct <= self._TRAIL_BREAKEVEN_FLOOR_PCT:
                pos.bars_below_breakeven_floor += 1
                if pos.bars_below_breakeven_floor >= self._TRAIL_BREAKEVEN_GRACE_BARS:
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="trailing_breakeven",
                        exit_price=bar.close,
                    )
            else:
                pos.bars_below_breakeven_floor = 0
            if peak > 0 and giveback >= peak * self._giveback_ratio(peak):
                if pos.bars_since_new_high >= self._TRAIL_EXIT_CONFIRM_BARS_SINCE_LOW:
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="trailing_stop",
                        exit_price=bar.close,
                    )

        # 3. Max hold (INACTIVE) — tiered; trending grace uses new-HIGH momentum.
        if pos.trail_state == "INACTIVE":
            effective_max_hold = self._effective_max_hold(
                pos, bars_since_new_extreme=pos.bars_since_new_high
            )
            if pos.bars_held >= effective_max_hold:
                if pos.bars_since_new_high > self._MAX_HOLD_TRENDING_GRACE_BARS:
                    return ExitDecision(
                        should_exit=True,
                        exit_reason="max_hold_no_profit",
                        exit_price=bar.close,
                    )

        # 4. Armed cap — absolute upper bound regardless of trail_state.
        armed_cap = max(pos.max_hold_bars, 1) * self._ARMED_CAP_MULTIPLIER
        if pos.bars_held >= armed_cap:
            return ExitDecision(
                should_exit=True,
                exit_reason="max_hold_armed_cap",
                exit_price=bar.close,
            )

        return ExitDecision(should_exit=False)

    def expire_all_pending(self) -> list[PendingSignal]:
        """Force-expire all pending signals. Used at end of backtest."""
        expired = list(self.pending.values())
        self.pending.clear()
        return expired

    def close_all_positions(self, close_price: float) -> list[tuple[TrackedPosition, ExitDecision]]:
        """Force-close all open positions at *close_price*. Used at end of backtest."""
        results = []
        for pos in list(self.positions.values()):
            results.append((
                pos,
                ExitDecision(should_exit=True, exit_reason="end_of_data", exit_price=close_price),
            ))
        self.positions.clear()
        return results
