"""Fill providers for backtest and paper modes.

Both implement the FillProvider protocol from signal_lifecycle.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from crime_perp_lab.domain.models import PriceBar
from crime_perp_lab.execution.signal_lifecycle import FillResult
from crime_perp_lab.execution.slippage import ParticipationSlippageModel
from crime_perp_lab.signals.base import SignalEvent


@dataclass
class BacktestFillProvider:
    """Backtest fill: uses bar[i+1].open as fill price + slippage model."""

    slippage_model: ParticipationSlippageModel

    def try_fill(
        self,
        signal: SignalEvent,
        target_bar: PriceBar,
        notional_usd: float,
    ) -> FillResult:
        fill_price = target_bar.open
        if fill_price <= 0:
            return FillResult(
                filled=False,
                rejection_reason="zero_open_price",
            )

        # Use slippage model for cost estimation. Side-aware: a long fills on the
        # ASK (entry × (1+impact), buys higher); a short on the BID (× (1-impact)).
        round_trip = (
            self.slippage_model.estimate_long_round_trip if signal.side == "long"
            else self.slippage_model.estimate_short_round_trip
        )
        estimate = round_trip(
            entry_price=fill_price,
            exit_price=fill_price,  # placeholder — actual exit unknown
            notional_usd=notional_usd,
            bar_quote_volume=target_bar.quote_volume,
            depth_usd=None,  # backtest: no depth available at fill time
        )

        if not estimate.tradable:
            return FillResult(
                filled=False,
                rejection_reason=f"slippage_reject:{estimate.reason}",
            )

        # For backtest, slippage is estimated — fill at model-adjusted price
        return FillResult(
            filled=True,
            fill_price=estimate.executable_entry_price,
            depth_estimated=True,
            slippage_cost_usd=abs(fill_price - estimate.executable_entry_price) * (notional_usd / fill_price),
            fee_cost_usd=estimate.total_fee_usd / 2,  # half for entry, half reserved for exit
        )


@dataclass
class PaperFillProvider:
    """Paper fill: uses bar[i+1].open as fill price + basic fee estimate."""

    fee_bps: float = 6.0

    def try_fill(
        self,
        signal: SignalEvent,
        target_bar: PriceBar,
        notional_usd: float,
    ) -> FillResult:
        fill_price = target_bar.open
        if fill_price <= 0:
            return FillResult(
                filled=False,
                rejection_reason="zero_open_price",
            )

        fee_usd = notional_usd * self.fee_bps / 10_000.0

        return FillResult(
            filled=True,
            fill_price=fill_price,
            depth_estimated=False,
            slippage_cost_usd=0.0,
            fee_cost_usd=fee_usd,
        )
