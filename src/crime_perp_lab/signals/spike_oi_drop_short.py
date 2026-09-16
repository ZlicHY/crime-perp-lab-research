from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from crime_perp_lab.domain.models import AlignedMarketFrame
from crime_perp_lab.signals.base import SignalEvent, SignalStrategy


@dataclass
class SpikeOIDropShortConfig:
    lookback_bars: int = 6
    min_regime_score: float = 0.40
    min_upper_wick_ratio: float = 0.45
    min_intrabar_range_pct: float = 0.06
    min_oi_drop_pct: float = 0.10
    stop_loss_pct: float = 0.016
    trail_rebound_pct: float = 0.015
    max_hold_minutes: int = 150  # Plan A: only fires when trail_state == INACTIVE


class SpikeOIDropShortStrategy(SignalStrategy):
    strategy_id = "spike_oi_drop_short"
    research_name = "V8"
    # Unconditional below (`if current.open_interest is None`) -- no config
    # flag disables it, so a fixed class attribute is correct here.
    requires_open_interest = True

    def __init__(self, config: SpikeOIDropShortConfig = None) -> None:
        self.config = config or SpikeOIDropShortConfig()

    def evaluate(
        self,
        frames: Sequence[AlignedMarketFrame],
        index: int,
        regime_score: float,
    ) -> Optional[SignalEvent]:
        cfg = self.config
        if regime_score < cfg.min_regime_score or index < cfg.lookback_bars:
            return None
        current = frames[index]
        if current.open_interest is None:
            return None
        window = list(frames[index - cfg.lookback_bars + 1 : index + 1])
        prior_oi_values = [frame.open_interest for frame in window[:-1] if frame.open_interest is not None]
        if not prior_oi_values:
            return None
        recent_oi_peak = max(prior_oi_values)
        if recent_oi_peak <= 0:
            return None
        oi_drop_pct = (recent_oi_peak - current.open_interest) / recent_oi_peak
        if current.upper_wick_ratio < cfg.min_upper_wick_ratio:
            return None
        if current.range_pct < cfg.min_intrabar_range_pct:
            return None
        if oi_drop_pct < cfg.min_oi_drop_pct:
            return None
        return SignalEvent(
            symbol=current.symbol,
            strategy_id=self.strategy_id,
            research_name=self.research_name,
            regime_score=regime_score,
            trigger_ts=current.timestamp,
            entry_reference=current.close,
            stop_rule=f"stop_loss_pct={cfg.stop_loss_pct:.4f}",
            trail_rule=f"trail_rebound_pct={cfg.trail_rebound_pct:.4f}",
            max_hold_minutes=cfg.max_hold_minutes,
            reason_codes=(
                "upper_wick_spike",
                "oi_drop_confirmation",
                "possible_liquidation_exhaustion",
            ),
            metadata={
                "config_hash": self.get_config_hash(),
                "stop_loss_pct": cfg.stop_loss_pct,
                "trail_rebound_pct": cfg.trail_rebound_pct,
                "oi_drop_pct": oi_drop_pct,
                "upper_wick_ratio": current.upper_wick_ratio,
            },
        )
