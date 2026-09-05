from dataclasses import replace
import json

import pytest

from trading_bot.signal_quality_dataset import SignalQualityExample
from trading_bot.signal_quality_features import (
    FEATURE_SCHEMA_VERSION,
    MODEL_FEATURE_NAMES,
    SignalQualityFeatures,
)
from trading_bot.signal_quality_model import (
    HuberRidgeConfig,
    MODEL_VERSION,
    SignalQualityModelError,
    fit_signal_quality_model,
    load_signal_quality_model,
    predict_signal_quality,
    signal_quality_model_from_dict,
    signal_quality_model_to_dict,
    write_signal_quality_model_atomic,
)


def feature(
    value: float,
    *,
    trading_date: str = "2026-08-01",
    symbol: str = "TEST",
    relative_volume: float | None = 1.0,
) -> SignalQualityFeatures:
    return SignalQualityFeatures(
        trading_date=trading_date,
        symbol=symbol,
        opening_range_atr=value,
        red_body_fraction=0.2,
        close_location=0.1,
        upper_wick_fraction=0.6,
        lower_wick_fraction=0.1,
        atr_price_fraction=0.1,
        log_opening_dollar_volume=10.0,
        relative_opening_volume_20=relative_volume,
        v2_score=10.0,
        v2_rank_percentile=0.5,
        prior_close_trend_20=0.0,
        relative_opening_volume_missing=(
            1.0 if relative_volume is None else 0.0
        ),
        v2_context_missing=0.0,
        prior_close_trend_20_missing=0.0,
    )


def example(
    value: float,
    return_pct: float,
    *,
    day: int,
    relative_volume: float | None = 1.0,
) -> SignalQualityExample:
    trading_date = f"2026-08-{day:02d}"
    return SignalQualityExample(
        trading_date=trading_date,
        symbol=f"S{day:02d}",
        features=feature(
            value,
            trading_date=trading_date,
            symbol=f"S{day:02d}",
            relative_volume=relative_volume,
        ),
        realized_return_pct=return_pct,
        outcome="TARGET" if return_pct > 0 else "STOP",
    )


def linear_examples() -> tuple[SignalQualityExample, ...]:
    return tuple(
        example(value, value * 2.0, day=index + 1)
        for index, value in enumerate((-2.0, -1.0, 0.0, 1.0, 2.0))
    )


def test_standardizes_constants_and_imputes_optional_missing() -> None:
    examples = (
        example(-1.0, -2.0, day=1, relative_volume=1.0),
        example(0.0, 0.0, day=2, relative_volume=None),
        example(1.0, 2.0, day=3, relative_volume=3.0),
    )

    model = fit_signal_quality_model(examples)
    means = dict(zip(model.feature_names, model.feature_means))
    deviations = dict(
        zip(model.feature_names, model.feature_standard_deviations)
    )

    assert means["relative_opening_volume_20"] == pytest.approx(2.0)
    assert deviations["red_body_fraction"] == 1.0
    missing_prediction = predict_signal_quality(
        model, examples[1].features
    )
    assert missing_prediction.raw_unclipped_return_pct == pytest.approx(
        missing_prediction.intercept
        + sum(value for _, value in missing_prediction.contributions)
    )


def test_monotonic_sample_has_positive_coefficient_and_predictions() -> None:
    model = fit_signal_quality_model(linear_examples())
    coefficient = dict(zip(model.feature_names, model.coefficients))[
        "opening_range_atr"
    ]

    low = predict_signal_quality(model, feature(-1.5))
    high = predict_signal_quality(model, feature(1.5))

    assert coefficient > 0.0
    assert high.raw_unclipped_return_pct > low.raw_unclipped_return_pct


def test_more_l2_shrinkage_reduces_coefficient_magnitude() -> None:
    low_penalty = fit_signal_quality_model(
        linear_examples(),
        config=HuberRidgeConfig(l2_penalty=0.1),
    )
    high_penalty = fit_signal_quality_model(
        linear_examples(),
        config=HuberRidgeConfig(l2_penalty=100.0),
    )
    index = MODEL_FEATURE_NAMES.index("opening_range_atr")

    assert abs(high_penalty.coefficients[index]) < abs(
        low_penalty.coefficients[index]
    )


