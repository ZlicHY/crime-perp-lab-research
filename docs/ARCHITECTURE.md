# Architecture

```text
Synthetic market frames
        |
        v
Alignment + regime scoring
        |
        v
Short-side signal hypotheses
        |
        v
Execution-aware backtest / paper state machine
        |
        +--> accepted research record
        |
        +--> fail-closed rejection or pause
```

The public build deliberately stops at research and paper/shadow evaluation.
It contains no credential handling, order placement, deployment configuration,
webhook delivery, or private runtime state.

## Evidence boundary

Each stage answers a narrower question:

1. **Backtest:** did the hypothesis survive declared historical assumptions?
2. **Paper:** can state transitions, fees, slippage, and risk checks be replayed?
3. **Shadow:** would a forward observation preserve the same data contract?
4. **Live:** intentionally outside this public research repository.

Passing one stage does not authorize the next.

The [dispatch boundary example](DISPATCH_BOUNDARY.md) is a separate synthetic
SQLite experiment. It illustrates local admission and a cross-connection race;
it does not extend the research pipeline into live trading.
