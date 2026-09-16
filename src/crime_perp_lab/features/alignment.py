from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, Optional, Sequence, TypeVar

from crime_perp_lab.domain.models import (
    AlignedMarketFrame,
    DepthSnapshot,
    FundingPoint,
    LiquidationPoint,
    OpenInterestPoint,
    PriceBar,
    RatioPoint,
    TakerRatioPoint,
)

T = TypeVar("T")


@dataclass
class _AsofCursor(Generic[T]):
    points: Sequence[T]
    timestamp_attr: str
    index: int = 0

    def resolve(self, timestamp: int) -> Optional[T]:
        if not self.points:
            return None
        while self.index + 1 < len(self.points):
            next_point = self.points[self.index + 1]
            if int(getattr(next_point, self.timestamp_attr)) > timestamp:
                break
            self.index += 1
        point = self.points[self.index]
        if int(getattr(point, self.timestamp_attr)) <= timestamp:
            return point
        return None


def align_market_frames(
    *,
    bars: Sequence[PriceBar],
    funding_points: Optional[Sequence[FundingPoint]] = None,
    oi_points: Optional[Sequence[OpenInterestPoint]] = None,
    global_ratio_points: Optional[Sequence[RatioPoint]] = None,
    top_account_ratio_points: Optional[Sequence[RatioPoint]] = None,
    top_position_ratio_points: Optional[Sequence[RatioPoint]] = None,
    taker_ratio_points: Optional[Sequence[TakerRatioPoint]] = None,
    liquidation_points: Optional[Sequence[LiquidationPoint]] = None,
    depth_snapshot: Optional[DepthSnapshot] = None,
) -> list[AlignedMarketFrame]:
    ordered_bars = sorted(bars, key=lambda item: item.open_time)
    funding_cursor = _AsofCursor(sorted(funding_points or [], key=lambda item: item.timestamp), "timestamp")
    oi_cursor = _AsofCursor(sorted(oi_points or [], key=lambda item: item.timestamp), "timestamp")
    global_ratio_cursor = _AsofCursor(sorted(global_ratio_points or [], key=lambda item: item.timestamp), "timestamp")
    top_account_cursor = _AsofCursor(sorted(top_account_ratio_points or [], key=lambda item: item.timestamp), "timestamp")
    top_position_cursor = _AsofCursor(sorted(top_position_ratio_points or [], key=lambda item: item.timestamp), "timestamp")
    taker_cursor = _AsofCursor(sorted(taker_ratio_points or [], key=lambda item: item.timestamp), "timestamp")
    liquidation_cursor = _AsofCursor(sorted(liquidation_points or [], key=lambda item: item.timestamp), "timestamp")
    frames: list[AlignedMarketFrame] = []

    for bar in ordered_bars:
        timestamp = bar.open_time
        funding = funding_cursor.resolve(timestamp)
        oi = oi_cursor.resolve(timestamp)
        global_ratio = global_ratio_cursor.resolve(timestamp)
        top_account_ratio = top_account_cursor.resolve(timestamp)
        top_position_ratio = top_position_cursor.resolve(timestamp)
        taker = taker_cursor.resolve(timestamp)
        liquidation = liquidation_cursor.resolve(timestamp)
        quote_volume_proxy = bar.quote_volume
        notes: list[str] = []
        if oi is None:
            notes.append("missing_open_interest")
        if taker is None and bar.taker_buy_sell_ratio is None:
            notes.append("missing_taker_ratio")
        frames.append(
            AlignedMarketFrame(
                symbol=bar.symbol,
                interval=bar.interval,
                timestamp=timestamp,
                price_bar=bar,
                funding_rate=funding.funding_rate if funding else None,
                open_interest=oi.open_interest if oi else None,
                open_interest_value=oi.open_interest_value if oi else None,
                global_account_ratio=global_ratio.long_short_ratio if global_ratio else None,
                top_account_ratio=top_account_ratio.long_short_ratio if top_account_ratio else None,
                top_position_ratio=top_position_ratio.long_short_ratio if top_position_ratio else None,
                taker_buy_sell_ratio=taker.buy_sell_ratio if taker else bar.taker_buy_sell_ratio,
                taker_buy_volume=taker.buy_volume if taker else None,
                taker_sell_volume=taker.sell_volume if taker else None,
                liquidation_usd=liquidation.liquidation_usd if liquidation else None,
                book_depth_usd=(
                    min(depth_snapshot.bid_notional, depth_snapshot.ask_notional) if depth_snapshot else None
                ),
                quote_volume_proxy=quote_volume_proxy,
                notes=tuple(notes),
            )
        )
    return frames
