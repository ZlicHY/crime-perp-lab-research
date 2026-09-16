from __future__ import annotations

import random
from typing import Sequence

from crime_perp_lab.domain.models import AlignedMarketFrame


def time_split(
    frames_by_symbol: dict[str, Sequence[AlignedMarketFrame]],
    train_ratio: float = 0.7,
) -> tuple[dict[str, list[AlignedMarketFrame]], dict[str, list[AlignedMarketFrame]]]:
    train: dict[str, list[AlignedMarketFrame]] = {}
    test: dict[str, list[AlignedMarketFrame]] = {}
    for symbol, frames in frames_by_symbol.items():
        cutoff = max(int(len(frames) * train_ratio), 1)
        train[symbol] = list(frames[:cutoff])
        test[symbol] = list(frames[cutoff:])
    return train, test


def symbol_split(
    frames_by_symbol: dict[str, Sequence[AlignedMarketFrame]],
    test_fraction: float = 0.3,
    seed: int = 42,
) -> tuple[dict[str, list[AlignedMarketFrame]], dict[str, list[AlignedMarketFrame]]]:
    symbols = sorted(frames_by_symbol)
    rng = random.Random(seed)
    rng.shuffle(symbols)
    test_count = max(int(len(symbols) * test_fraction), 1) if symbols else 0
    test_symbols = set(symbols[:test_count])
    train = {symbol: list(frames) for symbol, frames in frames_by_symbol.items() if symbol not in test_symbols}
    test = {symbol: list(frames) for symbol, frames in frames_by_symbol.items() if symbol in test_symbols}
    return train, test


def regime_split(
    frames_by_symbol: dict[str, Sequence[AlignedMarketFrame]],
    regime_scores: dict[str, float],
    threshold: float = 0.5,
) -> tuple[dict[str, list[AlignedMarketFrame]], dict[str, list[AlignedMarketFrame]]]:
    high = {
        symbol: list(frames)
        for symbol, frames in frames_by_symbol.items()
        if regime_scores.get(symbol, 0.0) >= threshold
    }
    low = {
        symbol: list(frames)
        for symbol, frames in frames_by_symbol.items()
        if regime_scores.get(symbol, 0.0) < threshold
    }
    return high, low
