from datetime import date, datetime, timedelta, timezone
from math import log1p

import pytest

from trading_bot.models import Stock
from trading_bot.signal_quality_features import (
    MODEL_FEATURE_NAMES,
    SignalQualityFeatureError,
    build_signal_quality_features,
)


TRADING_DATE = date(2026, 8, 14)


def opening_bars(
    *,
    volumes: list[float],
) -> list[dict]:
    first_date = TRADING_DATE - timedelta(
        days=len(volumes)
    )
    return [
        {
            "t": datetime(
                combine_date.year,
                combine_date.month,
                combine_date.day,
                13,
                30,
                tzinfo=timezone.utc,
            ).isoformat(),
            "o": 10.0,
            "h": 10.5,
            "l": 9.5,
            "c": 10.0,
            "v": volume,
        }
        for offset, volume in enumerate(volumes)
        for combine_date in [first_date + timedelta(days=offset)]
    ]


def daily_bars(
    *,
    closes: list[float],
) -> list[dict]:
    first_date = TRADING_DATE - timedelta(
        days=len(closes)
    )
    return [
        {
            "t": datetime(
                combine_date.year,
                combine_date.month,
                combine_date.day,
                20,
                0,
                tzinfo=timezone.utc,
            ).isoformat(),
            "o": close,
            "h": close,
            "l": close,
            "c": close,
            "v": 1_000_000,
        }
        for offset, close in enumerate(closes)
        for combine_date in [first_date + timedelta(days=offset)]
    ]


def invest_stock() -> Stock:
    stock = Stock(symbol="TEST")
    stock.signal = "INVEST"
    stock.atr = 1.0
    stock.opening_bar = {
        "t": "2026-08-14T13:30:00Z",
        "o": 10.50,
        "h": 11.50,
        "l": 10.00,
        "c": 10.20,
        "v": 100_000,
    }
    return stock


def build_complete_features(**overrides):
    arguments = {
        "trading_date": "2026-08-14",
        "stock": invest_stock(),
        "prior_opening_bars": opening_bars(
            volumes=[50_000] * 20,
        ),
        "prior_daily_bars": daily_bars(
            closes=[10.0] * 20,
        ),
        "v2_score": 12.5,
        "v2_rank": 2,
        "v2_eligible_count": 5,
    }
    arguments.update(overrides)
    return build_signal_quality_features(**arguments)


def test_builds_geometry_volume_and_scanner_features() -> None:
    features = build_complete_features()

    assert features.trading_date == "2026-08-14"
    assert features.symbol == "TEST"
    assert features.opening_range_atr == pytest.approx(1.5)
    assert features.red_body_fraction == pytest.approx(0.2)
    assert features.close_location == pytest.approx(2 / 15)
    assert features.upper_wick_fraction == pytest.approx(2 / 3)
    assert features.lower_wick_fraction == pytest.approx(2 / 15)
    assert features.atr_price_fraction == pytest.approx(0.1)
    assert features.log_opening_dollar_volume == pytest.approx(
        log1p(100_000 * ((11.5 + 10.0 + 10.2) / 3))
    )
    assert features.relative_opening_volume_20 == pytest.approx(2.0)
    assert features.v2_score == pytest.approx(12.5)
    assert features.v2_rank_percentile == pytest.approx(0.75)
    assert features.prior_close_trend_20 == pytest.approx(0.0)
    assert features.relative_opening_volume_missing == 0.0
    assert features.v2_context_missing == 0.0
    assert features.prior_close_trend_20_missing == 0.0
    assert MODEL_FEATURE_NAMES == (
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
        "relative_opening_volume_missing",
        "v2_context_missing",
        "prior_close_trend_20_missing",
    )
    assert tuple(features.model_mapping()) == MODEL_FEATURE_NAMES


