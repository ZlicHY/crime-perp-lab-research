# Crime Perp Lab — Research Edition

A research-first perpetual-futures lab for testing market hypotheses under
closed-bar, no-lookahead, and execution-aware constraints.

The included research modules use public Binance USD-M Futures market-data
schemas. This is an independent project and is not affiliated with or endorsed
by Binance.

## Portfolio focus

This repository is an internship portfolio artifact. It demonstrates research
engineering rather than a profitable trading strategy:

- signal evaluation using only completed bars;
- explicit separation between backtest, paper, shadow, and live evidence;
- fees, slippage, funding, and depth treated as evaluation assumptions;
- risk and data-quality failures that reject or pause a decision;
- reproducible synthetic tests, including negative and rejection cases.

It is **not** investment advice, a live-trading system, a production service,
or a claim of historical or future profitability.

## What is included

The public research core contains:

- market-frame alignment and a `manipulation_regime_score` for watchlist research;
- three short-side signal hypotheses: early breakdown, price/OI divergence, and
  spike/OI drop;
- time, symbol, and regime splits;
- execution-aware backtest and paper-trading state machines;
- fail-closed risk guards and synthetic unit tests.

The project records a strategy as *not evaluable* or *paused* when its data or
execution assumptions are not trustworthy. A return curve alone is not treated
as evidence of deployability.

## Quick start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest -q
```

All tests use synthetic inputs and make no network, exchange, VPS, or trading
calls.

## Read next

- [Architecture](docs/ARCHITECTURE.md)
- [Methodology](docs/METHODOLOGY.md)
- [Reproducible experiment](docs/REPRODUCIBLE_EXPERIMENT.md)

## Limitations

- The research build does not contain credentials, deployment code, private
  market captures, account records, webhooks, or runtime databases.
- Public market data is incomplete for cross-venue positioning and
  liquidations; proxies must be identified as proxies.
- Backtest, paper, shadow, and live execution are different evidence levels.
- The included hypotheses are exploratory and are not recommendations to trade.
