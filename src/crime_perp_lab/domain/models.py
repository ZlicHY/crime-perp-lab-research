from __future__ import annotations

from dataclasses import dataclass, field
from statistics import mean
from typing import Optional


@dataclass(frozen=True)
class PriceBar:
    symbol: str
    interval: str
    open_time: int
    close_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    quote_volume: float
    trade_count: int
    taker_buy_base_volume: float
    taker_buy_quote_volume: float

    @property
    def body_return(self) -> float:
        if self.open == 0:
            return 0.0
        return (self.close - self.open) / self.open

    @property
    def range_pct(self) -> float:
        if self.low <= 0:
            return 0.0
        return (self.high - self.low) / self.low

    @property
    def upper_wick_ratio(self) -> float:
        candle_high = max(self.open, self.close)
        total_range = max(self.high - self.low, 1e-9)
        return max(self.high - candle_high, 0.0) / total_range

    @property
    def lower_wick_ratio(self) -> float:
        candle_low = min(self.open, self.close)
        total_range = max(self.high - self.low, 1e-9)
        return max(candle_low - self.low, 0.0) / total_range

    @property
    def taker_buy_sell_ratio(self) -> Optional[float]:
        taker_sell_quote = self.quote_volume - self.taker_buy_quote_volume
        if taker_sell_quote <= 0:
            return None
        return self.taker_buy_quote_volume / taker_sell_quote


@dataclass(frozen=True)
class FundingPoint:
    symbol: str
    timestamp: int
    funding_rate: float
    mark_price: Optional[float] = None


@dataclass(frozen=True)
class OpenInterestPoint:
    symbol: str
    timestamp: int
    open_interest: float
    open_interest_value: float


@dataclass(frozen=True)
class RatioPoint:
    symbol: str
    timestamp: int
    long_account: float
    short_account: float
    long_short_ratio: float


@dataclass(frozen=True)
class TakerRatioPoint:
    symbol: str
    timestamp: int
    buy_sell_ratio: float
    buy_volume: float
    sell_volume: float


@dataclass(frozen=True)
class LiquidationPoint:
    symbol: str
    timestamp: int
    liquidation_usd: float


@dataclass(frozen=True)
class DepthLevel:
    price: float
    quantity: float

    @property
    def notional(self) -> float:
        return self.price * self.quantity


@dataclass(frozen=True)
class DepthSnapshot:
    symbol: str
    timestamp: int
    bids: tuple[DepthLevel, ...]
    asks: tuple[DepthLevel, ...]

    @property
    def best_bid(self) -> float:
        return self.bids[0].price if self.bids else 0.0

    @property
    def best_ask(self) -> float:
        return self.asks[0].price if self.asks else 0.0

    @property
    def bid_notional(self) -> float:
        return sum(level.notional for level in self.bids)

    @property
    def ask_notional(self) -> float:
        return sum(level.notional for level in self.asks)

    @property
    def mid_price(self) -> float:
        if self.best_bid and self.best_ask:
            return (self.best_bid + self.best_ask) / 2
        return self.best_bid or self.best_ask


@dataclass(frozen=True)
class AlignedMarketFrame:
    symbol: str
    interval: str
    timestamp: int
    price_bar: PriceBar
    funding_rate: Optional[float] = None
    open_interest: Optional[float] = None
    open_interest_value: Optional[float] = None
    global_account_ratio: Optional[float] = None
    top_account_ratio: Optional[float] = None
    top_position_ratio: Optional[float] = None
    taker_buy_sell_ratio: Optional[float] = None
    taker_buy_volume: Optional[float] = None
    taker_sell_volume: Optional[float] = None
    liquidation_usd: Optional[float] = None
    book_depth_usd: Optional[float] = None
    quote_volume_proxy: Optional[float] = None
    notes: tuple[str, ...] = ()

    @property
    def close(self) -> float:
        return self.price_bar.close

    @property
    def high(self) -> float:
        return self.price_bar.high

    @property
    def low(self) -> float:
        return self.price_bar.low

    @property
    def open(self) -> float:
        return self.price_bar.open

    @property
    def body_return(self) -> float:
        return self.price_bar.body_return

    @property
    def range_pct(self) -> float:
        return self.price_bar.range_pct

    @property
    def upper_wick_ratio(self) -> float:
        return self.price_bar.upper_wick_ratio

    @property
    def lower_wick_ratio(self) -> float:
        return self.price_bar.lower_wick_ratio


@dataclass(frozen=True)
class ManipulationRegimeScore:
    symbol: str
    total_score: float
    cycle_frequency_score: float
    oi_quality_score: float
    vol_oi_quality_score: float
    volatility_score: float
    funding_anomaly_score: float
    depth_score: float
    liquidation_cluster_score: float
    component_scores: dict[str, float] = field(default_factory=dict)
    reason_codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class WatchlistCandidate:
    symbol: str
    regime_score: float
    reasons: tuple[str, ...]
    median_quote_volume: float
    median_open_interest_value: float
    median_vol_oi: float
    recent_depth_usd: Optional[float]


def median_or_zero(values: list[float]) -> float:
    ordered = sorted(v for v in values if v is not None)
    if not ordered:
        return 0.0
    midpoint = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[midpoint]
    return (ordered[midpoint - 1] + ordered[midpoint]) / 2


def avg_or_zero(values: list[float]) -> float:
    cleaned = [value for value in values if value is not None]
    return mean(cleaned) if cleaned else 0.0
