"""Read-only live scoring for existing Manipulation INVEST signals."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
from typing import Any, Iterable

from .signal_quality_features import (
    SignalQualityFeatureError,
    build_signal_quality_features,
)
from .signal_quality_model import (
    SignalQualityModel,
    SignalQualityModelError,
    load_signal_quality_model,
    predict_signal_quality,
)


_MODEL_PATTERN = re.compile(
    r"^model_through_"
    r"(?P<cutoff>\d{4}-\d{2}-\d{2})"
    r"\.json$"
)


def _date_value(value: date | str) -> date:
    if isinstance(value, datetime):
        raise ValueError("trading date must not include a time")
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value).strip())


def find_latest_signal_quality_model_before(
    *,
    trading_date: date | str,
    models_dir: Path | str,
) -> Path | None:
    """Return the newest model filename cutoff strictly before a date."""
    cutoff = _date_value(trading_date)
    directory = Path(models_dir)
    if not directory.exists():
        return None
    candidates = []
    for path in directory.glob("model_through_*.json"):
        match = _MODEL_PATTERN.match(path.name)
        if match is None:
            continue
        try:
            model_cutoff = date.fromisoformat(match.group("cutoff"))
        except ValueError:
            continue
        if model_cutoff < cutoff:
            candidates.append((model_cutoff, str(path), path))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[-1][2]


def _rank_context(
    *,
    scanner_statistics: Iterable[Any],
    scanner: Any,
) -> dict[str, tuple[float, int, int]]:
    ranked = scanner.rank_candidates(scanner_statistics or [])
    count = len(ranked)
    return {
        str(statistics.symbol).strip().upper(): (
            float(statistics.v2_ranking_score),
            rank,
            count,
        )
        for rank, statistics in enumerate(ranked, start=1)
    }


def _base_payload(
    *,
    trading_date: str,
    status: str,
    model: SignalQualityModel | None,
    records: list[dict],
) -> dict[str, Any]:
    return {
        "tradingDate": trading_date,
        "status": status,
        "shadowOnly": True,
        "productionBehaviorChanged": False,
        "modelVersion": (
            model.model_version if model is not None else None
        ),
        "modelTrainingStartDate": (
            model.training_start_date if model is not None else None
        ),
        "modelTrainingEndDate": (
            model.training_end_date if model is not None else None
        ),
        "modelObservationCount": (
            model.observation_count if model is not None else 0
        ),
        "modelSessionCount": (
            model.session_count if model is not None else 0
        ),
        "records": records,
    }


def build_live_signal_quality_payload(
    *,
    trading_date: date | str,
    stocks: dict,
    scanner_statistics: Iterable[Any],
    scanner: Any,
    opening_history: dict[str, list[dict]],
    daily_history: dict[str, list[dict]],
    model: SignalQualityModel,
) -> dict[str, Any]:
    """Build independent per-symbol shadow records without mutation."""
    trading_day = _date_value(trading_date)
    trading_date_text = trading_day.isoformat()
    if date.fromisoformat(model.training_end_date) >= trading_day:
        raise SignalQualityModelError(
            "Signal Quality model cutoff must precede the scored date"
        )
    rank_context = _rank_context(
        scanner_statistics=scanner_statistics,
        scanner=scanner,
    )
    invest_stocks = sorted(
        (
            stock
            for stock in stocks.values()
            if stock.signal == "INVEST"
            and isinstance(stock.opening_bar, dict)
        ),
        key=lambda stock: stock.symbol,
    )
    records = []
    for stock in invest_stocks:
        symbol = str(stock.symbol).strip().upper()
        context = rank_context.get(symbol)
        try:
            features = build_signal_quality_features(
                trading_date=trading_date_text,
                stock=stock,
                prior_opening_bars=opening_history.get(symbol, []),
                prior_daily_bars=daily_history.get(symbol, []),
                v2_score=(context[0] if context else None),
                v2_rank=(context[1] if context else None),
                v2_eligible_count=(context[2] if context else None),
            )
        except SignalQualityFeatureError as error:
            records.append(
                {
                    "symbol": symbol,
                    "status": "INCOMPLETE_FEATURES",
                    "detail": str(error),
                }
            )
            continue

        try:
            prediction = predict_signal_quality(model, features)
        except SignalQualityModelError as error:
            records.append(
                {
                    "symbol": symbol,
                    "status": "MODEL_ERROR",
                    "detail": str(error),
                    "features": features.model_mapping(),
                }
            )
            continue

        records.append(
            {
                "symbol": symbol,
                "status": "SCORED",
                "expectedReturnPct": prediction.expected_return_pct,
                "rawUnclippedReturnPct": (
                    prediction.raw_unclipped_return_pct
                ),
                "qualityScore": prediction.quality_score,
                "qualityBand": prediction.quality_band,
                "clipped": prediction.clipped,
                "intercept": prediction.intercept,
                "contributions": [
                    {"feature": name, "value": value}
                    for name, value in prediction.contributions
                ],
                "features": features.model_mapping(),
                "featureSchemaVersion": (
                    model.feature_schema_version
                ),
                "modelTrainingEndDate": model.training_end_date,
                "modelObservationCount": model.observation_count,
            }
        )

    scored_count = sum(
        record["status"] == "SCORED" for record in records
    )
    if not records:
        status = "NO_INVEST_SIGNALS"
    elif scored_count == len(records):
        status = "SCORED"
    elif scored_count:
        status = "PARTIAL"
    elif all(
        record["status"] == "INCOMPLETE_FEATURES"
        for record in records
    ):
        status = "INCOMPLETE_FEATURES"
    else:
        status = "MODEL_ERROR"
    return _base_payload(
        trading_date=trading_date_text,
        status=status,
        model=model,
        records=records,
    )


def write_signal_quality_payload_atomic(
    *,
    payload: dict[str, Any],
    output_path: Path | str,
) -> Path:
    """Replace one live snapshot only after complete JSON serialization."""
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


def write_live_signal_quality_snapshot(
    *,
    trading_date: date | str,
    stocks: dict,
    scanner_statistics: Iterable[Any],
    scanner: Any,
    market_data: Any,
    research_dir: Path | str = "runtime/research/signal_quality",
    output_path: Path | str | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Read history in two batches and persist a shadow-only snapshot."""
    trading_day = _date_value(trading_date)
    trading_date_text = trading_day.isoformat()
    root = Path(research_dir)
    destination = (
        Path(output_path)
        if output_path is not None
        else root / "live" / f"{trading_date_text}.json"
    )
    invest_symbols = sorted(
        {
            str(stock.symbol).strip().upper()
            for stock in stocks.values()
            if stock.signal == "INVEST"
            and isinstance(stock.opening_bar, dict)
        }
    )
    if not invest_symbols:
        payload = _base_payload(
            trading_date=trading_date_text,
            status="NO_INVEST_SIGNALS",
            model=None,
            records=[],
        )
        return (
            write_signal_quality_payload_atomic(
                payload=payload, output_path=destination
            ),
            payload,
        )

    model_path = find_latest_signal_quality_model_before(
        trading_date=trading_day,
        models_dir=root / "models",
    )
    if model_path is None:
        payload = _base_payload(
            trading_date=trading_date_text,
            status="NO_CAUSAL_MODEL",
            model=None,
            records=[],
        )
        return (
            write_signal_quality_payload_atomic(
                payload=payload, output_path=destination
            ),
            payload,
        )

    model = load_signal_quality_model(model_path)
    symbols_csv = ",".join(invest_symbols)
    opening_history = (
        market_data.get_historical_opening_15min_bars(
            symbols_csv=symbols_csv,
            start_date=(trading_day - timedelta(days=60)).isoformat(),
            end_date=trading_date_text,
        )
    )
    daily_history = market_data.get_daily_history(
        symbols_csv=symbols_csv,
        count=60,
    )
    payload = build_live_signal_quality_payload(
        trading_date=trading_date_text,
        stocks=stocks,
        scanner_statistics=scanner_statistics,
        scanner=scanner,
        opening_history=opening_history,
        daily_history=daily_history,
        model=model,
    )
    payload["modelPath"] = str(model_path)
    written = write_signal_quality_payload_atomic(
        payload=payload,
        output_path=destination,
    )
    return written, payload