def test_huber_reduces_influence_of_extreme_return() -> None:
    x_values = (-2.0, -1.0, 0.0, 1.0, 2.0, 3.0)
    returns = (-2.0, -1.0, 0.0, 1.0, 2.0, 100.0)
    examples = tuple(
        example(x, y, day=index + 1)
        for index, (x, y) in enumerate(zip(x_values, returns))
    )
    model = fit_signal_quality_model(examples)
    mean_x = sum(x_values) / len(x_values)
    mean_y = sum(returns) / len(returns)
    ols_slope = sum(
        (x - mean_x) * (y - mean_y)
        for x, y in zip(x_values, returns)
    ) / sum((x - mean_x) ** 2 for x in x_values)
    robust_standardized_coefficient = model.coefficients[
        MODEL_FEATURE_NAMES.index("opening_range_atr")
    ]
    robust_raw_slope = (
        robust_standardized_coefficient
        / model.feature_standard_deviations[
            MODEL_FEATURE_NAMES.index("opening_range_atr")
        ]
    )

    assert robust_raw_slope < ols_slope
    assert robust_raw_slope == pytest.approx(1.0, abs=0.25)


def test_model_serialization_is_byte_deterministic(tmp_path) -> None:
    model = fit_signal_quality_model(linear_examples())
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"

    write_signal_quality_model_atomic(model, first)
    write_signal_quality_model_atomic(model, second)

    assert first.read_bytes() == second.read_bytes()
    assert load_signal_quality_model(first) == model
    assert json.loads(first.read_text(encoding="utf-8"))[
        "model_version"
    ] == MODEL_VERSION


def test_prediction_accounts_for_every_contribution() -> None:
    model = fit_signal_quality_model(linear_examples())
    prediction = predict_signal_quality(model, feature(0.5))

    assert 0.0 <= prediction.quality_score <= 100.0
    assert prediction.quality_band in {
        "LOW",
        "MEDIUM",
        "HIGH",
        "VERY_HIGH",
    }
    assert tuple(name for name, _ in prediction.contributions) == (
        MODEL_FEATURE_NAMES
    )
    assert (
        prediction.intercept
        + sum(value for _, value in prediction.contributions)
    ) == pytest.approx(prediction.raw_unclipped_return_pct)


def test_prediction_clips_at_model_label_bounds() -> None:
    model = fit_signal_quality_model(linear_examples())
    extreme = replace(
        model,
        intercept=100.0,
        coefficients=(0.0,) * len(MODEL_FEATURE_NAMES),
        label_lower_bound=-1.0,
        label_upper_bound=1.0,
    )

    prediction = predict_signal_quality(extreme, feature(0.0))

    assert prediction.raw_unclipped_return_pct == 100.0
    assert prediction.expected_return_pct == 1.0
    assert prediction.clipped is True


def test_quality_score_uses_clipped_expected_return() -> None:
    model = fit_signal_quality_model(linear_examples())
    extreme = replace(
        model,
        intercept=100.0,
        coefficients=(0.0,) * len(MODEL_FEATURE_NAMES),
        label_lower_bound=-0.5,
        label_upper_bound=0.5,
        calibration_predictions=(0.0, 1.0, 2.0, 3.0, 4.0),
    )

    prediction = predict_signal_quality(extreme, feature(0.0))

    assert prediction.expected_return_pct == 0.5
    assert prediction.quality_score == pytest.approx(25.0)


@pytest.mark.parametrize(
    ("raw_value", "expected_score", "expected_band"),
    [
        (-1.0, 0.0, "LOW"),
        (1.0, 25.0, "MEDIUM"),
        (2.0, 50.0, "HIGH"),
        (3.0, 75.0, "VERY_HIGH"),
        (5.0, 100.0, "VERY_HIGH"),
    ],
)
def test_calibration_scores_and_band_boundaries(
    raw_value, expected_score, expected_band
) -> None:
    model = fit_signal_quality_model(linear_examples())
    calibrated = replace(
        model,
        intercept=raw_value,
        coefficients=(0.0,) * len(MODEL_FEATURE_NAMES),
        label_lower_bound=-100.0,
        label_upper_bound=100.0,
        calibration_predictions=(0.0, 1.0, 2.0, 3.0, 4.0),
    )

    prediction = predict_signal_quality(calibrated, feature(0.0))

    assert prediction.quality_score == pytest.approx(expected_score)
    assert prediction.quality_band == expected_band


def test_calibration_uses_midrank_for_ties() -> None:
    model = fit_signal_quality_model(linear_examples())
    calibrated = replace(
        model,
        intercept=1.0,
        coefficients=(0.0,) * len(MODEL_FEATURE_NAMES),
        label_lower_bound=-100.0,
        label_upper_bound=100.0,
        calibration_predictions=(0.0, 1.0, 1.0, 1.0, 2.0),
    )

    prediction = predict_signal_quality(calibrated, feature(0.0))

    assert prediction.quality_score == pytest.approx(50.0)


