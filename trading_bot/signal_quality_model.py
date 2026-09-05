"""Deterministic standard-library Huber-ridge signal-quality model."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import asdict, dataclass
from datetime import date
import json
from math import isfinite, sqrt
from pathlib import Path
from statistics import median
from typing import Any, Iterable

from .signal_quality_dataset import SignalQualityExample
from .signal_quality_features import (
    CONTINUOUS_FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    MISSING_INDICATOR_NAMES,
    MODEL_FEATURE_NAMES,
    SignalQualityFeatures,
)


MODEL_VERSION = "HUBER_RIDGE_EXPECTED_RETURN_V1"


class SignalQualityModelError(ValueError):
    """Raised when model fitting, validation, or prediction fails."""


@dataclass(frozen=True)
class HuberRidgeConfig:
    epsilon: float = 1.35
    l2_penalty: float = 1.0
    max_iterations: int = 100
    tolerance: float = 1e-8


@dataclass(frozen=True)
class SignalQualityModel:
    model_version: str
    feature_schema_version: str
    feature_names: tuple[str, ...]
    training_start_date: str
    training_end_date: str
    observation_count: int
    session_count: int
    feature_means: tuple[float, ...]
    feature_standard_deviations: tuple[float, ...]
    intercept: float
    coefficients: tuple[float, ...]
    label_lower_bound: float
    label_upper_bound: float
    calibration_predictions: tuple[float, ...]
    config: HuberRidgeConfig
    iterations: int
    converged: bool


@dataclass(frozen=True)
class SignalQualityPrediction:
    raw_unclipped_return_pct: float
    expected_return_pct: float
    quality_score: float
    quality_band: str
    intercept: float
    contributions: tuple[tuple[str, float], ...]
    clipped: bool


_MODEL_FIELDS = {
    "model_version",
    "feature_schema_version",
    "feature_names",
    "training_start_date",
    "training_end_date",
    "observation_count",
    "session_count",
    "feature_means",
    "feature_standard_deviations",
    "intercept",
    "coefficients",
    "label_lower_bound",
    "label_upper_bound",
    "calibration_predictions",
    "config",
    "iterations",
    "converged",
}

_CONFIG_FIELDS = {
    "epsilon",
    "l2_penalty",
    "max_iterations",
    "tolerance",
}

_OPTIONAL_CONTINUOUS_FEATURES = {
    "relative_opening_volume_20",
    "v2_score",
    "v2_rank_percentile",
    "prior_close_trend_20",
}


def _validate_config(config: HuberRidgeConfig) -> None:
    if (
        isinstance(config.max_iterations, bool)
        or not isinstance(config.max_iterations, int)
        or config.max_iterations < 1
        or not isfinite(config.epsilon)
        or config.epsilon <= 0.0
        or not isfinite(config.l2_penalty)
        or config.l2_penalty < 0.0
        or not isfinite(config.tolerance)
        or config.tolerance <= 0.0
    ):
        raise SignalQualityModelError(
            "Huber-ridge config is invalid"
        )


def _finite(value: Any, *, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise SignalQualityModelError(
            f"{name} must be finite"
        ) from error
    if not isfinite(result):
        raise SignalQualityModelError(
            f"{name} must be finite"
        )
    return result


def _iso_date(value: Any, *, name: str) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError) as error:
        raise SignalQualityModelError(
            f"{name} must be a valid ISO date"
        ) from error


def _quantile(sorted_values: tuple[float, ...], fraction: float) -> float:
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = position - lower
    return (
        sorted_values[lower] * (1.0 - weight)
        + sorted_values[upper] * weight
    )


def _solve_weighted_ridge(
    rows: tuple[tuple[float, ...], ...],
    targets: tuple[float, ...],
    weights: tuple[float, ...],
    l2_penalty: float,
) -> tuple[float, ...]:
    width = len(rows[0]) + 1
    matrix = [[0.0 for _ in range(width)] for _ in range(width)]
    vector = [0.0 for _ in range(width)]

    for row, target, weight in zip(rows, targets, weights):
        augmented = (1.0, *row)
        for left in range(width):
            weighted_left = weight * augmented[left]
            vector[left] += weighted_left * target
            for right in range(width):
                matrix[left][right] += (
                    weighted_left * augmented[right]
                )
    for index in range(1, width):
        matrix[index][index] += l2_penalty

    for pivot_index in range(width):
        best = max(
            range(pivot_index, width),
            key=lambda row_index: abs(
                matrix[row_index][pivot_index]
            ),
        )
        if abs(matrix[best][pivot_index]) <= 1e-12:
            raise SignalQualityModelError(
                "Huber-ridge normal equations are singular"
            )
        if best != pivot_index:
            matrix[pivot_index], matrix[best] = (
                matrix[best],
                matrix[pivot_index],
            )
            vector[pivot_index], vector[best] = (
                vector[best],
                vector[pivot_index],
            )

        pivot = matrix[pivot_index][pivot_index]
        for row_index in range(pivot_index + 1, width):
            factor = matrix[row_index][pivot_index] / pivot
            if factor == 0.0:
                continue
            for column in range(pivot_index, width):
                matrix[row_index][column] -= (
                    factor * matrix[pivot_index][column]
                )
            vector[row_index] -= factor * vector[pivot_index]

    solution = [0.0 for _ in range(width)]
    for row_index in range(width - 1, -1, -1):
        remainder = vector[row_index] - sum(
            matrix[row_index][column] * solution[column]
            for column in range(row_index + 1, width)
        )
        pivot = matrix[row_index][row_index]
        if abs(pivot) <= 1e-12:
            raise SignalQualityModelError(
                "Huber-ridge normal equations are singular"
            )
        solution[row_index] = remainder / pivot

    if not all(isfinite(value) for value in solution):
        raise SignalQualityModelError(
            "Huber-ridge solution must be finite"
        )
    return tuple(solution)


def _raw_feature_rows(
    examples: tuple[SignalQualityExample, ...],
) -> tuple[tuple[float | None, ...], ...]:
    rows = []
    for example in examples:
        if example.features.trading_date != example.trading_date:
            raise SignalQualityModelError(
                "feature and example dates must match"
            )
        mapping = example.features.model_mapping()
        row = []
        for name in MODEL_FEATURE_NAMES:
            value = mapping[name]
            if value is None:
                if name not in _OPTIONAL_CONTINUOUS_FEATURES:
                    raise SignalQualityModelError(
                        f"{name} must be finite"
                    )
                row.append(None)
            else:
                row.append(_finite(value, name=name))
        rows.append(tuple(row))
    return tuple(rows)


def _standardizers(
    rows: tuple[tuple[float | None, ...], ...],
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    means = []
    deviations = []
    for index, name in enumerate(CONTINUOUS_FEATURE_NAMES):
        observed = [
            row[index]
            for row in rows
            if row[index] is not None
        ]
        if not observed:
            means.append(0.0)
            deviations.append(1.0)
            continue
        mean = sum(observed) / len(observed)
        variance = sum(
            (value - mean) ** 2
            for value in observed
        ) / len(observed)
        deviation = sqrt(variance)
        means.append(mean)
        deviations.append(deviation if deviation > 1e-12 else 1.0)
    return tuple(means), tuple(deviations)


def _transform_row(
    raw: tuple[float | None, ...],
    means: tuple[float, ...],
    deviations: tuple[float, ...],
) -> tuple[float, ...]:
    transformed = []
    for index in range(len(CONTINUOUS_FEATURE_NAMES)):
        value = raw[index]
        imputed = means[index] if value is None else value
        transformed.append(
            (imputed - means[index]) / deviations[index]
        )
    for index in range(
        len(CONTINUOUS_FEATURE_NAMES),
        len(MODEL_FEATURE_NAMES),
    ):
        value = raw[index]
        if value is None:
            raise SignalQualityModelError(
                "missing indicators must be finite"
            )
        transformed.append(value)
    if not all(isfinite(value) for value in transformed):
        raise SignalQualityModelError(
            "transformed features must be finite"
        )
    return tuple(transformed)


def _predictions(
    rows: tuple[tuple[float, ...], ...],
    solution: tuple[float, ...],
) -> tuple[float, ...]:
    values = tuple(
        solution[0]
        + sum(
            coefficient * feature_value
            for coefficient, feature_value in zip(
                solution[1:], row
            )
        )
        for row in rows
    )
    if not all(isfinite(value) for value in values):
        raise SignalQualityModelError(
            "model predictions must be finite"
        )
    return values


def fit_signal_quality_model(
    examples: Iterable[SignalQualityExample],
    *,
    config: HuberRidgeConfig = HuberRidgeConfig(),
) -> SignalQualityModel:
    """Fit deterministic Huber regression with an L2 ridge penalty."""
    _validate_config(config)
    ordered = tuple(
        sorted(
            examples,
            key=lambda example: (
                example.trading_date,
                example.symbol,
            ),
        )
    )
    if not ordered:
        raise SignalQualityModelError(
            "at least one training example is required"
        )

    dates = tuple(
        _iso_date(example.trading_date, name="training date")
        for example in ordered
    )
    targets = tuple(
        _finite(
            example.realized_return_pct,
            name="training outcome",
        )
        for example in ordered
    )
    if min(targets) == max(targets):
        raise SignalQualityModelError(
            "training outcome must not be constant"
        )

    raw_rows = _raw_feature_rows(ordered)
    means, deviations = _standardizers(raw_rows)
    rows = tuple(
        _transform_row(row, means, deviations)
        for row in raw_rows
    )
    solution = _solve_weighted_ridge(
        rows,
        targets,
        (1.0,) * len(rows),
        config.l2_penalty,
    )

    converged = False
    iterations = 0
    for iteration in range(1, config.max_iterations + 1):
        fitted = _predictions(rows, solution)
        residuals = tuple(
            target - prediction
            for target, prediction in zip(targets, fitted)
        )
        residual_median = median(residuals)
        mad = median(
            abs(residual - residual_median)
            for residual in residuals
        )
        robust_scale = max(1.4826 * mad, 1e-12)
        cutoff = config.epsilon * robust_scale
        weights = tuple(
            1.0
            if abs(residual) <= cutoff
            else cutoff / abs(residual)
            for residual in residuals
        )
        updated = _solve_weighted_ridge(
            rows,
            targets,
            weights,
            config.l2_penalty,
        )
        iterations = iteration
        difference = max(
            abs(new - old)
            for new, old in zip(updated, solution)
        )
        solution = updated
        if difference <= config.tolerance:
            converged = True
            break

    if not converged:
        raise SignalQualityModelError(
            "Huber-ridge fit did not converge"
        )

    fitted = tuple(sorted(_predictions(rows, solution)))
    sorted_targets = tuple(sorted(targets))
    return SignalQualityModel(
        model_version=MODEL_VERSION,
        feature_schema_version=FEATURE_SCHEMA_VERSION,
        feature_names=MODEL_FEATURE_NAMES,
        training_start_date=min(dates),
        training_end_date=max(dates),
        observation_count=len(ordered),
        session_count=len(set(dates)),
        feature_means=means,
        feature_standard_deviations=deviations,
        intercept=solution[0],
        coefficients=solution[1:],
        label_lower_bound=_quantile(sorted_targets, 0.01),
        label_upper_bound=_quantile(sorted_targets, 0.99),
        calibration_predictions=fitted,
        config=config,
        iterations=iterations,
        converged=True,
    )


def _validate_model(model: SignalQualityModel) -> None:
    if model.model_version != MODEL_VERSION:
        raise SignalQualityModelError("Unknown model version")
    if model.feature_schema_version != FEATURE_SCHEMA_VERSION:
        raise SignalQualityModelError("Unknown feature schema")
    if model.feature_names != MODEL_FEATURE_NAMES:
        raise SignalQualityModelError("Model feature order is invalid")
    if len(model.feature_means) != len(CONTINUOUS_FEATURE_NAMES):
        raise SignalQualityModelError("Feature mean length is invalid")
    if len(model.feature_standard_deviations) != len(
        CONTINUOUS_FEATURE_NAMES
    ):
        raise SignalQualityModelError(
            "Feature standard-deviation length is invalid"
        )
    if len(model.coefficients) != len(MODEL_FEATURE_NAMES):
        raise SignalQualityModelError("Coefficient length is invalid")
    if len(model.calibration_predictions) != model.observation_count:
        raise SignalQualityModelError(
            "Calibration length must equal observation count"
        )
    if (
        isinstance(model.observation_count, bool)
        or isinstance(model.session_count, bool)
        or isinstance(model.iterations, bool)
        or model.observation_count < 1
        or model.session_count < 1
        or model.iterations < 1
    ):
        raise SignalQualityModelError("Model counts must be positive")
    start = _iso_date(
        model.training_start_date,
        name="training start date",
    )
    end = _iso_date(
        model.training_end_date,
        name="training end date",
    )
    if start > end:
        raise SignalQualityModelError(
            "training date range is invalid"
        )
    numeric = (
        *model.feature_means,
        *model.feature_standard_deviations,
        model.intercept,
        *model.coefficients,
        model.label_lower_bound,
        model.label_upper_bound,
        *model.calibration_predictions,
    )
    if not all(isfinite(value) for value in numeric):
        raise SignalQualityModelError(
            "Model numeric fields must be finite"
        )
    if any(
        deviation <= 0.0
        for deviation in model.feature_standard_deviations
    ):
        raise SignalQualityModelError(
            "Feature standard deviations must be positive"
        )
    if model.label_lower_bound > model.label_upper_bound:
        raise SignalQualityModelError("Model label bounds are invalid")
    if tuple(sorted(model.calibration_predictions)) != (
        model.calibration_predictions
    ):
        raise SignalQualityModelError(
            "Calibration predictions must be sorted"
        )
    if model.converged is not True:
        raise SignalQualityModelError("Model must be converged")
    _validate_config(model.config)


def _feature_row_for_model(
    model: SignalQualityModel,
    features: SignalQualityFeatures,
) -> tuple[float, ...]:
    mapping = features.model_mapping()
    raw = []
    for name in MODEL_FEATURE_NAMES:
        value = mapping[name]
        if value is None:
            if name not in _OPTIONAL_CONTINUOUS_FEATURES:
                raise SignalQualityModelError(
                    f"{name} must be finite"
                )
            raw.append(None)
        else:
            raw.append(_finite(value, name=name))
    return _transform_row(
        tuple(raw),
        model.feature_means,
        model.feature_standard_deviations,
    )


def _quality_score(
    calibration: tuple[float, ...],
    value: float,
) -> float:
    if len(calibration) == 1:
        return 50.0
    left = bisect_left(calibration, value)
    right = bisect_right(calibration, value)
    if left == right:
        rank = float(left)
    else:
        rank = (left + right - 1) / 2.0
    return min(100.0, max(0.0, 100.0 * rank / (len(calibration) - 1)))


def _quality_band(score: float) -> str:
    if score < 25.0:
        return "LOW"
    if score < 50.0:
        return "MEDIUM"
    if score < 75.0:
        return "HIGH"
    return "VERY_HIGH"


def predict_signal_quality(
    model: SignalQualityModel,
    features: SignalQualityFeatures,
) -> SignalQualityPrediction:
    _validate_model(model)
    row = _feature_row_for_model(model, features)
    contributions = tuple(
        (name, coefficient * value)
        for name, coefficient, value in zip(
            model.feature_names,
            model.coefficients,
            row,
        )
    )
    raw = model.intercept + sum(
        value for _, value in contributions
    )
    if not isfinite(raw):
        raise SignalQualityModelError(
            "Prediction must be finite"
        )
    expected = min(
        model.label_upper_bound,
        max(model.label_lower_bound, raw),
    )
    score = _quality_score(model.calibration_predictions, expected)
    return SignalQualityPrediction(
        raw_unclipped_return_pct=raw,
        expected_return_pct=expected,
        quality_score=score,
        quality_band=_quality_band(score),
        intercept=model.intercept,
        contributions=contributions,
        clipped=(expected != raw),
    )


def signal_quality_model_to_dict(
    model: SignalQualityModel,
) -> dict[str, Any]:
    _validate_model(model)
    return {
        "model_version": model.model_version,
        "feature_schema_version": model.feature_schema_version,
        "feature_names": list(model.feature_names),
        "training_start_date": model.training_start_date,
        "training_end_date": model.training_end_date,
        "observation_count": model.observation_count,
        "session_count": model.session_count,
        "feature_means": list(model.feature_means),
        "feature_standard_deviations": list(
            model.feature_standard_deviations
        ),
        "intercept": model.intercept,
        "coefficients": list(model.coefficients),
        "label_lower_bound": model.label_lower_bound,
        "label_upper_bound": model.label_upper_bound,
        "calibration_predictions": list(
            model.calibration_predictions
        ),
        "config": asdict(model.config),
        "iterations": model.iterations,
        "converged": model.converged,
    }


def signal_quality_model_from_dict(
    payload: dict[str, Any],
) -> SignalQualityModel:
    if not isinstance(payload, dict) or set(payload) != _MODEL_FIELDS:
        raise SignalQualityModelError(
            "Model fields do not match the required schema"
        )
    config_payload = payload.get("config")
    if (
        not isinstance(config_payload, dict)
        or set(config_payload) != _CONFIG_FIELDS
    ):
        raise SignalQualityModelError(
            "Model config fields do not match the required schema"
        )
    try:
        config = HuberRidgeConfig(
            epsilon=_finite(
                config_payload["epsilon"], name="config epsilon"
            ),
            l2_penalty=_finite(
                config_payload["l2_penalty"],
                name="config L2 penalty",
            ),
            max_iterations=config_payload["max_iterations"],
            tolerance=_finite(
                config_payload["tolerance"],
                name="config tolerance",
            ),
        )
        model = SignalQualityModel(
            model_version=payload["model_version"],
            feature_schema_version=payload["feature_schema_version"],
            feature_names=tuple(payload["feature_names"]),
            training_start_date=payload["training_start_date"],
            training_end_date=payload["training_end_date"],
            observation_count=payload["observation_count"],
            session_count=payload["session_count"],
            feature_means=tuple(
                _finite(value, name="feature mean")
                for value in payload["feature_means"]
            ),
            feature_standard_deviations=tuple(
                _finite(value, name="feature standard deviation")
                for value in payload["feature_standard_deviations"]
            ),
            intercept=_finite(payload["intercept"], name="intercept"),
            coefficients=tuple(
                _finite(value, name="coefficient")
                for value in payload["coefficients"]
            ),
            label_lower_bound=_finite(
                payload["label_lower_bound"],
                name="label lower bound",
            ),
            label_upper_bound=_finite(
                payload["label_upper_bound"],
                name="label upper bound",
            ),
            calibration_predictions=tuple(
                _finite(value, name="calibration prediction")
                for value in payload["calibration_predictions"]
            ),
            config=config,
            iterations=payload["iterations"],
            converged=payload["converged"],
        )
    except (KeyError, TypeError) as error:
        raise SignalQualityModelError(
            "Model fields contain invalid values"
        ) from error
    _validate_model(model)
    return model


def write_signal_quality_model_atomic(
    model: SignalQualityModel,
    output_path: Path | str,
) -> Path:
    payload = signal_quality_model_to_dict(model)
    text = json.dumps(
        payload,
        indent=2,
        sort_keys=True,
        allow_nan=False,
    ) + "\n"
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)
    return path


def load_signal_quality_model(
    path: Path | str,
) -> SignalQualityModel:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SignalQualityModelError(
            "Unable to load Signal Quality model"
        ) from error
    return signal_quality_model_from_dict(payload)
