"""Historical dataset construction for Manipulation signal quality."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from math import isfinite
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .models import Stock
from .signal_quality_features import (
    FEATURE_SCHEMA_VERSION,
    MODEL_FEATURE_NAMES,
    SignalQualityFeatureError,
    SignalQualityFeatures,
    build_signal_quality_features,
)


DATASET_SCHEMA_VERSION = "SIGNAL_QUALITY_DATASET_V1"

DATASET_COLUMNS = (
    "schema_version",
    "date",
    "symbol",
    "outcome",
    "realized_return_pct",
    *MODEL_FEATURE_NAMES,
)

OPTIONAL_CONTINUOUS_FEATURES = {
    "relative_opening_volume_20",
    "v2_score",
    "v2_rank_percentile",
    "prior_close_trend_20",
}

NEW_YORK = ZoneInfo("America/New_York")

_REALIZED_MASTER_PATTERN = re.compile(
    r"^scanner_realized_master_"
    r"(?P<start>\d{4}-\d{2}-\d{2})"
    r"_to_"
    r"(?P<end>\d{4}-\d{2}-\d{2})"
    r"\.csv$"
)


@dataclass(frozen=True)
class SignalQualityExample:
    trading_date: str
    symbol: str
    features: SignalQualityFeatures
    realized_return_pct: float
    outcome: str


def _finite_float(value: Any) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if isfinite(result) else None


def _positive_integer(value: Any) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    try:
        result = int(text)
    except (TypeError, ValueError):
        return None
    if str(result) != text or result < 1:
        return None
    return result


def _timestamp(value: Any) -> datetime:
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _opening_index(
    opening_history: dict[str, list[dict]],
) -> dict[tuple[str, str], dict]:
    result: dict[tuple[str, str], tuple[datetime, dict]] = {}
    for raw_symbol, bars in opening_history.items():
        symbol = str(raw_symbol).strip().upper()
        for bar in bars:
            try:
                timestamp = _timestamp(bar["t"])
            except (KeyError, TypeError, ValueError):
                continue
            day = timestamp.astimezone(NEW_YORK).date().isoformat()
            key = (day, symbol)
            existing = result.get(key)
            if existing is None or timestamp > existing[0]:
                result[key] = (timestamp, bar)
    return {
        key: value[1]
        for key, value in result.items()
    }


def _v2_counts(
    master_rows: Iterable[dict[str, Any]],
) -> dict[str, int]:
    ranks_by_date: dict[str, set[int]] = {}
    for row in master_rows:
        rank = _positive_integer(row.get("v2_rank"))
        trading_date = str(row.get("date", "")).strip()
        if rank is not None and trading_date:
            ranks_by_date.setdefault(trading_date, set()).add(rank)
    return {
        trading_date: max(ranks)
        for trading_date, ranks in ranks_by_date.items()
    }


def _eligible(row: dict[str, Any]) -> bool:
    return (
        row.get("evaluation_status") == "OK"
        and row.get("manipulation_signal") == "INVEST"
        and row.get("post_opening_outcome_clean") == "YES"
        and _finite_float(
            row.get("manipulation_return_pct")
        )
        is not None
    )


def build_signal_quality_examples(
    *,
    master_rows: Iterable[dict[str, Any]],
    opening_history: dict[str, list[dict]],
    daily_history: dict[str, list[dict]],
) -> tuple[SignalQualityExample, ...]:
    """Join eligible realized signals to immutable causal features."""
    rows = list(master_rows)
    opening_by_date = _opening_index(opening_history)
    v2_counts = _v2_counts(rows)
    examples = []

    for row in rows:
        if not _eligible(row):
            continue

        trading_date = str(row.get("date", "")).strip()
        symbol = str(row.get("symbol", "")).strip().upper()
        current_opening = opening_by_date.get(
            (trading_date, symbol)
        )
        if current_opening is None:
            continue

        atr = _finite_float(row.get("atr_14"))
        opening_volume = _finite_float(current_opening.get("v"))
        if atr is None or opening_volume is None:
            continue

        try:
            opening_bar = {
                "t": current_opening["t"],
                "o": float(row["opening_open"]),
                "h": float(row["opening_high"]),
                "l": float(row["opening_low"]),
                "c": float(row["opening_close"]),
                "v": opening_volume,
            }
        except (KeyError, TypeError, ValueError):
            continue

        stock = Stock(symbol=symbol)
        stock.signal = "INVEST"
        stock.atr = atr
        stock.opening_bar = opening_bar

        rank = _positive_integer(row.get("v2_rank"))
        score = _finite_float(row.get("v2_score"))
        if rank is None and score is None:
            count = None
        else:
            count = v2_counts.get(trading_date)

        try:
            features = build_signal_quality_features(
                trading_date=trading_date,
                stock=stock,
                prior_opening_bars=opening_history.get(
                    symbol, []
                ),
                prior_daily_bars=daily_history.get(symbol, []),
                v2_score=score,
                v2_rank=rank,
                v2_eligible_count=count,
            )
        except SignalQualityFeatureError:
            continue

        realized_return = _finite_float(
            row.get("manipulation_return_pct")
        )
        if realized_return is None:
            continue
        examples.append(
            SignalQualityExample(
                trading_date=features.trading_date,
                symbol=symbol,
                features=features,
                realized_return_pct=realized_return,
                outcome=str(
                    row.get("manipulation_outcome", "")
                ).strip(),
            )
        )

    examples.sort(
        key=lambda example: (
            example.trading_date,
            example.symbol,
        )
    )
    return tuple(examples)


def _date_value(value: date | str, *, label: str) -> date:
    if isinstance(value, datetime):
        raise ValueError(f"{label} must not include a time")
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError) as error:
        raise ValueError(f"{label} must be an ISO date") from error


def find_covering_realized_master(
    *,
    start_date: date | str,
    end_date: date | str,
    research_dir: Path | str = "runtime/research",
) -> Path:
    """Find the narrowest scanner master covering the whole interval."""
    requested_start = _date_value(start_date, label="start date")
    requested_end = _date_value(end_date, label="end date")
    if requested_start > requested_end:
        raise ValueError("start date must not be after end date")

    candidates = []
    directory = Path(research_dir)
    if directory.exists():
        for path in directory.glob("scanner_realized_master_*.csv"):
            match = _REALIZED_MASTER_PATTERN.match(path.name)
            if match is None:
                continue
            try:
                file_start = date.fromisoformat(match.group("start"))
                file_end = date.fromisoformat(match.group("end"))
            except ValueError:
                continue
            if (
                file_start <= requested_start
                and file_end >= requested_end
            ):
                candidates.append(
                    (
                        (file_end - file_start).days,
                        -file_end.toordinal(),
                        str(path),
                        path,
                    )
                )

    if not candidates:
        raise FileNotFoundError(
            "No realized scanner master can cover the requested interval"
        )
    candidates.sort(key=lambda item: item[:3])
    return candidates[0][3]


def _csv_value(value: float | None) -> str:
    return "" if value is None else repr(float(value))


def write_signal_quality_dataset(
    *,
    examples: Iterable[SignalQualityExample],
    output_path: Path | str,
) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    ordered = sorted(
        examples,
        key=lambda example: (
            example.trading_date,
            example.symbol,
        ),
    )
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=DATASET_COLUMNS)
        writer.writeheader()
        for example in ordered:
            mapping = example.features.model_mapping()
            writer.writerow(
                {
                    "schema_version": DATASET_SCHEMA_VERSION,
                    "date": example.trading_date,
                    "symbol": example.symbol,
                    "outcome": example.outcome,
                    "realized_return_pct": _csv_value(
                        example.realized_return_pct
                    ),
                    **{
                        name: _csv_value(mapping[name])
                        for name in MODEL_FEATURE_NAMES
                    },
                }
            )
    temporary.replace(path)
    return path


def _required_float(row: dict[str, str], name: str) -> float:
    value = _finite_float(row.get(name))
    if value is None:
        raise ValueError(f"{name} must be finite")
    return value


def load_signal_quality_dataset(
    path: Path | str,
) -> tuple[SignalQualityExample, ...]:
    source = Path(path)
    with source.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        columns = set(reader.fieldnames or ())
        missing_columns = set(DATASET_COLUMNS) - columns
        if missing_columns:
            raise ValueError(
                "Signal Quality dataset is missing required columns: "
                + ", ".join(sorted(missing_columns))
            )
        rows = list(reader)

    examples = []
    keys = set()
    for row in rows:
        if row["schema_version"] != DATASET_SCHEMA_VERSION:
            raise ValueError("Unknown Signal Quality dataset schema")
        try:
            trading_date = date.fromisoformat(row["date"]).isoformat()
        except ValueError as error:
            raise ValueError("dataset date must be an ISO date") from error
        symbol = row["symbol"].strip().upper()
        if not symbol:
            raise ValueError("dataset symbol is required")
        key = (trading_date, symbol)
        if key in keys:
            raise ValueError(
                f"Duplicate dataset row for {trading_date} {symbol}"
            )
        keys.add(key)

        feature_values: dict[str, float | None] = {}
        for name in MODEL_FEATURE_NAMES:
            text = row[name].strip()
            if not text and name in OPTIONAL_CONTINUOUS_FEATURES:
                feature_values[name] = None
            else:
                feature_values[name] = _required_float(row, name)

        for feature_name, indicator_name in (
            (
                "relative_opening_volume_20",
                "relative_opening_volume_missing",
            ),
            ("prior_close_trend_20", "prior_close_trend_20_missing"),
        ):
            is_missing = feature_values[feature_name] is None
            expected = 1.0 if is_missing else 0.0
            if feature_values[indicator_name] != expected:
                raise ValueError(
                    f"{indicator_name} does not match missing value"
                )
        v2_missing = (
            feature_values["v2_score"] is None
            and feature_values["v2_rank_percentile"] is None
        )
        if (
            (feature_values["v2_score"] is None)
            != (feature_values["v2_rank_percentile"] is None)
            or feature_values["v2_context_missing"]
            != (1.0 if v2_missing else 0.0)
        ):
            raise ValueError(
                "v2_context_missing does not match V2 values"
            )

        features = SignalQualityFeatures(
            trading_date=trading_date,
            symbol=symbol,
            **feature_values,
        )
        examples.append(
            SignalQualityExample(
                trading_date=trading_date,
                symbol=symbol,
                features=features,
                realized_return_pct=_required_float(
                    row, "realized_return_pct"
                ),
                outcome=row["outcome"].strip(),
            )
        )

    examples.sort(
        key=lambda example: (
            example.trading_date,
            example.symbol,
        )
    )
    return tuple(examples)
