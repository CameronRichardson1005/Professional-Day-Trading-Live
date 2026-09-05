from dataclasses import replace
import csv
import json

import pytest

from trading_bot.signal_quality_dataset import SignalQualityExample
from trading_bot.signal_quality_features import SignalQualityFeatures
from trading_bot.signal_quality_walk_forward import (
    WalkForwardConfig,
    SignalQualityWalkForwardObservation,
    SignalQualityWalkForwardResult,
    build_signal_quality_summary,
    walk_forward_signal_quality,
    write_signal_quality_summary_json,
    write_signal_quality_walk_forward_csv,
)


def feature(day: int, symbol: str, value: float) -> SignalQualityFeatures:
    trading_date = f"2026-08-{day:02d}"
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
        relative_opening_volume_20=1.0,
        v2_score=10.0,
        v2_rank_percentile=0.5,
        prior_close_trend_20=0.0,
        relative_opening_volume_missing=0.0,
        v2_context_missing=0.0,
        prior_close_trend_20_missing=0.0,
    )


def example(
    day: int,
    symbol: str,
    value: float,
    realized_return: float,
) -> SignalQualityExample:
    return SignalQualityExample(
        trading_date=f"2026-08-{day:02d}",
        symbol=symbol,
        features=feature(day, symbol, value),
        realized_return_pct=realized_return,
        outcome="TARGET" if realized_return > 0 else "STOP",
    )


def chronological_examples() -> tuple[SignalQualityExample, ...]:
    return (
        example(1, "A", -2.0, -2.0),
        example(1, "B", -1.0, -1.0),
        example(2, "A", 0.0, 0.5),
        example(2, "B", 1.0, 1.0),
        example(3, "A", 1.5, 1.5),
        example(3, "B", 2.0, 2.0),
        example(4, "A", 2.5, 2.5),
    )


def small_config(**overrides) -> WalkForwardConfig:
    values = {
        "minimum_sessions": 2,
        "minimum_observations": 4,
        "maximum_sessions": 252,
        "bootstrap_samples": 50,
        "bootstrap_seed": 123,
    }
    values.update(overrides)
    return WalkForwardConfig(**values)


def test_first_scoreable_date_uses_only_earlier_examples() -> None:
    result = walk_forward_signal_quality(
        reversed(chronological_examples()),
        config=small_config(),
    )
    day_three = [
        row
        for row in result.observations
        if row.trading_date == "2026-08-03"
    ]

    assert len(day_three) == 2
    assert {row.status for row in day_three} == {"SCORED"}
    assert {row.training_start_date for row in day_three} == {
        "2026-08-01"
    }
    assert {row.training_end_date for row in day_three} == {
        "2026-08-02"
    }
    assert {row.training_observation_count for row in day_three} == {4}
    assert {row.training_session_count for row in day_three} == {2}


def test_future_outcome_cannot_change_earlier_predictions() -> None:
    baseline_examples = chronological_examples()
    changed = tuple(
        replace(row, realized_return_pct=50.0)
        if row.trading_date == "2026-08-04"
        else row
        for row in baseline_examples
    )

    baseline = walk_forward_signal_quality(
        baseline_examples, config=small_config()
    )
    mutated = walk_forward_signal_quality(
        changed, config=small_config()
    )

    baseline_past = tuple(
        row
        for row in baseline.observations
        if row.trading_date < "2026-08-04"
    )
    mutated_past = tuple(
        row
        for row in mutated.observations
        if row.trading_date < "2026-08-04"
    )
    assert mutated_past == baseline_past


def test_maximum_session_window_keeps_only_newest_prior_dates() -> None:
    result = walk_forward_signal_quality(
        chronological_examples(),
        config=small_config(maximum_sessions=3),
    )
    day_four = next(
        row
        for row in result.observations
        if row.trading_date == "2026-08-04"
    )

    assert day_four.status == "SCORED"
    assert day_four.training_start_date == "2026-08-01"
    assert day_four.training_end_date == "2026-08-03"
    assert day_four.training_session_count == 3
    assert day_four.training_observation_count == 6

    capped = walk_forward_signal_quality(
        (*chronological_examples(), example(5, "A", 3.0, 3.0)),
        config=small_config(maximum_sessions=3),
    )
    day_five = next(
        row
        for row in capped.observations
        if row.trading_date == "2026-08-05"
    )
    assert day_five.training_start_date == "2026-08-02"
    assert day_five.training_end_date == "2026-08-04"


def test_warmup_rows_are_emitted_with_blank_predictions() -> None:
    result = walk_forward_signal_quality(
        chronological_examples(), config=small_config()
    )
    warmup = [
        row
        for row in result.observations
        if row.trading_date <= "2026-08-02"
    ]

    assert len(warmup) == 4
    assert {row.status for row in warmup} == {
        "INSUFFICIENT_HISTORY"
    }
    assert all(row.expected_return_pct is None for row in warmup)
    assert all(row.quality_score is None for row in warmup)
    assert all(row.contributions == () for row in warmup)


def scored(
    *,
    day: str,
    symbol: str,
    score: float,
    realized_return: float,
    outcome: str,
) -> SignalQualityWalkForwardObservation:
    return SignalQualityWalkForwardObservation(
        trading_date=day,
        symbol=symbol,
        realized_return_pct=realized_return,
        outcome=outcome,
        status="SCORED",
        expected_return_pct=realized_return,
        raw_unclipped_return_pct=realized_return,
        quality_score=score,
        quality_band="LOW",
        clipped=False,
        intercept=0.0,
        contributions=(("opening_range_atr", realized_return),),
        training_start_date="2026-07-01",
        training_end_date="2026-07-31",
        training_observation_count=100,
        training_session_count=20,
    )


