# Methodology

## Closed-bar and no-lookahead rule

Signals are evaluated only from information available on completed market bars.
The test suite checks that a candidate event is not emitted until the relevant
confirmation bar has closed. Features and backtests must preserve the same time
boundary.

## Execution-aware evaluation

Backtest and paper workflows model fees, participation-based slippage, depth,
funding, stop rules, and exit assumptions. These are assumptions to inspect,
not guarantees of a fill or profitability.

## Split discipline

The public core supports time, symbol, and regime splits. A result should be
interpreted against its declared population and split rather than selected
post hoc from a favorable sample.

## Fail closed

Missing inputs, unsafe depth, estimated slippage, and risk limits are reasons
to reject or pause a research decision. Failed hypotheses and insufficient
evidence remain part of the record.
