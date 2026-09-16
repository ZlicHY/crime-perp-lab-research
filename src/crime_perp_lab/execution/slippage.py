from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class FillEstimate:
    quantity: float
    theoretical_entry_price: float
    theoretical_exit_price: float
    executable_entry_price: float
    executable_exit_price: float
    total_fee_usd: float
    estimated_impact_bps: float
    tradable: bool
    reason: str = ""
    side: str = "short"  # "short" | "long"; flips the pnl sign

    @property
    def theoretical_pnl_usd(self) -> float:
        raw = (self.theoretical_entry_price - self.theoretical_exit_price) * self.quantity
        return raw if self.side == "short" else -raw

    @property
    def executable_pnl_usd(self) -> float:
        gross = (self.executable_entry_price - self.executable_exit_price) * self.quantity
        if self.side == "long":
            gross = -gross
        return gross - self.total_fee_usd


@dataclass
class ParticipationSlippageModel:
    fee_bps: float = 6.0
    market_impact_bps_per_1pct_participation: float = 20.0
    max_participation_rate: float = 0.01
    depth_volume_fraction: float = 0.015

    def estimate_short_round_trip(
        self,
        *,
        entry_price: float,
        exit_price: float,
        notional_usd: float,
        bar_quote_volume: Optional[float],
        depth_usd: Optional[float],
    ) -> FillEstimate:
        if entry_price <= 0 or exit_price <= 0 or notional_usd <= 0:
            return FillEstimate(
                quantity=0.0,
                theoretical_entry_price=entry_price,
                theoretical_exit_price=exit_price,
                executable_entry_price=0.0,
                executable_exit_price=0.0,
                total_fee_usd=0.0,
                estimated_impact_bps=0.0,
                tradable=False,
                reason="invalid_inputs",
            )
        quantity = notional_usd / entry_price
        quote_capacity = 0.0
        if bar_quote_volume is not None and bar_quote_volume > 0:
            quote_capacity = bar_quote_volume * self.depth_volume_fraction
        if depth_usd is not None and depth_usd > 0:
            quote_capacity = min(depth_usd, quote_capacity) if quote_capacity > 0 else depth_usd
        if quote_capacity <= 0:
            return FillEstimate(
                quantity=quantity,
                theoretical_entry_price=entry_price,
                theoretical_exit_price=exit_price,
                executable_entry_price=0.0,
                executable_exit_price=0.0,
                total_fee_usd=0.0,
                estimated_impact_bps=0.0,
                tradable=False,
                reason="missing_depth_proxy",
            )
        participation_rate = notional_usd / quote_capacity
        impact_bps = max(participation_rate * 100.0 * self.market_impact_bps_per_1pct_participation, 0.0)
        executable_entry = entry_price * (1.0 - impact_bps / 10_000.0)
        executable_exit = exit_price * (1.0 + impact_bps / 10_000.0)
        total_fee = (notional_usd + quantity * exit_price) * self.fee_bps / 10_000.0
        tradable = participation_rate <= self.max_participation_rate * 4
        reason = "" if tradable else "excessive_participation"
        return FillEstimate(
            quantity=quantity,
            theoretical_entry_price=entry_price,
            theoretical_exit_price=exit_price,
            executable_entry_price=executable_entry,
            executable_exit_price=executable_exit,
            total_fee_usd=total_fee,
            estimated_impact_bps=impact_bps,
            tradable=tradable,
            reason=reason,
        )

    def estimate_long_round_trip(
        self,
        *,
        entry_price: float,
        exit_price: float,
        notional_usd: float,
        bar_quote_volume: Optional[float],
        depth_usd: Optional[float],
    ) -> FillEstimate:
        """Long mirror of ``estimate_short_round_trip`` (phase_b_design §7).

        Only the executable-fill direction flips: a long enters on the ASK
        (buys higher → entry × (1 + impact)) and exits on the BID (sells lower
        → exit × (1 - impact)). Capacity / participation / impact / fee are
        identical, and the ``side="long"`` flag flips the pnl sign downstream.
        """
        if entry_price <= 0 or exit_price <= 0 or notional_usd <= 0:
            return FillEstimate(
                quantity=0.0, theoretical_entry_price=entry_price,
                theoretical_exit_price=exit_price, executable_entry_price=0.0,
                executable_exit_price=0.0, total_fee_usd=0.0,
                estimated_impact_bps=0.0, tradable=False,
                reason="invalid_inputs", side="long",
            )
        quantity = notional_usd / entry_price
        quote_capacity = 0.0
        if bar_quote_volume is not None and bar_quote_volume > 0:
            quote_capacity = bar_quote_volume * self.depth_volume_fraction
        if depth_usd is not None and depth_usd > 0:
            quote_capacity = min(depth_usd, quote_capacity) if quote_capacity > 0 else depth_usd
        if quote_capacity <= 0:
            return FillEstimate(
                quantity=quantity, theoretical_entry_price=entry_price,
                theoretical_exit_price=exit_price, executable_entry_price=0.0,
                executable_exit_price=0.0, total_fee_usd=0.0,
                estimated_impact_bps=0.0, tradable=False,
                reason="missing_depth_proxy", side="long",
            )
        participation_rate = notional_usd / quote_capacity
        impact_bps = max(participation_rate * 100.0 * self.market_impact_bps_per_1pct_participation, 0.0)
        executable_entry = entry_price * (1.0 + impact_bps / 10_000.0)   # buy on ask
        executable_exit = exit_price * (1.0 - impact_bps / 10_000.0)     # sell on bid
        total_fee = (notional_usd + quantity * exit_price) * self.fee_bps / 10_000.0
        tradable = participation_rate <= self.max_participation_rate * 4
        reason = "" if tradable else "excessive_participation"
        return FillEstimate(
            quantity=quantity,
            theoretical_entry_price=entry_price,
            theoretical_exit_price=exit_price,
            executable_entry_price=executable_entry,
            executable_exit_price=executable_exit,
            total_fee_usd=total_fee,
            estimated_impact_bps=impact_bps,
            tradable=tradable,
            reason=reason,
            side="long",
        )