def test_ignores_current_and_future_history() -> None:
    baseline = build_complete_features()
    extreme_opening = {
        "t": "2026-08-14T13:45:00Z",
        "o": 999.0,
        "h": 1_000.0,
        "l": 1.0,
        "c": 500.0,
        "v": 999_999_999,
    }
    extreme_daily = {
        "t": "2026-08-15T20:00:00Z",
        "o": 1_000.0,
        "h": 1_000.0,
        "l": 1_000.0,
        "c": 1_000.0,
        "v": 999_999_999,
    }

    rebuilt = build_complete_features(
        prior_opening_bars=(
            opening_bars(volumes=[50_000] * 20)
            + [extreme_opening]
        ),
        prior_daily_bars=(
            daily_bars(closes=[10.0] * 20)
            + [extreme_daily]
        ),
    )

    assert rebuilt == baseline


def test_optional_history_thresholds_and_missing_flags() -> None:
    five_openings = build_complete_features(
        prior_opening_bars=opening_bars(
            volumes=[25_000] * 5,
        ),
        prior_daily_bars=daily_bars(
            closes=[10.0] * 19,
        ),
        v2_score=None,
        v2_rank=None,
        v2_eligible_count=None,
    )
    assert five_openings.relative_opening_volume_20 == pytest.approx(4.0)
    assert five_openings.relative_opening_volume_missing == 0.0
    assert five_openings.prior_close_trend_20 is None
    assert five_openings.prior_close_trend_20_missing == 1.0
    assert five_openings.v2_score is None
    assert five_openings.v2_rank_percentile is None
    assert five_openings.v2_context_missing == 1.0

    four_openings = build_complete_features(
        prior_opening_bars=opening_bars(
            volumes=[25_000] * 4,
        ),
    )
    assert four_openings.relative_opening_volume_20 is None
    assert four_openings.relative_opening_volume_missing == 1.0


def test_uses_only_newest_twenty_prior_observations() -> None:
    features = build_complete_features(
        prior_opening_bars=opening_bars(
            volumes=[1.0] + [50_000.0] * 20,
        ),
        prior_daily_bars=daily_bars(
            closes=[1.0] + [10.0] * 20,
        ),
    )

    assert features.relative_opening_volume_20 == pytest.approx(2.0)
    assert features.atr_price_fraction == pytest.approx(0.1)
    assert features.prior_close_trend_20 == pytest.approx(0.0)


@pytest.mark.parametrize(
    ("mutation", "match"),
    [
        (lambda stock: setattr(stock, "signal", "NO INVEST"), "INVEST"),
        (
            lambda stock: stock.opening_bar.update(
                {"o": 10.0, "c": 10.2}
            ),
            "red",
        ),
        (
            lambda stock: stock.opening_bar.update(
                {"h": 10.0, "l": 10.0}
            ),
            "range",
        ),
        (lambda stock: setattr(stock, "atr", 0.0), "ATR"),
        (
            lambda stock: stock.opening_bar.update(
                {"v": float("inf")}
            ),
            "finite",
        ),
    ],
)
def test_rejects_invalid_core_signal_inputs(mutation, match) -> None:
    stock = invest_stock()
    mutation(stock)

    with pytest.raises(SignalQualityFeatureError, match=match):
        build_complete_features(stock=stock)


def test_rejects_missing_prior_close() -> None:
    with pytest.raises(SignalQualityFeatureError, match="prior close"):
        build_complete_features(prior_daily_bars=[])


@pytest.mark.parametrize(
    ("rank", "count"),
    [(0, 5), (6, 5), (1, 0), (1.5, 5)],
)
def test_rejects_invalid_v2_rank_context(rank, count) -> None:
    with pytest.raises(SignalQualityFeatureError, match="V2"):
        build_complete_features(
            v2_rank=rank,
            v2_eligible_count=count,
        )


def test_requires_complete_v2_context_or_none() -> None:
    with pytest.raises(SignalQualityFeatureError, match="V2"):
        build_complete_features(
            v2_score=12.5,
            v2_rank=None,
            v2_eligible_count=5,
        )
