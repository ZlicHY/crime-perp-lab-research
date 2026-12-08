# Perpetual Futures Research Lab

**Python / SQLite / pytest**

A research sandbox for turning market hypotheses into reproducible
experiments. It evaluates signals on completed bars, accounts for execution
costs in replay, and uses synthetic failure cases to show where local risk
controls stop being sufficient.

## Start Here

```bash
# Standard library only; no credentials or network calls.
python3 examples/dispatch_boundary.py
```

The [dispatch case study](docs/DISPATCH_BOUNDARY.md) uses two SQLite
connections to replay a loss before, after, and during a simulated send. It
shows why a database permit can prevent duplicate local claims without
guaranteeing safe external dispatch. **The example contains no exchange
adapter.**

For the signal, backtest, and risk tests:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m pytest -q
```

Installing dependencies may require internet access. The tests themselves use
synthetic inputs and do not call an exchange or submit orders.

## What to Review

| Area | What the project demonstrates |
| --- | --- |
| [Research methodology](docs/METHODOLOGY.md) | Time-aligned market frames, closed-bar signals, and time, symbol, and regime splits. |
| [Synthetic research experiment](docs/REPRODUCIBLE_EXPERIMENT.md) | Reproducible strategy, fee, slippage, funding, and risk-check examples to inspect rather than infer from a performance chart. |
| [Architecture](docs/ARCHITECTURE.md) | How signals, replay, paper state, and risk rejection fit together, and where the public edition stops. |
| [Dispatch case study](docs/DISPATCH_BOUNDARY.md) | Original-ID retention, a cross-connection timing counterexample, and why a writer lock is not held across I/O. |

## Scope

The research core models perpetual-futures market frames and includes short-side
signal hypotheses, a backtest engine, a paper state machine, and risk guards.
The examples and tests establish software behavior, not a trading edge.

This independent research edition contains no live order placement, private
configuration, production records, or deployment tooling. Paper, shadow, and
live results are not interchangeable. This is not investment advice, a
profitability claim, or a production trading system.