def test_deserialization_rejects_unknown_missing_and_invalid_fields() -> None:
    model = fit_signal_quality_model(linear_examples())
    valid = signal_quality_model_to_dict(model)

    unknown = {**valid, "surprise": True}
    with pytest.raises(SignalQualityModelError, match="fields"):
        signal_quality_model_from_dict(unknown)

    missing = dict(valid)
    missing.pop("coefficients")
    with pytest.raises(SignalQualityModelError, match="fields"):
        signal_quality_model_from_dict(missing)

    wrong_schema = {**valid, "feature_schema_version": "UNKNOWN"}
    with pytest.raises(SignalQualityModelError, match="schema"):
        signal_quality_model_from_dict(wrong_schema)

    wrong_length = {**valid, "coefficients": [1.0]}
    with pytest.raises(SignalQualityModelError, match="length"):
        signal_quality_model_from_dict(wrong_length)

    nonfinite = {**valid, "intercept": float("nan")}
    with pytest.raises(SignalQualityModelError, match="finite"):
        signal_quality_model_from_dict(nonfinite)

    reversed_dates = {
        **valid,
        "training_start_date": "2026-09-01",
        "training_end_date": "2026-08-01",
    }
    with pytest.raises(SignalQualityModelError, match="date"):
        signal_quality_model_from_dict(reversed_dates)

    invalid_date = {**valid, "training_start_date": "not-a-date"}
    with pytest.raises(SignalQualityModelError, match="date"):
        signal_quality_model_from_dict(invalid_date)

    negative_count = {**valid, "session_count": -1}
    with pytest.raises(SignalQualityModelError, match="count"):
        signal_quality_model_from_dict(negative_count)


@pytest.mark.parametrize(
    "config",
    [
        HuberRidgeConfig(epsilon=0.0),
        HuberRidgeConfig(l2_penalty=-1.0),
        HuberRidgeConfig(max_iterations=0),
        HuberRidgeConfig(tolerance=0.0),
    ],
)
def test_rejects_invalid_hyperparameters(config) -> None:
    with pytest.raises(SignalQualityModelError, match="config"):
        fit_signal_quality_model(linear_examples(), config=config)


def test_rejects_constant_outcome_and_nonfinite_input() -> None:
    constant = tuple(
        example(value, 1.0, day=index + 1)
        for index, value in enumerate((-1.0, 0.0, 1.0))
    )
    with pytest.raises(SignalQualityModelError, match="outcome"):
        fit_signal_quality_model(constant)

    invalid = replace(
        linear_examples()[0], realized_return_pct=float("inf")
    )
    with pytest.raises(SignalQualityModelError, match="finite"):
        fit_signal_quality_model((invalid, *linear_examples()[1:]))


def test_rejects_missing_required_continuous_feature() -> None:
    first = linear_examples()[0]
    invalid_features = replace(
        first.features,
        opening_range_atr=None,
    )
    invalid = replace(first, features=invalid_features)

    with pytest.raises(SignalQualityModelError, match="opening_range_atr"):
        fit_signal_quality_model((invalid, *linear_examples()[1:]))


def test_reports_singular_and_nonconvergent_fits() -> None:
    with pytest.raises(SignalQualityModelError, match="singular"):
        fit_signal_quality_model(
            linear_examples(),
            config=HuberRidgeConfig(l2_penalty=0.0),
        )

    x_values = (-2.0, -1.0, 0.0, 1.0, 2.0, 3.0)
    returns = (-2.0, -1.0, 0.0, 1.0, 2.0, 100.0)
    difficult = tuple(
        example(x, y, day=index + 1)
        for index, (x, y) in enumerate(zip(x_values, returns))
    )
    with pytest.raises(SignalQualityModelError, match="converge"):
        fit_signal_quality_model(
            difficult,
            config=HuberRidgeConfig(
                l2_penalty=0.01,
                max_iterations=1,
            ),
        )


def test_prediction_rejects_feature_schema_mismatch() -> None:
    model = fit_signal_quality_model(linear_examples())
    wrong_schema = replace(
        model, feature_schema_version="UNKNOWN"
    )

    with pytest.raises(SignalQualityModelError, match="schema"):
        predict_signal_quality(wrong_schema, feature(0.0))


def test_model_metadata_tracks_training_sample() -> None:
    model = fit_signal_quality_model(linear_examples())

    assert model.model_version == MODEL_VERSION
    assert model.feature_schema_version == FEATURE_SCHEMA_VERSION
    assert model.feature_names == MODEL_FEATURE_NAMES
    assert model.training_start_date == "2026-08-01"
    assert model.training_end_date == "2026-08-05"
    assert model.observation_count == 5
    assert model.session_count == 5
    assert model.converged is True
    assert model.iterations >= 1
