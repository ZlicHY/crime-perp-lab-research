from dataclasses import dataclass

from typing import Optional

from crime_perp_lab.backtest.engine import BacktestEngine
from crime_perp_lab.domain.models import AlignedMarketFrame, PriceBar
from crime_perp_lab.signals.base import SignalEvent, SignalStrategy


def _frame(index: int, close: float, high: Optional[float] = None, low: Optional[float] = None) -> AlignedMarketFrame:
    bar = PriceBar(
        symbol="TESTUSDT",
        interval="30m",
        open_time=index * 1_800_000,
        close_time=(index + 1) * 1_800_000,
        open=close,
        high=high if high is not None else close * 1.01,
        low=low if low is not None else close * 0.99,
        close=close,
        volume=10_000.0,
        quote_volume=10_000_000.0,
        trade_count=50,
        taker_buy_base_volume=4_000.0,
        taker_buy_quote_volume=45_000.0,
    )
    return AlignedMarketFrame(
        symbol="TESTUSDT",
        interval="30m",
        timestamp=bar.open_time,
        price_bar=bar,
        quote_volume_proxy=10_000_000.0,
        book_depth_usd=500_000.0,
    )


@dataclass
class OneShotStrategy(SignalStrategy):
    strategy_id: str = "oneshot_short"
    research_name: str = "TEST"

    def evaluate(self, frames, index, regime_score):
        if index != 1:
            return None
        frame = frames[index]
        return SignalEvent(
            symbol=frame.symbol,
            strategy_id=self.strategy_id,
            research_name=self.research_name,
            regime_score=regime_score,
            trigger_ts=frame.timestamp,
            entry_reference=frame.close,
            stop_rule="stop_loss_pct=0.01",
            trail_rule="trail_rebound_pct=0.01",
            max_hold_minutes=30,
            reason_codes=("test_entry",),
            metadata={"stop_loss_pct": 0.01, "trail_rebound_pct": 0.01},
        )


def test_backtest_engine_produces_summary_and_trade() -> None:
    frames = {
        "TESTUSDT": [
            _frame(0, 10.0),
            _frame(1, 12.0),
            _frame(2, 11.0),
            _frame(3, 10.5),
        ]
    }
    result = BacktestEngine(position_notional_usd=100.0).run(
        frames_by_symbol=frames,
        regime_scores={"TESTUSDT": 0.8},
        strategies=[OneShotStrategy()],
    )
    assert result.summaries
    summary = result.summaries[0]
    assert summary.signal_count == 1
    assert summary.trade_count == 1
    assert "oneshot_short" in result.to_dict()["summaries"][0]["strategy_id"]
