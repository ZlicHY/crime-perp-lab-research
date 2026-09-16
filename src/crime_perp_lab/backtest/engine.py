from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from statistics import mean, median
from typing import Optional, Sequence

from crime_perp_lab.domain.models import AlignedMarketFrame
from crime_perp_lab.execution.fill_provider import BacktestFillProvider
from crime_perp_lab.execution.signal_lifecycle import (
    ExitDecision,
    FillResult,
    SignalLifecycle,
    TrackedPosition,
    interval_to_ms,
)
from crime_perp_lab.execution.slippage import ParticipationSlippageModel
from crime_perp_lab.paper.engine import PaperTradeRecord, SignalRejection
from crime_perp_lab.risk.guards import RiskConfig, RiskGuard, RiskState
from crime_perp_lab.signals.base import SignalEvent, SignalStrategy


@dataclass(frozen=True)
class StrategyBacktestSummary:
    strategy_id: str
    research_name: str
    signal_count: int
    trade_count: int
    win_rate: float
    net_executable_pnl_usd: float
    net_theoretical_pnl_usd: float
    avg_win_loss_ratio: float
    max_drawdown_usd: float
    avg_holding_minutes: float
    median_holding_minutes: float
    max_holding_minutes: float
    avg_slippage_bps: float
    symbol_concentration_pct: float
    signal_overlap_pct: float
    rejection_counts: dict[str, int]
    exit_reason_counts: dict[str, int]


@dataclass(frozen=True)
class BacktestResult:
    summaries: tuple[StrategyBacktestSummary, ...]
    signals_by_strategy: dict[str, list[SignalEvent]]
    trades_by_strategy: dict[str, list[PaperTradeRecord]]
    rejections_by_strategy: dict[str, list[SignalRejection]]

    def to_dict(self) -> dict[str, object]:
        return {
            "summaries": [
                {
                    "strategy_id": summary.strategy_id,
                    "research_name": summary.research_name,
                    "signal_count": summary.signal_count,
                    "trade_count": summary.trade_count,
                    "win_rate": round(summary.win_rate, 4),
                    "net_executable_pnl_usd": round(summary.net_executable_pnl_usd, 4),
                    "net_theoretical_pnl_usd": round(summary.net_theoretical_pnl_usd, 4),
                    "avg_win_loss_ratio": round(summary.avg_win_loss_ratio, 4),
                    "max_drawdown_usd": round(summary.max_drawdown_usd, 4),
                    "avg_holding_minutes": round(summary.avg_holding_minutes, 2),
                    "median_holding_minutes": round(summary.median_holding_minutes, 2),
                    "max_holding_minutes": round(summary.max_holding_minutes, 2),
                    "avg_slippage_bps": round(summary.avg_slippage_bps, 2),
                    "symbol_concentration_pct": round(summary.symbol_concentration_pct, 4),
                    "signal_overlap_pct": round(summary.signal_overlap_pct, 4),
                    "rejection_counts": summary.rejection_counts,
                    "exit_reason_counts": summary.exit_reason_counts,
                }
                for summary in self.summaries
            ]
        }


