"""Causal features for the long-only Manipulation signal-quality model."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from math import isfinite, log1p
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .models import Stock


FEATURE_SCHEMA_VERSION = "SIGNAL_QUALITY_FEATURES_V1"

CONTINUOUS_FEATURE_NAMES = (
    "opening_range_atr",
    "red_body_fraction",
    "close_location",
    "upper_wick_fraction",
    "lower_wick_fraction",
    "atr_price_fraction",
    "log_opening_dollar_volume",
    "relative_opening_volume_20",
    "v2_score",
    "v2_rank_percentile",
    "prior_close_trend_20",
)

MISSING_INDICATOR_NAMES = (
    "relative_opening_volume_missing",
    "v2_context_missing",
    "prior_close_trend_20_missing",
)

MODEL_FEATURE_NAMES = (
    CONTINUOUS_FEATURE_NAMES
    + MISSING_INDICATOR_NAMES
)

NEW_YORK = ZoneInfo("America/New_York")


class SignalQualityFeatureError(ValueError):
    """Raised when a signal cannot produce a valid causal feature row."""


@dataclass(frozen=True)
class SignalQualityFeatures:
    trading_date: str
    symbol: str
    opening_range_atr: float
    red_body_fraction: float
    close_location: float
    upper_wick_fraction: float
    lower_wick_fraction: float
    atr_price_fraction: float
    log_opening_dollar_volume: float
    relative_opening_volume_20: float | None
    v2_score: float | None
    v2_rank_percentile: float | None
    prior_close_trend_20: float | None
    relative_opening_volume_missing: float
    v2_context_missing: float
    prior_close_trend_20_missing: float

    def model_mapping(self) -> dict[str, float | None]:
        return {
            name: getattr(self, name)
            for name in MODEL_FEATURE_NAMES
        }


def _trading_date(value: date | str) -> date:
    if isinstance(value, datetime):
        raise SignalQualityFeatureError(
            "trading date must not include a time"
        )
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as error:
        raise SignalQualityFeatureError(
            "trading date must be a valid ISO date"
        ) from error


def _timestamp(value: Any) -> datetime:
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _bar_date(bar: dict[str, Any]) -> date:
    return _timestamp(bar["t"]).astimezone(NEW_YORK).date()


def _finite_float(
    value: Any,
    *,
    label: str,
) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise SignalQualityFeatureError(
            f"{label} must be finite"
        ) from error
    if not isfinite(result):
        raise SignalQualityFeatureError(
            f"{label} must be finite"
        )
    return result


def _valid_prior_values(
    bars: Iterable[dict[str, Any]],
    *,
    cutoff: date,
    field: str,
    positive: bool,
) -> list[float]:
    by_date: dict[date, tuple[datetime, float]] = {}
    for bar in bars:
        try:
            timestamp = _timestamp(bar["t"])
            bar_date = timestamp.astimezone(NEW_YORK).date()
            value = float(bar[field])
        except (KeyError, TypeError, ValueError):
            continue
        if (
            bar_date >= cutoff
            or not isfinite(value)
            or (positive and value <= 0.0)
        ):
            continue
        existing = by_date.get(bar_date)
        if existing is None or timestamp > existing[0]:
            by_date[bar_date] = (timestamp, value)
    return [
        value
        for _, value in sorted(by_date.values())[-20:]
    ]


def _v2_context(
    *,
    v2_score: float | None,
    v2_rank: int | None,
    v2_eligible_count: int | None,
) -> tuple[float | None, float | None, float]:
    supplied = (
        v2_score is not None,
        v2_rank is not None,
        v2_eligible_count is not None,
    )
    if not any(supplied):
        return None, None, 1.0
    if not all(supplied):
        raise SignalQualityFeatureError(
            "V2 context must be complete or entirely absent"
        )
    if (
        isinstance(v2_rank, bool)
        or not isinstance(v2_rank, int)
        or isinstance(v2_eligible_count, bool)
        or not isinstance(v2_eligible_count, int)
        or v2_eligible_count < 1
        or v2_rank < 1
        or v2_rank > v2_eligible_count
    ):
        raise SignalQualityFeatureError(
            "V2 rank must be within the eligible count"
        )
    score = _finite_float(v2_score, label="V2 score")
    percentile = (
        (v2_eligible_count - v2_rank)
        / (v2_eligible_count - 1)
        if v2_eligible_count > 1
        else 1.0
    )
    return score, percentile, 0.0


def build_signal_quality_features(
    *,
    trading_date: date | str,
    stock: Stock,
    prior_opening_bars: Iterable[dict[str, Any]],
    prior_daily_bars: Iterable[dict[str, Any]],
    v2_score: float | None = None,
    v2_rank: int | None = None,
    v2_eligible_count: int | None = None,
) -> SignalQualityFeatures:
    """Build a feature row using only the opening bar and prior dates."""
    cutoff = _trading_date(trading_date)
    if not isinstance(stock, Stock):
        raise SignalQualityFeatureError("stock must be a Stock")
    if stock.signal != "INVEST":
        raise SignalQualityFeatureError(
            "only INVEST signals can be scored"
        )
    if not isinstance(stock.opening_bar, dict):
        raise SignalQualityFeatureError(
            "opening bar is required"
        )

    bar = stock.opening_bar
    try:
        open_price = _finite_float(
            bar["o"], label="opening price"
        )
        high = _finite_float(bar["h"], label="opening high")
        low = _finite_float(bar["l"], label="opening low")
        close = _finite_float(bar["c"], label="opening close")
        volume = _finite_float(
            bar["v"], label="opening volume"
        )
    except KeyError as error:
        raise SignalQualityFeatureError(
            "opening bar is incomplete"
        ) from error

    if min(open_price, high, low, close) <= 0.0:
        raise SignalQualityFeatureError(
            "opening prices must be positive"
        )
    candle_range = high - low
    if candle_range <= 0.0:
        raise SignalQualityFeatureError(
            "opening range must be positive"
        )
    if not (
        low <= open_price <= high
        and low <= close <= high
    ):
        raise SignalQualityFeatureError(
            "opening prices must lie within the range"
        )
    if open_price <= close:
        raise SignalQualityFeatureError(
            "opening candle must be red"
        )
    if volume < 0.0:
        raise SignalQualityFeatureError(
            "opening volume must be non-negative"
        )

    atr = _finite_float(stock.atr, label="ATR")
    if atr <= 0.0:
        raise SignalQualityFeatureError(
            "ATR must be positive"
        )

    prior_closes = _valid_prior_values(
        prior_daily_bars,
        cutoff=cutoff,
        field="c",
        positive=True,
    )
    if not prior_closes:
        raise SignalQualityFeatureError(
            "at least one prior close is required"
        )
    prior_close = prior_closes[-1]

    prior_volumes = _valid_prior_values(
        prior_opening_bars,
        cutoff=cutoff,
        field="v",
        positive=True,
    )
    if len(prior_volumes) >= 5:
        mean_prior_volume = sum(prior_volumes) / len(
            prior_volumes
        )
        relative_volume = volume / mean_prior_volume
        relative_volume_missing = 0.0
    else:
        relative_volume = None
        relative_volume_missing = 1.0

    if len(prior_closes) >= 20:
        mean_prior_close = sum(prior_closes) / len(
            prior_closes
        )
        prior_close_trend = prior_close / mean_prior_close - 1.0
        trend_missing = 0.0
    else:
        prior_close_trend = None
        trend_missing = 1.0

    score, rank_percentile, v2_missing = _v2_context(
        v2_score=v2_score,
        v2_rank=v2_rank,
        v2_eligible_count=v2_eligible_count,
    )

    typical_price = (high + low + close) / 3.0
    values = {
        "opening_range_atr": candle_range / atr,
        "red_body_fraction": (
            open_price - close
        ) / candle_range,
        "close_location": (close - low) / candle_range,
        "upper_wick_fraction": (
            high - max(open_price, close)
        ) / candle_range,
        "lower_wick_fraction": (
            min(open_price, close) - low
        ) / candle_range,
        "atr_price_fraction": atr / prior_close,
        "log_opening_dollar_volume": log1p(
            volume * typical_price
        ),
    }
    if not all(isfinite(value) for value in values.values()):
        raise SignalQualityFeatureError(
            "derived features must be finite"
        )

    return SignalQualityFeatures(
        trading_date=cutoff.isoformat(),
        symbol=stock.symbol,
        relative_opening_volume_20=relative_volume,
        v2_score=score,
        v2_rank_percentile=rank_percentile,
        prior_close_trend_20=prior_close_trend,
        relative_opening_volume_missing=(
            relative_volume_missing
        ),
        v2_context_missing=v2_missing,
        prior_close_trend_20_missing=trend_missing,
        **values,
    )
