from crime_perp_lab.domain.models import AlignedMarketFrame, PriceBar
from crime_perp_lab.signals.combo_v4a_v8 import ComboV4AV8Strategy
from crime_perp_lab.signals.early_breakdown_short import EarlyBreakdownShortConfig, EarlyBreakdownShortStrategy
from crime_perp_lab.signals.price_oi_divergence_short import (
    PriceOIDivergenceShortConfig,
    PriceOIDivergenceShortStrategy,
)
from crime_perp_lab.signals.spike_oi_drop_short import SpikeOIDropShortConfig, SpikeOIDropShortStrategy


def _frame(
    index: int,
    *,
    open_price: float,
    high: float,
    low: float,
    close: float,
    open_interest=None,
    taker_ratio=None,
) -> AlignedMarketFrame:
    bar = PriceBar(
        symbol="TESTUSDT",
        interval="30m",
        open_time=index,
        close_time=index + 1,
        open=open_price,
        high=high,
        low=low,
        close=close,
        volume=10_000.0,
        quote_volume=80_000.0,
        trade_count=100,
        taker_buy_base_volume=4_000.0,
        taker_buy_quote_volume=40_000.0,
    )
    return AlignedMarketFrame(
        symbol="TESTUSDT",
        interval="30m",
        timestamp=index,
        price_bar=bar,
        open_interest=open_interest,
        open_interest_value=30_000.0 if open_interest is not None else None,
        taker_buy_sell_ratio=taker_ratio,
        quote_volume_proxy=80_000.0,
        book_depth_usd=20_000.0,
    )


def test_early_breakdown_signal_waits_until_breakdown_bar() -> None:
    frames = [
        _frame(0, open_price=10.0, high=10.2, low=9.9, close=10.1, taker_ratio=1.1, open_interest=1000.0),
        _frame(1, open_price=10.1, high=11.0, low=10.0, close=10.9, taker_ratio=1.05, open_interest=1100.0),
        _frame(2, open_price=10.9, high=12.0, low=10.7, close=11.8, taker_ratio=1.02, open_interest=1200.0),
        _frame(3, open_price=11.8, high=13.2, low=11.7, close=13.0, taker_ratio=1.00, open_interest=1150.0),
        _frame(4, open_price=13.0, high=13.1, low=12.0, close=12.1, taker_ratio=0.90, open_interest=1050.0),
    ]
    strategy = EarlyBreakdownShortStrategy(EarlyBreakdownShortConfig(lookback_bars=4))
    assert strategy.evaluate(frames, 3, 0.8) is None
    event = strategy.evaluate(frames, 4, 0.8)
    assert event is not None
    assert event.strategy_id == "early_breakdown_short"
    assert event.metadata["config_hash"] == strategy.get_config_hash()


def test_price_oi_divergence_signal_triggers_on_price_up_oi_down() -> None:
    frames = [
        _frame(index, open_price=10 + index * 0.1, high=10.5 + index * 0.2, low=9.9 + index * 0.1, close=10.2 + index * 0.25, open_interest=1000 - index * 20)
        for index in range(8)
    ]
    strategy = PriceOIDivergenceShortStrategy(PriceOIDivergenceShortConfig(lookback_bars=6))
    event = strategy.evaluate(frames, 7, 0.5)
    assert event is not None
    assert event.strategy_id == "price_oi_divergence_short"
    assert event.metadata["config_hash"] == strategy.get_config_hash()


def test_spike_oi_drop_signal_uses_current_bar_without_future_data() -> None:
    frames = [
        _frame(0, open_price=10.0, high=10.2, low=9.9, close=10.1, open_interest=1_000.0),
        _frame(1, open_price=10.1, high=10.5, low=10.0, close=10.4, open_interest=1_020.0),
        _frame(2, open_price=10.4, high=10.8, low=10.2, close=10.7, open_interest=1_030.0),
        _frame(3, open_price=10.7, high=11.8, low=10.6, close=10.9, open_interest=880.0),
    ]
    strategy = SpikeOIDropShortStrategy(SpikeOIDropShortConfig(lookback_bars=3))
    assert strategy.evaluate(frames, 2, 0.8) is None
    event = strategy.evaluate(frames, 3, 0.8)
    assert event is not None
    assert event.strategy_id == "spike_oi_drop_short"
    assert event.metadata["config_hash"] == strategy.get_config_hash()


# --- requires_open_interest declarations ---
#
# scanner.loop._evaluate_strategies logs a missing_open_interest readiness
# row only for strategies where this is true (see
# test_long_shadow_guards.py's test_missing_oi_readiness_row_is_scoped_to_
# strategies_that_need_it for the loop-side behaviour that consumes it).
# These four all reject unconditionally on current.open_interest is None
# somewhere in evaluate() (early_breakdown_short's only conditionally, via
# its own config flag) -- each must declare it, or that rejection happens
# with no readiness row explaining why, exactly the silent gap this
# attribute exists to close.

def test_price_oi_divergence_short_declares_requires_open_interest() -> None:
    assert PriceOIDivergenceShortStrategy().requires_open_interest is True


def test_spike_oi_drop_short_declares_requires_open_interest() -> None:
    assert SpikeOIDropShortStrategy().requires_open_interest is True


def test_combo_v4a_v8_declares_requires_open_interest() -> None:
    assert ComboV4AV8Strategy().requires_open_interest is True


def test_early_breakdown_short_requires_open_interest_tracks_its_own_config() -> None:
    # Default config: require_oi_available=True.
    assert EarlyBreakdownShortStrategy().requires_open_interest is True
    # Explicitly turned off: the declaration must follow, not stay fixed.
    off = EarlyBreakdownShortStrategy(EarlyBreakdownShortConfig(require_oi_available=False))
    assert off.requires_open_interest is False