@dataclass
class BacktestEngine:
    position_notional_usd: float = 100.0
    slippage_model: Optional[ParticipationSlippageModel] = None
    risk_config: Optional[RiskConfig] = None

    def __post_init__(self) -> None:
        if self.slippage_model is None:
            self.slippage_model = ParticipationSlippageModel()
        if self.risk_config is None:
            self.risk_config = RiskConfig()

    def run(
        self,
        frames_by_symbol: dict[str, Sequence[AlignedMarketFrame]],
        regime_scores: dict[str, float],
        strategies: Sequence[SignalStrategy],
    ) -> BacktestResult:
        signals_by_strategy: dict[str, list[SignalEvent]] = defaultdict(list)
        trades_by_strategy: dict[str, list[PaperTradeRecord]] = defaultdict(list)
        rejections_by_strategy: dict[str, list[SignalRejection]] = defaultdict(list)

        for strategy in strategies:
            for symbol, frames in frames_by_symbol.items():
                if not frames:
                    continue

                fill_provider = BacktestFillProvider(slippage_model=self.slippage_model)
                lifecycle = SignalLifecycle(fill_provider=fill_provider)
                risk_guard = RiskGuard(self.risk_config)
                risk_state = RiskState()
                next_signal_id = 1
                next_position_id = 1

                score = regime_scores.get(symbol, 0.0)
                interval = frames[0].interval

                for index, frame in enumerate(frames):
                    bar = frame.price_bar

                    # 1. Try fill pending signals (bar[i+1] fills bar[i] signals)
                    fill_results = lifecycle.try_fill_pending(bar, bar.open_time)
                    for ps, fr in fill_results:
                        if fr.filled:
                            # Create position
                            stop_loss_pct = float(ps.signal_event.metadata.get("stop_loss_pct", 0.01))
                            trail_rebound_pct = float(ps.signal_event.metadata.get("trail_rebound_pct", 0.02))
                            max_hold_bars = max(1, ps.signal_event.max_hold_minutes * 60_000 // interval_to_ms(interval))

                            pos = TrackedPosition(
                                position_id=next_position_id,
                                signal_id=ps.signal_id,
                                symbol=ps.signal_event.symbol,
                                strategy_id=ps.signal_event.strategy_id,
                                side=ps.signal_event.side,
                                entry_price=fr.fill_price,
                                notional_usd=ps.notional_usd,
                                stop_loss_pct=stop_loss_pct,
                                trail_rebound_pct=trail_rebound_pct,
                                max_hold_bars=max_hold_bars,
                                mode="backtest",
                                entry_ts=bar.open_time,
                            )
                            lifecycle.add_position(pos)
                            risk_guard.register_open(risk_state, pos.symbol, index)
                            next_position_id += 1
                        else:
                            rejections_by_strategy[strategy.strategy_id].append(
                                SignalRejection(
                                    symbol=ps.signal_event.symbol,
                                    strategy_id=ps.signal_event.strategy_id,
                                    trigger_ts=ps.signal_event.trigger_ts,
                                    reasons=(fr.rejection_reason,),
                                )
                            )

                    # 2. Check exits for open positions
                    exit_results = lifecycle.check_exits(bar)
                    for pos, decision in exit_results:
                        trade = self._make_trade_record(pos, frame, decision, fr=None)
                        trades_by_strategy[strategy.strategy_id].append(trade)
                        risk_guard.register_close(risk_state, pos.symbol, trade.executable_pnl_usd)

                    # 3. Evaluate strategy for new signals
                    signal = strategy.evaluate(frames, index, score)
                    if signal is not None:
                        signals_by_strategy[strategy.strategy_id].append(signal)

                        # Risk check before registering
                        risk_decision = risk_guard.can_open(
                            symbol=signal.symbol,
                            notional_usd=self.position_notional_usd,
                            depth_usd=frame.book_depth_usd,
                            estimated_slippage_bps=0.0,  # unknown until fill
                            has_missing_data="missing_open_interest" in frame.notes
                                and signal.strategy_id != "early_breakdown_short",
                            current_bar_index=index,
                            state=risk_state,
                        )
                        if not risk_decision.allowed:
                            rejections_by_strategy[strategy.strategy_id].append(
                                SignalRejection(
                                    symbol=signal.symbol,
                                    strategy_id=signal.strategy_id,
                                    trigger_ts=signal.trigger_ts,
                                    reasons=risk_decision.reasons,
                                )
                            )
                        else:
                            lifecycle.register_signal(
                                signal=signal,
                                signal_id=next_signal_id,
                                config_hash_val=strategy.get_config_hash(),
                                impl_version=strategy.IMPL_VERSION,
                                timeframe=interval,
                                bar_close_time=bar.close_time,
                                notional_usd=self.position_notional_usd,
                            )
                            next_signal_id += 1

                # End of data: force close everything
                last_frame = frames[-1]
                for ps, fr in lifecycle.try_fill_pending(last_frame.price_bar, last_frame.price_bar.open_time):
                    pass  # discard unfilled at end
                for ps in lifecycle.expire_all_pending():
                    pass  # discard expired
                for pos, decision in lifecycle.close_all_positions(last_frame.close):
                    trade = self._make_trade_record(pos, last_frame, decision, fr=None)
                    trades_by_strategy[strategy.strategy_id].append(trade)
                    risk_guard.register_close(risk_state, pos.symbol, trade.executable_pnl_usd)

        summaries = tuple(
            self._build_summary(
                strategy=strategy,
                trades=trades_by_strategy.get(strategy.strategy_id, []),
                signals=signals_by_strategy.get(strategy.strategy_id, []),
                rejections=rejections_by_strategy.get(strategy.strategy_id, []),
                all_signals=signals_by_strategy,
            )
            for strategy in strategies
        )
        return BacktestResult(
            summaries=summaries,
            signals_by_strategy=dict(signals_by_strategy),
            trades_by_strategy=dict(trades_by_strategy),
            rejections_by_strategy=dict(rejections_by_strategy),
        )

    def _make_trade_record(
        self,
        pos: TrackedPosition,
        exit_frame: AlignedMarketFrame,
        decision: ExitDecision,
        fr: Optional[FillResult],
    ) -> PaperTradeRecord:
        quantity = pos.notional_usd / pos.entry_price if pos.entry_price > 0 else 0.0
        is_long = pos.side == "long"
        # PnL sign flips by side: short profits when exit < entry, long when exit > entry.
        theoretical_pnl = (
            (decision.exit_price - pos.entry_price) if is_long
            else (pos.entry_price - decision.exit_price)
        ) * quantity
        # Re-estimate slippage at exit (side-aware: long = ask entry / bid exit)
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
        return PaperTradeRecord(
            symbol=pos.symbol,
            strategy_id=pos.strategy_id,
            research_name="",
            regime_score=0.0,
            entry_ts=pos.entry_ts,
            exit_ts=exit_frame.timestamp,
            entry_reference_price=pos.entry_price,
            exit_reference_price=decision.exit_price,
            quantity=quantity,
            theoretical_pnl_usd=theoretical_pnl,
            executable_pnl_usd=exit_fill.executable_pnl_usd,
            estimated_impact_bps=exit_fill.estimated_impact_bps,
            holding_minutes=holding_minutes,
            exit_reason=decision.exit_reason,
            reason_codes=(),
            tradable=exit_fill.tradable,
            side=pos.side,
        )

    def _build_summary(
        self,
        *,
        strategy: SignalStrategy,
        trades: list[PaperTradeRecord],
        signals: list[SignalEvent],
        rejections: list[SignalRejection],
        all_signals: dict[str, list[SignalEvent]],
    ) -> StrategyBacktestSummary:
        executable_pnl = [trade.executable_pnl_usd for trade in trades]
        theoretical_pnl = [trade.theoretical_pnl_usd for trade in trades]
        wins = [value for value in executable_pnl if value > 0]
        losses = [value for value in executable_pnl if value < 0]
        win_rate = len(wins) / len(trades) if trades else 0.0
        avg_win = mean(wins) if wins else 0.0
        avg_loss = abs(mean(losses)) if losses else 0.0
        avg_win_loss_ratio = avg_win / avg_loss if avg_loss else float(avg_win > 0)
        holding_times = [trade.holding_minutes for trade in trades]
        cumulative = 0.0
        peak = 0.0
        max_drawdown = 0.0
        for pnl in executable_pnl:
            cumulative += pnl
            peak = max(peak, cumulative)
            max_drawdown = max(max_drawdown, peak - cumulative)
        avg_slippage_bps = mean([trade.estimated_impact_bps for trade in trades]) if trades else 0.0
        trade_counts_by_symbol = Counter(trade.symbol for trade in trades)
        symbol_concentration = 0.0
        if trade_counts_by_symbol and trades:
            symbol_concentration = max(trade_counts_by_symbol.values()) / len(trades)
        signal_overlap_pct = self._signal_overlap_pct(strategy.strategy_id, all_signals)
        rejection_counts = Counter(reason for rejection in rejections for reason in rejection.reasons)
        exit_reason_counts = Counter(trade.exit_reason for trade in trades)
        return StrategyBacktestSummary(
            strategy_id=strategy.strategy_id,
            research_name=strategy.research_name,
            signal_count=len(signals),
            trade_count=len(trades),
            win_rate=win_rate,
            net_executable_pnl_usd=sum(executable_pnl),
            net_theoretical_pnl_usd=sum(theoretical_pnl),
            avg_win_loss_ratio=avg_win_loss_ratio,
            max_drawdown_usd=max_drawdown,
            avg_holding_minutes=mean(holding_times) if holding_times else 0.0,
            median_holding_minutes=median(holding_times) if holding_times else 0.0,
            max_holding_minutes=max(holding_times) if holding_times else 0.0,
            avg_slippage_bps=avg_slippage_bps,
            symbol_concentration_pct=symbol_concentration,
            signal_overlap_pct=signal_overlap_pct,
            rejection_counts=dict(rejection_counts),
            exit_reason_counts=dict(exit_reason_counts),
        )

    @staticmethod
    def _signal_overlap_pct(
        strategy_id: str,
        all_signals: dict[str, list[SignalEvent]],
    ) -> float:
        own = {(event.symbol, event.trigger_ts) for event in all_signals.get(strategy_id, [])}
        if not own:
            return 0.0
        others = set()
        for other_id, events in all_signals.items():
            if other_id == strategy_id:
                continue
            others.update((event.symbol, event.trigger_ts) for event in events)
        return len(own & others) / len(own) if own else 0.0
