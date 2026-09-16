# Reproducible synthetic experiment

The repository ships only synthetic market frames. The experiment does not
call an exchange or consume a credential.

```bash
pytest -q tests/test_regime_scoring.py tests/test_signals.py tests/test_backtest.py tests/test_risk.py tests/test_public_fixture_contract.py
```

The tests demonstrate five research properties:

1. A synthetic pump/dump sequence can be represented as a regime-score input.
2. A short-side signal waits for its required confirmation.
3. A backtest creates a reproducible trade record from synthetic frames.
4. Risk conditions reject insufficient depth and enforce a pause latch.
5. The checked-in fixture contains no account, credential, or production data.

These tests validate software and research contracts; they do not validate a
strategy's future economic performance.
