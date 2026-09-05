"""Offline research orchestration for Signal Quality artifacts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import isfinite
from pathlib import Path
from typing import Any

from .scanner_performance_summary import load_master_rows
from .signal_quality_dataset import (
    build_signal_quality_examples,
    find_covering_realized_master,
    write_signal_quality_dataset,
)
from .signal_quality_model import write_signal_quality_model_atomic
from .signal_quality_walk_forward import (
    WalkForwardConfig,
    build_signal_quality_summary,
    walk_forward_signal_quality,
    write_signal_quality_summary_json,
    write_signal_quality_walk_forward_csv,
)


class SignalQualityBackfillError(ValueError):
    """Raised when an offline Signal Quality run cannot complete."""


@dataclass(frozen=True)
class SignalQualityBackfillResult:
    source_master_path: Path
    dataset_path: Path
    walk_forward_path: Path
    summary_path: Path
    model_path: Path
    dataset_rows: int
    scored_rows: int
    unscored_rows: int


def _date_value(value: date | str, *, name: str) -> date:
    if isinstance(value, datetime):
        raise SignalQualityBackfillError(
            f"{name} must not include a time"
        )
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError) as error:
        raise SignalQualityBackfillError(
            f"{name} must use YYYY-MM-DD"
        ) from error


def _eligible_symbol(row: dict[str, Any]) -> str | None:
    try:
        realized_return = float(row.get("manipulation_return_pct"))
    except (TypeError, ValueError):
        return None
    if not isfinite(realized_return):
        return None
    if not (
        row.get("evaluation_status") == "OK"
        and row.get("manipulation_signal") == "INVEST"
        and row.get("post_opening_outcome_clean") == "YES"
    ):
        return None
    symbol = str(row.get("symbol", "")).strip().upper()
    return symbol or None


def run_signal_quality_backfill(
    *,
    start_date: date | str,
    end_date: date | str,
    market_data: Any,
    research_dir: Path | str = "runtime/research",
    walk_forward_config: WalkForwardConfig = WalkForwardConfig(),
) -> SignalQualityBackfillResult:
    """Build all local research artifacts from one covering master."""
    start = _date_value(start_date, name="start date")
    end = _date_value(end_date, name="end date")
    if start > end:
        raise SignalQualityBackfillError(
            "start date must not be after end date"
        )
    start_text = start.isoformat()
    end_text = end.isoformat()
    research_root = Path(research_dir)
    source_master = find_covering_realized_master(
        start_date=start,
        end_date=end,
        research_dir=research_root,
    )
    source_rows = load_master_rows(source_master)
    rows = [
        row
        for row in source_rows
        if start_text <= str(row.get("date", "")) <= end_text
    ]
    symbols = sorted(
        {
            symbol
            for row in rows
            for symbol in [_eligible_symbol(row)]
            if symbol is not None
        }
    )
    if not symbols:
        raise SignalQualityBackfillError(
            "No eligible Manipulation INVEST signals were found"
        )

    symbols_csv = ",".join(symbols)
    opening_history = (
        market_data.get_historical_opening_15min_bars(
            symbols_csv=symbols_csv,
            start_date=(start - timedelta(days=60)).isoformat(),
            end_date=end_text,
        )
    )
    daily_history = market_data.get_daily_history(
        symbols_csv=symbols_csv,
        count=400,
    )
    examples = build_signal_quality_examples(
        master_rows=rows,
        opening_history=opening_history,
        daily_history=daily_history,
    )
    result = walk_forward_signal_quality(
        examples,
        config=walk_forward_config,
    )
    summary = build_signal_quality_summary(
        result,
        config=walk_forward_config,
    )
    if result.latest_model is None:
        raise SignalQualityBackfillError(
            "Signal Quality model history thresholds were not met"
        )

    root = research_root / "signal_quality"
    dataset_path = root / "datasets" / (
        f"signal_quality_{start_text}_to_{end_text}.csv"
    )
    walk_forward_path = root / "walk_forward" / (
        f"signal_quality_walk_forward_{start_text}_to_{end_text}.csv"
    )
    summary_path = root / "walk_forward" / (
        f"signal_quality_summary_{start_text}_to_{end_text}.json"
    )
    model_path = root / "models" / (
        f"model_through_{end_text}.json"
    )

    staging = root / (
        f".staging_{start_text}_to_{end_text}"
    )
    staged_dataset = staging / "dataset.csv"
    staged_walk_forward = staging / "walk_forward.csv"
    staged_summary = staging / "summary.json"
    staged_model = staging / "model.json"
    write_signal_quality_dataset(
        examples=examples,
        output_path=staged_dataset,
    )
    write_signal_quality_walk_forward_csv(
        result,
        staged_walk_forward,
    )
    write_signal_quality_summary_json(summary, staged_summary)
    write_signal_quality_model_atomic(
        result.latest_model,
        staged_model,
    )

    for destination in (
        dataset_path,
        walk_forward_path,
        summary_path,
        model_path,
    ):
        destination.parent.mkdir(parents=True, exist_ok=True)
    staged_dataset.replace(dataset_path)
    staged_walk_forward.replace(walk_forward_path)
    staged_summary.replace(summary_path)
    staged_model.replace(model_path)
    staging.rmdir()

    scored_rows = sum(
        row.status == "SCORED" for row in result.observations
    )
    return SignalQualityBackfillResult(
        source_master_path=source_master,
        dataset_path=dataset_path,
        walk_forward_path=walk_forward_path,
        summary_path=summary_path,
        model_path=model_path,
        dataset_rows=len(examples),
        scored_rows=scored_rows,
        unscored_rows=len(result.observations) - scored_rows,
    )
