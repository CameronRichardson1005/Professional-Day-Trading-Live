"""Chronological evaluation and metrics for Signal Quality."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
import json
from math import isfinite, sqrt
from pathlib import Path
import random
from statistics import mean, median
from typing import Any, Iterable

from .signal_quality_dataset import SignalQualityExample
from .signal_quality_model import (
    SignalQualityModel,
    SignalQualityModelError,
    fit_signal_quality_model,
    predict_signal_quality,
)


WALK_FORWARD_SCHEMA_VERSION = "SIGNAL_QUALITY_WALK_FORWARD_V1"
SUMMARY_SCHEMA_VERSION = "SIGNAL_QUALITY_SUMMARY_V1"


@dataclass(frozen=True)
class WalkForwardConfig:
    minimum_sessions: int = 40
    minimum_observations: int = 250
    maximum_sessions: int = 252
    bootstrap_samples: int = 2000
    bootstrap_seed: int = 20260904


@dataclass(frozen=True)
class SignalQualityWalkForwardObservation:
    trading_date: str
    symbol: str
    realized_return_pct: float
    outcome: str
    status: str
    expected_return_pct: float | None
    raw_unclipped_return_pct: float | None
    quality_score: float | None
    quality_band: str | None
    clipped: bool | None
    intercept: float | None
    contributions: tuple[tuple[str, float], ...]
    training_start_date: str | None
    training_end_date: str | None
    training_observation_count: int
    training_session_count: int


@dataclass(frozen=True)
class SignalQualityWalkForwardResult:
    observations: tuple[SignalQualityWalkForwardObservation, ...]
    latest_model: SignalQualityModel | None


def _validate_config(config: WalkForwardConfig) -> None:
    integer_fields = (
        config.minimum_sessions,
        config.minimum_observations,
        config.maximum_sessions,
        config.bootstrap_samples,
        config.bootstrap_seed,
    )
    if any(isinstance(value, bool) or not isinstance(value, int) for value in integer_fields):
        raise ValueError("Walk-forward config values must be integers")
    if (
        config.minimum_sessions < 1
        or config.minimum_observations < 1
        or config.maximum_sessions < config.minimum_sessions
        or config.bootstrap_samples < 1
    ):
        raise ValueError("Walk-forward config is invalid")


def _warmup_observation(
    example: SignalQualityExample,
    *,
    training_examples: tuple[SignalQualityExample, ...],
    training_dates: tuple[str, ...],
    status: str = "INSUFFICIENT_HISTORY",
) -> SignalQualityWalkForwardObservation:
    return SignalQualityWalkForwardObservation(
        trading_date=example.trading_date,
        symbol=example.symbol,
        realized_return_pct=example.realized_return_pct,
        outcome=example.outcome,
        status=status,
        expected_return_pct=None,
        raw_unclipped_return_pct=None,
        quality_score=None,
        quality_band=None,
        clipped=None,
        intercept=None,
        contributions=(),
        training_start_date=(training_dates[0] if training_dates else None),
        training_end_date=(training_dates[-1] if training_dates else None),
        training_observation_count=len(training_examples),
        training_session_count=len(training_dates),
    )


def _training_window(
    groups: dict[str, tuple[SignalQualityExample, ...]],
    dates: tuple[str, ...],
    current_index: int,
    maximum_sessions: int,
) -> tuple[tuple[str, ...], tuple[SignalQualityExample, ...]]:
    prior_dates = dates[:current_index][-maximum_sessions:]
    examples = tuple(
        example
        for trading_date in prior_dates
        for example in groups[trading_date]
    )
    return prior_dates, examples


def walk_forward_signal_quality(
    examples: Iterable[SignalQualityExample],
    *,
    config: WalkForwardConfig = WalkForwardConfig(),
) -> SignalQualityWalkForwardResult:
    """Score each date using a model trained on strictly prior dates."""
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
    groups_mutable: dict[str, list[SignalQualityExample]] = {}
    for example in ordered:
        normalized = date.fromisoformat(example.trading_date).isoformat()
        if normalized != example.trading_date:
            raise ValueError("Example dates must use ISO format")
        groups_mutable.setdefault(normalized, []).append(example)
    groups = {
        trading_date: tuple(rows)
        for trading_date, rows in groups_mutable.items()
    }
    dates = tuple(sorted(groups))
    observations = []

    for index, trading_date in enumerate(dates):
        training_dates, training_examples = _training_window(
            groups,
            dates,
            index,
            config.maximum_sessions,
        )
        enough_history = (
            len(training_dates) >= config.minimum_sessions
            and len(training_examples) >= config.minimum_observations
        )
        if not enough_history:
            observations.extend(
                _warmup_observation(
                    example,
                    training_examples=training_examples,
                    training_dates=training_dates,
                )
                for example in groups[trading_date]
            )
            continue

        try:
            model = fit_signal_quality_model(training_examples)
        except SignalQualityModelError:
            observations.extend(
                _warmup_observation(
                    example,
                    training_examples=training_examples,
                    training_dates=training_dates,
                    status="MODEL_ERROR",
                )
                for example in groups[trading_date]
            )
            continue

        for example in groups[trading_date]:
            prediction = predict_signal_quality(
                model, example.features
            )
            observations.append(
                SignalQualityWalkForwardObservation(
                    trading_date=example.trading_date,
                    symbol=example.symbol,
                    realized_return_pct=example.realized_return_pct,
                    outcome=example.outcome,
                    status="SCORED",
                    expected_return_pct=(
                        prediction.expected_return_pct
                    ),
                    raw_unclipped_return_pct=(
                        prediction.raw_unclipped_return_pct
                    ),
                    quality_score=prediction.quality_score,
                    quality_band=prediction.quality_band,
                    clipped=prediction.clipped,
                    intercept=prediction.intercept,
                    contributions=prediction.contributions,
                    training_start_date=model.training_start_date,
                    training_end_date=model.training_end_date,
                    training_observation_count=(
                        model.observation_count
                    ),
                    training_session_count=model.session_count,
                )
            )

    latest_model = None
    if dates:
        latest_dates = dates[-config.maximum_sessions:]
        latest_examples = tuple(
            example
            for trading_date in latest_dates
            for example in groups[trading_date]
        )
        if (
            len(latest_dates) >= config.minimum_sessions
            and len(latest_examples) >= config.minimum_observations
        ):
            try:
                latest_model = fit_signal_quality_model(latest_examples)
            except SignalQualityModelError:
                latest_model = None

    return SignalQualityWalkForwardResult(
        observations=tuple(observations),
        latest_model=latest_model,
    )


def _quintile(score: float) -> int:
    return min(5, int(score // 20) + 1)


def _outcome_rate(rows, outcome: str) -> float | None:
    if not rows:
        return None
    return sum(
        row.outcome.strip().upper() == outcome
        for row in rows
    ) / len(rows)


def _group_metrics(rows) -> dict[str, Any]:
    returns = [row.realized_return_pct for row in rows]
    return {
        "signal_count": len(rows),
        "mean_return_pct": mean(returns) if returns else None,
        "median_return_pct": median(returns) if returns else None,
        "target_rate": _outcome_rate(rows, "TARGET"),
        "stop_rate": _outcome_rate(rows, "STOP"),
        "not_filled_rate": _outcome_rate(rows, "NOT_FILLED"),
    }


def _average_ranks(values: list[float]) -> list[float]:
    indexed = sorted(enumerate(values), key=lambda item: item[1])
    ranks = [0.0] * len(values)
    start = 0
    while start < len(indexed):
        end = start + 1
        while end < len(indexed) and indexed[end][1] == indexed[start][1]:
            end += 1
        average_rank = (start + 1 + end) / 2.0
        for index in range(start, end):
            ranks[indexed[index][0]] = average_rank
        start = end
    return ranks


def _spearman(rows) -> float | None:
    if len(rows) < 2:
        return None
    score_ranks = _average_ranks([row.quality_score for row in rows])
    return_ranks = _average_ranks(
        [row.realized_return_pct for row in rows]
    )
    score_mean = mean(score_ranks)
    return_mean = mean(return_ranks)
    numerator = sum(
        (left - score_mean) * (right - return_mean)
        for left, right in zip(score_ranks, return_ranks)
    )
    left_variance = sum(
        (value - score_mean) ** 2 for value in score_ranks
    )
    right_variance = sum(
        (value - return_mean) ** 2 for value in return_ranks
    )
    denominator = sqrt(left_variance * right_variance)
    return numerator / denominator if denominator > 0.0 else None


def _daily_groups(rows) -> dict[str, list]:
    groups = {}
    for row in rows:
        groups.setdefault(row.trading_date, []).append(row)
    return groups


def _empirical_quantile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _bootstrap_interval(
    rows,
    *,
    config: WalkForwardConfig,
) -> dict[str, float | int] | None:
    by_date = _daily_groups(rows)
    dates = sorted(by_date)
    if len(dates) < 2:
        return None
    generator = random.Random(config.bootstrap_seed)
    lifts = []
    attempts = 0
    maximum_attempts = config.bootstrap_samples * 100
    while len(lifts) < config.bootstrap_samples and attempts < maximum_attempts:
        attempts += 1
        sampled = [generator.choice(dates) for _ in dates]
        all_daily = []
        top_daily = []
        for trading_date in sampled:
            day_rows = by_date[trading_date]
            all_daily.append(
                mean(row.realized_return_pct for row in day_rows)
            )
            top_rows = [
                row
                for row in day_rows
                if _quintile(row.quality_score) == 5
            ]
            if top_rows:
                top_daily.append(
                    mean(row.realized_return_pct for row in top_rows)
                )
        if top_daily:
            lifts.append(mean(top_daily) - mean(all_daily))
    if len(lifts) != config.bootstrap_samples:
        return None
    return {
        "lower": _empirical_quantile(lifts, 0.025),
        "upper": _empirical_quantile(lifts, 0.975),
        "samples": config.bootstrap_samples,
    }


def build_signal_quality_summary(
    result: SignalQualityWalkForwardResult,
    *,
    config: WalkForwardConfig = WalkForwardConfig(),
) -> dict[str, Any]:
    _validate_config(config)
    scored = [
        row
        for row in result.observations
        if row.status == "SCORED"
    ]
    quintile_rows = {
        number: [
            row
            for row in scored
            if _quintile(row.quality_score) == number
        ]
        for number in range(1, 6)
    }
    all_mean = (
        mean(row.realized_return_pct for row in scored)
        if scored
        else None
    )
    top = quintile_rows[5]
    top_mean = (
        mean(row.realized_return_pct for row in top)
        if top
        else None
    )
    by_date = _daily_groups(scored)
    daily_mean = (
        mean(
            mean(row.realized_return_pct for row in rows)
            for rows in by_date.values()
        )
        if by_date
        else None
    )
    by_month = {}
    for row in scored:
        by_month.setdefault(row.trading_date[:7], []).append(row)
    status_counts = {}
    for row in result.observations:
        status_counts[row.status] = status_counts.get(row.status, 0) + 1

    return {
        "schema_version": SUMMARY_SCHEMA_VERSION,
        "observation_count": len(result.observations),
        "scored_count": len(scored),
        "unscored_count": len(result.observations) - len(scored),
        "status_counts": dict(sorted(status_counts.items())),
        "quintiles": {
            str(number): _group_metrics(quintile_rows[number])
            for number in range(1, 6)
        },
        "all_signal_mean_return_pct": all_mean,
        "top_quintile_mean_return_pct": top_mean,
        "top_quintile_lift_pct": (
            top_mean - all_mean
            if top_mean is not None and all_mean is not None
            else None
        ),
        "daily_equal_weight_mean_return_pct": daily_mean,
        "spearman_correlation": _spearman(scored),
        "monthly": {
            month: _group_metrics(rows)
            for month, rows in sorted(by_month.items())
        },
        "bootstrap_top_quintile_lift_ci": _bootstrap_interval(
            scored, config=config
        ),
    }


_CSV_COLUMNS = (
    "schema_version",
    "date",
    "symbol",
    "outcome",
    "realized_return_pct",
    "status",
    "expected_return_pct",
    "raw_unclipped_return_pct",
    "quality_score",
    "quality_band",
    "clipped",
    "intercept",
    "contributions",
    "training_start_date",
    "training_end_date",
    "training_observation_count",
    "training_session_count",
)


def _text(value: Any) -> Any:
    return "" if value is None else value


def write_signal_quality_walk_forward_csv(
    result: SignalQualityWalkForwardResult,
    output_path: Path | str,
) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    rows = sorted(
        result.observations,
        key=lambda row: (row.trading_date, row.symbol),
    )
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_CSV_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "schema_version": WALK_FORWARD_SCHEMA_VERSION,
                    "date": row.trading_date,
                    "symbol": row.symbol,
                    "outcome": row.outcome,
                    "realized_return_pct": row.realized_return_pct,
                    "status": row.status,
                    "expected_return_pct": _text(
                        row.expected_return_pct
                    ),
                    "raw_unclipped_return_pct": _text(
                        row.raw_unclipped_return_pct
                    ),
                    "quality_score": _text(row.quality_score),
                    "quality_band": _text(row.quality_band),
                    "clipped": _text(row.clipped),
                    "intercept": _text(row.intercept),
                    "contributions": json.dumps(
                        row.contributions,
                        separators=(",", ":"),
                        allow_nan=False,
                    ),
                    "training_start_date": _text(
                        row.training_start_date
                    ),
                    "training_end_date": _text(
                        row.training_end_date
                    ),
                    "training_observation_count": (
                        row.training_observation_count
                    ),
                    "training_session_count": (
                        row.training_session_count
                    ),
                }
            )
    temporary.replace(path)
    return path


def write_signal_quality_summary_json(
    summary: dict[str, Any],
    output_path: Path | str,
) -> Path:
    text = json.dumps(
        summary,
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
