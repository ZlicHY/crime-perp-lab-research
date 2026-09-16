from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from crime_perp_lab.domain.models import (
    DepthSnapshot,
    FundingPoint,
    ManipulationRegimeScore,
    OpenInterestPoint,
    PriceBar,
    WatchlistCandidate,
    median_or_zero,
)


@dataclass
class RegimeScorerConfig:
    min_cycle_move_pct: float = 0.20
    max_cycle_move_pct: float = 0.50
    min_dump_pct: float = 0.15
    max_cycle_bars: int = 192
    target_cycle_count: int = 5
    ideal_vol_oi_ratio: float = 4.0
    max_bad_vol_oi_ratio: float = 20.0
    target_median_range_pct: float = 0.08
    strong_funding_abs: float = 0.0012
    min_depth_usd: float = 20_000.0

    # OI share scoring (Coinglass)
    oi_share_high_pct: float = 60.0     # Binance share > 60% → score 1.0
    oi_share_low_pct: float = 20.0      # Binance share < 20% → score 0.0
    oi_share_proxy_default: float = 0.5  # fallback when no Coinglass data

    # Vol/OI downweight for watchlist
    vol_oi_downweight_threshold: float = 12.0  # vol/OI > 12 → possible wash
    vol_oi_downweight_factor: float = 0.7      # multiply regime score by this


def _clamp(value: float, lower: float = 0.0, upper: float = 1.0) -> float:
    return max(lower, min(value, upper))


def detect_pump_dump_cycles(
    bars: list[PriceBar],
    *,
    min_cycle_move_pct: float,
    max_cycle_move_pct: float,
    min_dump_pct: float,
    max_cycle_bars: int,
) -> list[tuple[int, int, int]]:
    cycles: list[tuple[int, int, int]] = []
    if len(bars) < 3:
        return cycles
    index = 0
    while index < len(bars) - 2:
        start_bar = bars[index]
        search_end = min(len(bars), index + max_cycle_bars + 1)
        window = bars[index + 1 : search_end]
        if not window:
            break
        peak_offset = max(range(len(window)), key=lambda offset: window[offset].high)
        peak_index = index + 1 + peak_offset
        peak_bar = bars[peak_index]
        if start_bar.low <= 0:
            index += 1
            continue
        pump_pct = (peak_bar.high - start_bar.low) / start_bar.low
        if pump_pct < min_cycle_move_pct or pump_pct > max_cycle_move_pct:
            index += 1
            continue
        dump_window = bars[peak_index + 1 : search_end]
        if not dump_window:
            break
        trough_offset = min(range(len(dump_window)), key=lambda offset: dump_window[offset].low)
        trough_index = peak_index + 1 + trough_offset
        trough_bar = bars[trough_index]
        if peak_bar.high <= 0:
            index += 1
            continue
        dump_pct = (peak_bar.high - trough_bar.low) / peak_bar.high
        if dump_pct >= min_dump_pct:
            cycles.append((index, peak_index, trough_index))
            index = trough_index + 1
            continue
        index += 1
    return cycles


def _score_vol_oi(median_vol_oi: float, config: RegimeScorerConfig) -> float:
    if median_vol_oi <= config.ideal_vol_oi_ratio:
        return 1.0
    if median_vol_oi >= config.max_bad_vol_oi_ratio:
        return 0.0
    return _clamp(1.0 - (median_vol_oi - config.ideal_vol_oi_ratio) / (config.max_bad_vol_oi_ratio - config.ideal_vol_oi_ratio))


def _score_depth(depth_usd: Optional[float], config: RegimeScorerConfig) -> float:
    if depth_usd is None or depth_usd <= 0:
        return 0.0
    return _clamp(depth_usd / config.min_depth_usd)


def _score_oi_share(
    binance_oi_share_pct: Optional[float],
    config: RegimeScorerConfig,
) -> tuple[float, bool]:
    """Score Binance OI share concentration.

    Higher Binance OI share = more MM control = higher manipulation score.
    Returns (score, is_proxy).
    """
    if binance_oi_share_pct is None:
        return config.oi_share_proxy_default, True

    if binance_oi_share_pct >= config.oi_share_high_pct:
        return 1.0, False
    if binance_oi_share_pct <= config.oi_share_low_pct:
        return 0.0, False

    score = (binance_oi_share_pct - config.oi_share_low_pct) / (
        config.oi_share_high_pct - config.oi_share_low_pct
    )
    return _clamp(score), False


