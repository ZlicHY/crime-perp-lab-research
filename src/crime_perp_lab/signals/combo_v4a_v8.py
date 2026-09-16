"""V4A + V8 combination strategy.

Fires when BOTH V4A (early breakdown) and V8 (spike + OI drop) conditions
are met simultaneously. Uses tighter parameters since dual confirmation
provides higher confidence.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from crime_perp_lab.domain.models import AlignedMarketFrame
from crime_perp_lab.signals.base import SignalEvent, SignalStrategy


@dataclass
class ComboV4AV8Config:
    # V4A conditions (relaxed slightly since we have dual confirmation)
    lookback_bars: int = 16
    min_regime_score: float = 0.40
    min_pump_pct: float = 0.15
    max_pump_pct: float = 0.55
    min_pullback_from_peak_pct: float = 0.03
    min_negative_body_pct: float = 0.01

    # V8 conditions (relaxed slightly)
    min_upper_wick_ratio: float = 0.35
    min_intrabar_range_pct: float = 0.05
    min_oi_drop_pct: float = 0.08

    # Tighter execution params (higher confidence → tighter stop)
    stop_loss_pct: float = 0.016
    trail_rebound_pct: float = 0.015
    max_hold_minutes: int = 180  # Plan A: only fires when trail_state == INACTIVE


class ComboV4AV8Strategy(SignalStrategy):
    strategy_id = "combo_v4a_v8_short"
    research_name = "V4A+V8"
    IMPL_VERSION = "1"
    # Unconditional below (`if current.open_interest is None`, the V8 half) --
    # no config flag disables it, so a fixed class attribute is correct here.
    requires_open_interest = True

    def __init__(self, config: Optional[ComboV4AV8Config] = None) -> None:
        self.config = config or ComboV4AV8Config()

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

        # V8 check: needs OI data
        if current.open_interest is None:
            return None

        window = list(frames[index - cfg.lookback_bars + 1 : index + 1])

        # --- V4A conditions ---

        recent_peak = max(f.high for f in window)
        recent_low = min(f.low for f in window)
        if recent_low <= 0:
            return None

        pump_pct = (recent_peak - recent_low) / recent_low
        if pump_pct < cfg.min_pump_pct or pump_pct > cfg.max_pump_pct:
            return None

        pullback_pct = (recent_peak - current.close) / recent_peak if recent_peak > 0 else 0.0
        if pullback_pct < cfg.min_pullback_from_peak_pct:
            return None

        if current.body_return > -cfg.min_negative_body_pct:
            return None

        # --- V8 conditions ---

        if current.upper_wick_ratio < cfg.min_upper_wick_ratio:
            return None

        if current.range_pct < cfg.min_intrabar_range_pct:
            return None

        # OI drop check
        oi_lookback = min(6, len(window) - 1)
        prior_oi = [f.open_interest for f in window[-oi_lookback - 1:-1] if f.open_interest is not None]
        if not prior_oi:
            return None

        recent_oi_peak = max(prior_oi)
        if recent_oi_peak <= 0:
            return None

        oi_drop_pct = (recent_oi_peak - current.open_interest) / recent_oi_peak
        if oi_drop_pct < cfg.min_oi_drop_pct:
            return None

        # Both conditions met → high confidence signal
        reasons = [
            "combo_v4a_v8",
            "recent_pump_detected",
            "early_breakdown",
            "upper_wick_spike",
            "oi_drop_confirmation",
        ]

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
            reason_codes=tuple(reasons),
            metadata={
                "config_hash": self.get_config_hash(),
                "stop_loss_pct": cfg.stop_loss_pct,
                "trail_rebound_pct": cfg.trail_rebound_pct,
                "pump_pct": pump_pct,
                "pullback_pct": pullback_pct,
                "oi_drop_pct": oi_drop_pct,
                "upper_wick_ratio": current.upper_wick_ratio,
            },
        )
