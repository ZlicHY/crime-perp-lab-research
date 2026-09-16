from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from crime_perp_lab.domain.models import AlignedMarketFrame
from crime_perp_lab.signals.base import SignalEvent, SignalStrategy


def compute_atr_pct(
    frames: Sequence[AlignedMarketFrame],
    lookback: int = 14,
) -> float:
    """Compute ATR as a fraction of current price.

    Uses simple True Range average over *lookback* bars ending at the
    last frame.  Returns 0.0 if insufficient data.
    """
    n = len(frames)
    if n < 2:
        return 0.0
    start = max(1, n - lookback)
    trs: list[float] = []
    for i in range(start, n):
        h = frames[i].high
        l = frames[i].low
        prev_c = frames[i - 1].close
        tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        trs.append(tr)
    if not trs:
        return 0.0
    atr = sum(trs) / len(trs)
    price = frames[-1].close
    return atr / price if price > 0 else 0.0


@dataclass
class EarlyBreakdownShortConfig:
    lookback_bars: int = 16
    # Aligned with watchlist_manager.demotion_tradeable_threshold (0.36) to
    # eliminate the dead zone where a symbol stays TRADEABLE in the watchlist
    # but the strategy silently rejects it because regime_score < 0.45.
    # 2026-04-29: dropped from 0.45 → 0.36 to expand observation density;
    # other strategy gates (EMA, OI, qvol, taker ratio) still filter quality.
    min_regime_score: float = 0.36
    min_pump_pct: float = 0.18
    max_pump_pct: float = 0.55
    min_pullback_from_peak_pct: float = 0.04
    max_taker_buy_sell_ratio: float = 0.98
    min_negative_body_pct: float = 0.015
    stop_loss_pct: float = 0.016
    stop_loss_floor_pct: float = 0.025  # minimum effective stop loss
    stop_loss_atr_mult: float = 1.5    # ATR multiplier for dynamic stop
    trail_rebound_pct: float = 0.02
    max_hold_minutes: int = 180  # Plan A: only fires when trail_state == INACTIVE
    require_oi_available: bool = True  # gate: reject if OI data missing (proxy for data completeness)


class EarlyBreakdownShortStrategy(SignalStrategy):
    strategy_id = "early_breakdown_short"
    research_name = "V4A"

    def __init__(self, config: EarlyBreakdownShortConfig = None) -> None:
        self.config = config or EarlyBreakdownShortConfig()

    @property
    def requires_open_interest(self) -> bool:
        # This instance's own gate, not a fixed fact about the strategy --
        # require_oi_available can be turned off per config (see evaluate()'s
        # "Data completeness gate" below), and this must track that exactly.
        return self.config.require_oi_available

    def evaluate(
        self,
        frames: Sequence[AlignedMarketFrame],
        index: int,
        regime_score: float,
    ) -> Optional[SignalEvent]:
        cfg = self.config
        if regime_score < cfg.min_regime_score or index < cfg.lookback_bars:
            return None
        window = list(frames[index - cfg.lookback_bars + 1 : index + 1])
        current = window[-1]

        # Data completeness gate: OI presence confirms this symbol has been
        # through the full deep-monitor data pipeline, so its regime_score
        # was computed with all dimensions (not just klines).
        if cfg.require_oi_available and current.open_interest is None:
            return None
        previous = window[-2]
        recent_peak = max(frame.high for frame in window)
        recent_low = min(frame.low for frame in window)
        if recent_low <= 0:
            return None
        pump_pct = (recent_peak - recent_low) / recent_low
        if pump_pct < cfg.min_pump_pct or pump_pct > cfg.max_pump_pct:
            return None
        pullback_pct = (recent_peak - current.close) / recent_peak if recent_peak > 0 else 0.0
        if pullback_pct < cfg.min_pullback_from_peak_pct:
            return None
        taker_ratio = current.taker_buy_sell_ratio
        if taker_ratio is not None and taker_ratio > cfg.max_taker_buy_sell_ratio:
            return None
        if current.body_return > -cfg.min_negative_body_pct:
            return None
        if current.close >= previous.close:
            return None
        reasons = ["regime_ready", "recent_pump_detected", "sell_pressure_confirmation", "early_breakdown"]
        if taker_ratio is not None:
            reasons.append("taker_ratio_bearish")

        # Dynamic stop loss: max(strategy_default, floor, atr_mult * ATR%)
        atr_pct = compute_atr_pct(frames[:index + 1])
        effective_stop = max(
            cfg.stop_loss_pct,
            cfg.stop_loss_floor_pct,
            cfg.stop_loss_atr_mult * atr_pct,
        )

        return SignalEvent(
            symbol=current.symbol,
            strategy_id=self.strategy_id,
            research_name=self.research_name,
            regime_score=regime_score,
            trigger_ts=current.timestamp,
            entry_reference=current.close,
            stop_rule=f"stop_loss_pct={effective_stop:.4f}",
            trail_rule=f"trail_rebound_pct={cfg.trail_rebound_pct:.4f}",
            max_hold_minutes=cfg.max_hold_minutes,
            reason_codes=tuple(reasons),
            metadata={
                "config_hash": self.get_config_hash(),
                "stop_loss_pct": effective_stop,
                "trail_rebound_pct": cfg.trail_rebound_pct,
                "pump_pct": pump_pct,
                "pullback_pct": pullback_pct,
                "atr_pct": round(atr_pct, 6),
            },
        )