def compute_regime_score(
    symbol: str,
    *,
    bars: list[PriceBar],
    oi_points: list[OpenInterestPoint],
    funding_points: list[FundingPoint],
    depth_snapshot: Optional[DepthSnapshot] = None,
    liquidation_cluster_score: Optional[float] = None,
    binance_oi_share_pct: Optional[float] = None,
    config: Optional[RegimeScorerConfig] = None,
) -> ManipulationRegimeScore:
    cfg = config or RegimeScorerConfig()
    cycles = detect_pump_dump_cycles(
        bars,
        min_cycle_move_pct=cfg.min_cycle_move_pct,
        max_cycle_move_pct=cfg.max_cycle_move_pct,
        min_dump_pct=cfg.min_dump_pct,
        max_cycle_bars=cfg.max_cycle_bars,
    )
    cycle_frequency_score = _clamp(len(cycles) / cfg.target_cycle_count)
    oi_share_score, is_oi_proxy = _score_oi_share(binance_oi_share_pct, cfg)
    reason_codes: list[str] = []
    if is_oi_proxy:
        reason_codes.append("oi_share_proxy_unavailable")
    if not oi_points:
        reason_codes.append("oi_data_missing")
    vol_oi_values = []
    oi_by_ts = {point.timestamp: point for point in oi_points}
    for bar in bars:
        point = oi_by_ts.get(bar.open_time)
        if point is None or point.open_interest_value <= 0:
            continue
        vol_oi_values.append(bar.quote_volume / point.open_interest_value)
    median_vol_oi = median_or_zero(vol_oi_values)
    vol_oi_quality_score = _score_vol_oi(median_vol_oi, cfg)
    volatility_score = _clamp(median_or_zero([bar.range_pct for bar in bars]) / cfg.target_median_range_pct)
    median_abs_funding = median_or_zero([abs(point.funding_rate) for point in funding_points])
    funding_anomaly_score = _clamp(median_abs_funding / cfg.strong_funding_abs)
    depth_usd = None
    if depth_snapshot is not None:
        depth_usd = min(depth_snapshot.bid_notional, depth_snapshot.ask_notional)
    depth_score = _score_depth(depth_usd, cfg)
    liquidation_score = liquidation_cluster_score if liquidation_cluster_score is not None else 0.0
    if liquidation_cluster_score is None:
        reason_codes.append("liquidation_cluster_missing")
    component_scores = {
        "cycle_frequency": cycle_frequency_score,
        "oi_quality": oi_share_score,
        "vol_oi_quality": vol_oi_quality_score,
        "volatility": volatility_score,
        "funding_anomaly": funding_anomaly_score,
        "depth": depth_score,
        "liquidation_cluster": liquidation_score,
    }
    total_score = (
        0.28 * cycle_frequency_score
        + 0.10 * oi_share_score
        + 0.22 * vol_oi_quality_score
        + 0.14 * volatility_score
        + 0.10 * funding_anomaly_score
        + 0.10 * depth_score
        + 0.06 * liquidation_score
    )
    if cycle_frequency_score >= 0.8:
        reason_codes.append("high_cycle_frequency")
    if vol_oi_quality_score <= 0.35:
        reason_codes.append("high_vol_oi_possible_wash_volume")
    if depth_score <= 0.35:
        reason_codes.append("thin_depth_penalty")
    return ManipulationRegimeScore(
        symbol=symbol,
        total_score=round(total_score, 4),
        cycle_frequency_score=round(cycle_frequency_score, 4),
        oi_quality_score=round(oi_share_score, 4),
        vol_oi_quality_score=round(vol_oi_quality_score, 4),
        volatility_score=round(volatility_score, 4),
        funding_anomaly_score=round(funding_anomaly_score, 4),
        depth_score=round(depth_score, 4),
        liquidation_cluster_score=round(liquidation_score, 4),
        component_scores={key: round(value, 4) for key, value in component_scores.items()},
        reason_codes=tuple(reason_codes),
    )


def compute_scout_score(
    bars: list[PriceBar],
    config: Optional[RegimeScorerConfig] = None,
) -> float:
    """Klines-only manipulation likelihood score for full-universe fast screening.

    Returns 0.0~1.0. Uses only cycle_frequency and volatility — the two dimensions
    available from klines alone. Does NOT call compute_regime_score() or modify
    any existing interface.

    Separate threshold (scout_threshold=0.25) from min_regime_score (0.36).
    """
    cfg = config or RegimeScorerConfig()
    if len(bars) < 20:
        return 0.0
    cycles = detect_pump_dump_cycles(
        bars,
        min_cycle_move_pct=cfg.min_cycle_move_pct,
        max_cycle_move_pct=cfg.max_cycle_move_pct,
        min_dump_pct=cfg.min_dump_pct,
        max_cycle_bars=cfg.max_cycle_bars,
    )
    cycle_score = _clamp(len(cycles) / cfg.target_cycle_count)
    vol_score = _clamp(
        median_or_zero([bar.range_pct for bar in bars]) / cfg.target_median_range_pct
    )
    # cycle weight higher (28% vs 14% in original = 2:1 ratio)
    return round(cycle_score * 0.67 + vol_score * 0.33, 4)


def build_watchlist_candidate(
    symbol: str,
    *,
    bars: list[PriceBar],
    oi_points: list[OpenInterestPoint],
    regime_score: ManipulationRegimeScore,
    depth_snapshot: Optional[DepthSnapshot] = None,
    config: Optional[RegimeScorerConfig] = None,
) -> WatchlistCandidate:
    cfg = config or RegimeScorerConfig()
    vol_oi_values = []
    oi_by_ts = {point.timestamp: point for point in oi_points}
    for bar in bars:
        point = oi_by_ts.get(bar.open_time)
        if point is None or point.open_interest_value <= 0:
            continue
        vol_oi_values.append(bar.quote_volume / point.open_interest_value)
    recent_depth_usd = None
    if depth_snapshot is not None:
        recent_depth_usd = min(depth_snapshot.bid_notional, depth_snapshot.ask_notional)

    median_vol_oi = median_or_zero(vol_oi_values)

    # Vol/OI downweight: high vol/OI suggests wash trading → reduce score
    effective_score = regime_score.total_score
    if median_vol_oi > cfg.vol_oi_downweight_threshold:
        effective_score *= cfg.vol_oi_downweight_factor

    return WatchlistCandidate(
        symbol=symbol,
        regime_score=effective_score,
        reasons=regime_score.reason_codes,
        median_quote_volume=median_or_zero([bar.quote_volume for bar in bars]),
        median_open_interest_value=median_or_zero([point.open_interest_value for point in oi_points]),
        median_vol_oi=median_vol_oi,
        recent_depth_usd=recent_depth_usd,
    )