def metric_result() -> SignalQualityWalkForwardResult:
    rows = (
        scored(
            day="2026-08-01", symbol="A", score=0,
            realized_return=-4, outcome="STOP"
        ),
        scored(
            day="2026-08-01", symbol="B", score=10,
            realized_return=0, outcome="NOT_FILLED"
        ),
        scored(
            day="2026-08-02", symbol="A", score=20,
            realized_return=2, outcome="TARGET"
        ),
        scored(
            day="2026-08-03", symbol="A", score=40,
            realized_return=4, outcome="TARGET"
        ),
        scored(
            day="2026-08-04", symbol="A", score=60,
            realized_return=6, outcome="TARGET"
        ),
        scored(
            day="2026-08-05", symbol="A", score=80,
            realized_return=8, outcome="TARGET"
        ),
        scored(
            day="2026-09-01", symbol="A", score=100,
            realized_return=10, outcome="TARGET"
        ),
    )
    return SignalQualityWalkForwardResult(
        observations=rows,
        latest_model=None,
    )


def test_summary_computes_quintiles_lift_and_daily_weighting() -> None:
    summary = build_signal_quality_summary(
        metric_result(), config=small_config()
    )

    first = summary["quintiles"]["1"]
    assert first["signal_count"] == 2
    assert first["mean_return_pct"] == pytest.approx(-2.0)
    assert first["median_return_pct"] == pytest.approx(-2.0)
    assert first["target_rate"] == 0.0
    assert first["stop_rate"] == pytest.approx(0.5)
    assert first["not_filled_rate"] == pytest.approx(0.5)

    fifth = summary["quintiles"]["5"]
    assert fifth["signal_count"] == 2
    assert fifth["mean_return_pct"] == pytest.approx(9.0)
    assert summary["all_signal_mean_return_pct"] == pytest.approx(26 / 7)
    assert summary["top_quintile_lift_pct"] == pytest.approx(9 - 26 / 7)
    assert summary["daily_equal_weight_mean_return_pct"] == pytest.approx(
        28 / 6
    )
    assert summary["spearman_correlation"] == pytest.approx(1.0)
    assert set(summary["monthly"]) == {"2026-08", "2026-09"}


def test_spearman_uses_average_ranks_for_ties() -> None:
    rows = tuple(
        scored(
            day=f"2026-08-0{index}",
            symbol="A",
            score=score,
            realized_return=realized,
            outcome="TARGET",
        )
        for index, (score, realized) in enumerate(
            ((10, 0), (10, 2), (90, 4), (90, 6)),
            start=1,
        )
    )
    summary = build_signal_quality_summary(
        SignalQualityWalkForwardResult(rows, None),
        config=small_config(),
    )

    assert summary["spearman_correlation"] == pytest.approx(
        0.8944271909999159
    )


def test_bootstrap_is_deterministic_and_ordered() -> None:
    first = build_signal_quality_summary(
        metric_result(), config=small_config(bootstrap_samples=100)
    )
    second = build_signal_quality_summary(
        metric_result(), config=small_config(bootstrap_samples=100)
    )

    assert first["bootstrap_top_quintile_lift_ci"] == (
        second["bootstrap_top_quintile_lift_ci"]
    )
    interval = first["bootstrap_top_quintile_lift_ci"]
    assert interval["samples"] == 100
    assert interval["lower"] <= interval["upper"]


def test_empty_and_one_date_metrics_are_explicitly_unavailable() -> None:
    empty = build_signal_quality_summary(
        SignalQualityWalkForwardResult((), None),
        config=small_config(),
    )
    one_date = build_signal_quality_summary(
        SignalQualityWalkForwardResult(
            (
                scored(
                    day="2026-08-01",
                    symbol="A",
                    score=100,
                    realized_return=2,
                    outcome="TARGET",
                ),
            ),
            None,
        ),
        config=small_config(),
    )

    assert empty["spearman_correlation"] is None
    assert empty["top_quintile_lift_pct"] is None
    assert empty["bootstrap_top_quintile_lift_ci"] is None
    assert one_date["bootstrap_top_quintile_lift_ci"] is None


def test_report_writers_are_deterministic_and_atomic(tmp_path) -> None:
    result = metric_result()
    summary = build_signal_quality_summary(
        result, config=small_config()
    )
    csv_path = tmp_path / "walk_forward.csv"
    json_path = tmp_path / "summary.json"

    write_signal_quality_walk_forward_csv(result, csv_path)
    write_signal_quality_summary_json(summary, json_path)

    csv_text = csv_path.read_text(encoding="utf-8")
    assert csv_text.index("2026-08-01,A") < csv_text.index(
        "2026-09-01,A"
    )
    with csv_path.open(newline="", encoding="utf-8") as handle:
        first_row = next(csv.DictReader(handle))
    assert json.loads(first_row["contributions"]) == [
        ["opening_range_atr", -4]
    ]
    assert json.loads(json_path.read_text(encoding="utf-8")) == summary
    assert not list(tmp_path.glob("*.tmp"))
