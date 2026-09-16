from crime_perp_lab.domain.models import DepthLevel, DepthSnapshot, FundingPoint, OpenInterestPoint, PriceBar
from crime_perp_lab.features.manipulation_regime import compute_regime_score, detect_pump_dump_cycles


def _bar(symbol: str, open_time: int, open_price: float, high: float, low: float, close: float, quote_volume: float = 100_000.0) -> PriceBar:
    return PriceBar(
        symbol=symbol,
        interval="30m",
        open_time=open_time,
        close_time=open_time + 1_800_000,
        open=open_price,
        high=high,
        low=low,
        close=close,
        volume=10_000.0,
        quote_volume=quote_volume,
        trade_count=100,
        taker_buy_base_volume=4_000.0,
        taker_buy_quote_volume=45_000.0,
    )


def test_detect_pump_dump_cycles_finds_large_move_cycle() -> None:
    bars = [
        _bar("TESTUSDT", 0, 10.0, 10.2, 9.8, 10.1),
        _bar("TESTUSDT", 1, 10.1, 12.8, 10.0, 12.4),
        _bar("TESTUSDT", 2, 12.4, 13.4, 12.0, 13.0),
        _bar("TESTUSDT", 3, 13.0, 13.2, 10.5, 10.8),
        _bar("TESTUSDT", 4, 10.8, 11.0, 9.7, 10.0),
    ]
    cycles = detect_pump_dump_cycles(
        bars,
        min_cycle_move_pct=0.20,
        max_cycle_move_pct=0.50,
        min_dump_pct=0.15,
        max_cycle_bars=10,
    )
    assert cycles


def test_compute_regime_score_penalizes_high_vol_oi_and_rewards_cycles() -> None:
    bars = [
        _bar("TESTUSDT", 0, 10.0, 10.2, 9.8, 10.1, quote_volume=80_000.0),
        _bar("TESTUSDT", 1, 10.1, 12.8, 10.0, 12.4, quote_volume=90_000.0),
        _bar("TESTUSDT", 2, 12.4, 13.4, 12.0, 13.0, quote_volume=95_000.0),
        _bar("TESTUSDT", 3, 13.0, 13.2, 10.5, 10.8, quote_volume=88_000.0),
        _bar("TESTUSDT", 4, 10.8, 11.0, 9.7, 10.0, quote_volume=84_000.0),
    ]
    oi = [
        OpenInterestPoint("TESTUSDT", 0, 1_000.0, 30_000.0),
        OpenInterestPoint("TESTUSDT", 1, 980.0, 30_000.0),
        OpenInterestPoint("TESTUSDT", 2, 960.0, 29_500.0),
        OpenInterestPoint("TESTUSDT", 3, 940.0, 29_000.0),
        OpenInterestPoint("TESTUSDT", 4, 920.0, 28_500.0),
    ]
    funding = [FundingPoint("TESTUSDT", 0, 0.001)]
    depth = DepthSnapshot(
        symbol="TESTUSDT",
        timestamp=0,
        bids=(DepthLevel(10.0, 3_000.0),),
        asks=(DepthLevel(10.1, 3_200.0),),
    )
    score = compute_regime_score("TESTUSDT", bars=bars, oi_points=oi, funding_points=funding, depth_snapshot=depth)
    assert score.total_score > 0.0
    assert score.cycle_frequency_score > 0.0
