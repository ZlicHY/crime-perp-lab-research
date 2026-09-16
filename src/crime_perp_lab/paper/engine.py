from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence

from crime_perp_lab.domain.models import AlignedMarketFrame
from crime_perp_lab.execution.fill_provider import PaperFillProvider
from crime_perp_lab.execution.signal_lifecycle import (
    ExitDecision,
    SignalLifecycle,
    TrackedPosition,
    interval_to_ms,
)
from crime_perp_lab.execution.slippage import FillEstimate, ParticipationSlippageModel
from crime_perp_lab.risk.guards import RiskDecision, RiskGuard, RiskState
from crime_perp_lab.signals.base import SignalEvent, SignalStrategy


@dataclass
class PaperPosition:
    symbol: str
    strategy_id: str
    research_name: str
    entry_ts: int
    entry_bar_index: int
    entry_reference_price: float
    quantity: float
    notional_usd: float
    regime_score: float
    stop_loss_pct: float
    trail_rebound_pct: float
    max_hold_minutes: int
    reason_codes: tuple[str, ...]
    lowest_price_since_entry: float


@dataclass(frozen=True)
class SignalRejection:
    symbol: str
    strategy_id: str
    trigger_ts: int
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class PaperTradeRecord:
    symbol: str
    strategy_id: str
    research_name: str
    regime_score: float
    entry_ts: int
    exit_ts: int
    entry_reference_price: float
    exit_reference_price: float
    quantity: float
    theoretical_pnl_usd: float
    executable_pnl_usd: float
    estimated_impact_bps: float
    holding_minutes: float
    exit_reason: str
    reason_codes: tuple[str, ...]
    tradable: bool
    side: str = "short"  # "long" | "short" — disambiguates mixed long/short reports


