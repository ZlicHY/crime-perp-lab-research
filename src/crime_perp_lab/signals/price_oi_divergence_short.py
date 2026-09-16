from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from crime_perp_lab.domain.models import AlignedMarketFrame
from crime_perp_lab.signals.base import SignalEvent, SignalStrategy


@dataclass
class PriceOIDivergenceShortConfig:
    lookback_bars: int = 8
    min_regime_score: float = 0.25
    min_price_gain_pct: float = 0.06
    min_oi_drop_pct: float = 0.08
    min_monotonic_decline_fraction: float = 0.7
    stop_loss_pct: float = 0.016
    trail_rebound_pct: float = 0.012
    max_hold_minutes: int = 180  # Plan A: only fires when trail_state == INACTIVE


class PriceOIDivergenceShortStrategy(SignalStrategy):
    strategy_id = "price_oi_divergence_short"
    research_name = "V7"
    # Unconditional below (`if any(frame.open_interest is None ...)`) -- no
    # config flag disables it, so a fixed class attribute is correct here.
    requires_open_interest = True

    def __init__(self, config: PriceOIDivergenceShortConfig = None) -> None:
        self.config = config or PriceOIDivergenceShortConfig()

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
        if any(frame.open_interest is None for frame in window):
            return None
        start = window[0]
        current = window[-1]
        if start.close <= 0 or start.open_interest is None or current.open_interest is None or start.open_interest <= 0:
            return None
        price_gain_pct = (current.close - start.close) / start.close
        oi_drop_pct = (start.open_interest - current.open_interest) / start.open_interest
        if price_gain_pct < cfg.min_price_gain_pct or oi_drop_pct < cfg.min_oi_drop_pct:
            return None
        declines = 0
        for previous, later in zip(window, window[1:]):
            if previous.open_interest is not None and later.open_interest is not None and later.open_interest < previous.open_interest:
                declines += 1
        decline_fraction = declines / max(len(window) - 1, 1)
        if decline_fraction < cfg.min_monotonic_decline_fraction:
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
                "price_up_oi_down",
                "smart_money_distribution_hypothesis",
                "monotonic_oi_decline",
            ),
            metadata={
                "config_hash": self.get_config_hash(),
                "stop_loss_pct": cfg.stop_loss_pct,
                "trail_rebound_pct": cfg.trail_rebound_pct,
                "price_gain_pct": price_gain_pct,
                "oi_drop_pct": oi_drop_pct,
                "decline_fraction": decline_fraction,
            },
        )