@dataclass
class PaperTradingEngine:
    """Paper trading engine using SignalLifecycle for pending→fill semantics.

    Signals go PENDING at bar[i] close, fill at bar[i+1] open.
    """

    slippage_model: ParticipationSlippageModel
    risk_guard: RiskGuard
    position_notional_usd: float = 100.0
    state: RiskState = field(default_factory=RiskState)
    closed_trades: list[PaperTradeRecord] = field(default_factory=list)
    rejections: list[SignalRejection] = field(default_factory=list)

    # Internal lifecycle — created lazily
    _lifecycle: Optional[SignalLifecycle] = field(default=None, init=False, repr=False)
    _next_signal_id: int = field(default=1, init=False, repr=False)
    _next_position_id: int = field(default=1, init=False, repr=False)
    _signal_meta: dict = field(default_factory=dict, init=False, repr=False)

    @property
    def lifecycle(self) -> SignalLifecycle:
        if self._lifecycle is None:
            fill_provider = PaperFillProvider()
            self._lifecycle = SignalLifecycle(fill_provider=fill_provider)
        return self._lifecycle

    @property
    def open_positions(self) -> list[TrackedPosition]:
        return list(self.lifecycle.positions.values())

    def handle_signal(
        self,
        signal: SignalEvent,
        frame: AlignedMarketFrame,
        current_bar_index: int,
    ) -> bool:
        """Register a PENDING signal. Fill happens on next mark_to_market call."""
        has_missing_data = "missing_open_interest" in frame.notes and signal.strategy_id != "early_breakdown_short"
        risk_decision = self.risk_guard.can_open(
            symbol=signal.symbol,
            notional_usd=self.position_notional_usd,
            depth_usd=frame.book_depth_usd,
            estimated_slippage_bps=0.0,
            has_missing_data=has_missing_data,
            current_bar_index=current_bar_index,
            state=self.state,
        )
        if not risk_decision.allowed:
            self.rejections.append(
                SignalRejection(
                    symbol=signal.symbol,
                    strategy_id=signal.strategy_id,
                    trigger_ts=signal.trigger_ts,
                    reasons=risk_decision.reasons,
                )
            )
            return False

        bar = frame.price_bar
        sig_id = self._next_signal_id
        self._next_signal_id += 1

        self._signal_meta[sig_id] = {
            "signal": signal,
            "frame": frame,
            "bar_index": current_bar_index,
        }

        self.lifecycle.register_signal(
            signal=signal,
            signal_id=sig_id,
            config_hash_val="paper",
            impl_version="1",
            timeframe=bar.interval,
            bar_close_time=bar.close_time,
            notional_usd=self.position_notional_usd,
        )
        return True

    def mark_to_market(self, frame: AlignedMarketFrame, current_bar_index: int) -> list[PaperTradeRecord]:
        """Process fills and exits for the current bar."""
        closed_now: list[PaperTradeRecord] = []
        bar = frame.price_bar

        # 1. Try fill pending signals
        fill_results = self.lifecycle.try_fill_pending(bar, bar.open_time)
        for ps, fr in fill_results:
            if fr.filled:
                stop_loss_pct = float(ps.signal_event.metadata.get("stop_loss_pct", 0.01))
                trail_rebound_pct = float(ps.signal_event.metadata.get("trail_rebound_pct", 0.02))
                interval_ms = interval_to_ms(bar.interval)
                max_hold_bars = max(1, ps.signal_event.max_hold_minutes * 60_000 // interval_ms)

                pos = TrackedPosition(
                    position_id=self._next_position_id,
                    signal_id=ps.signal_id,
                    symbol=ps.signal_event.symbol,
                    strategy_id=ps.signal_event.strategy_id,
                    side=ps.signal_event.side,
                    entry_price=fr.fill_price,
                    notional_usd=ps.notional_usd,
                    stop_loss_pct=stop_loss_pct,
                    trail_rebound_pct=trail_rebound_pct,
                    max_hold_bars=max_hold_bars,
                    mode="paper",
                )
                self.lifecycle.add_position(pos)
                self.risk_guard.register_open(self.state, pos.symbol, current_bar_index)
                self._next_position_id += 1
            else:
                self.rejections.append(
                    SignalRejection(
                        symbol=ps.signal_event.symbol,
                        strategy_id=ps.signal_event.strategy_id,
                        trigger_ts=ps.signal_event.trigger_ts,
                        reasons=(fr.rejection_reason,),
                    )
                )

        # 2. Check exits
        exit_results = self.lifecycle.check_exits(bar)
        for pos, decision in exit_results:
            trade = self._make_trade_record(pos, frame, decision)
            closed_now.append(trade)
            self.closed_trades.append(trade)
            self.risk_guard.register_close(self.state, pos.symbol, trade.executable_pnl_usd)

        return closed_now

    def force_close_symbol(
        self,
        symbol: str,
        frame: AlignedMarketFrame,
        current_bar_index: int,
        reason: str = "end_of_backtest",
    ) -> list[PaperTradeRecord]:
        closed_now: list[PaperTradeRecord] = []
        # Close matching positions
        to_close = [p for p in self.lifecycle.positions.values() if p.symbol == symbol]
        for pos in to_close:
            decision = ExitDecision(should_exit=True, exit_reason=reason, exit_price=frame.close)
            trade = self._make_trade_record(pos, frame, decision)
            closed_now.append(trade)
            self.closed_trades.append(trade)
            self.risk_guard.register_close(self.state, pos.symbol, trade.executable_pnl_usd)
            del self.lifecycle.positions[pos.position_id]
        # Expire pending signals for this symbol
        to_expire = [sid for sid, ps in self.lifecycle.pending.items()
                     if ps.signal_event.symbol == symbol]
        for sid in to_expire:
            del self.lifecycle.pending[sid]
        return closed_now

    def _make_trade_record(
        self,
        pos: TrackedPosition,
        exit_frame: AlignedMarketFrame,
        decision: ExitDecision,
    ) -> PaperTradeRecord:
        quantity = pos.notional_usd / pos.entry_price if pos.entry_price > 0 else 0.0
        is_long = pos.side == "long"
        # PnL sign flips by side: short profits when exit < entry, long when exit > entry.
        theoretical_pnl = (
            (decision.exit_price - pos.entry_price) if is_long
            else (pos.entry_price - decision.exit_price)
        ) * quantity
        round_trip = (
            self.slippage_model.estimate_long_round_trip if is_long
            else self.slippage_model.estimate_short_round_trip
        )
        exit_fill = round_trip(
            entry_price=pos.entry_price,
            exit_price=decision.exit_price,
            notional_usd=pos.notional_usd,
            bar_quote_volume=exit_frame.quote_volume_proxy,
            depth_usd=exit_frame.book_depth_usd,
        )
        interval_ms = interval_to_ms(exit_frame.interval)
        holding_minutes = pos.bars_held * interval_ms / 60_000.0

        # Retrieve original signal metadata if available
        meta = self._signal_meta.get(pos.signal_id, {})
        signal = meta.get("signal")

        return PaperTradeRecord(
            symbol=pos.symbol,
            strategy_id=pos.strategy_id,
            research_name=signal.research_name if signal else "",
            regime_score=signal.regime_score if signal else 0.0,
            entry_ts=signal.trigger_ts if signal else 0,
            exit_ts=exit_frame.timestamp,
            entry_reference_price=pos.entry_price,
            exit_reference_price=decision.exit_price,
            quantity=quantity,
            theoretical_pnl_usd=theoretical_pnl,
            executable_pnl_usd=exit_fill.executable_pnl_usd,
            estimated_impact_bps=exit_fill.estimated_impact_bps,
            holding_minutes=holding_minutes,
            exit_reason=decision.exit_reason,
            reason_codes=signal.reason_codes if signal else (),
            tradable=exit_fill.tradable,
            side=pos.side,
        )
