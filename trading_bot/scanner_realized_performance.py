from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .models import Stock
from .scanner_data_quality import analyze_minute_session
from .scanner_outcome_research import (
    evaluate_manipulation_realized_outcome,
)
from .strategy import ManipulationStrategy


UTC = ZoneInfo("UTC")


@dataclass(frozen=True)
class RealizedStrategyObservation:
    date: str
    symbol: str
    atr_14: float

    opening_open: float
    opening_high: float
    opening_low: float
    opening_close: float

    minute_bars: int
    missing_minutes: int
    missing_opening_minutes: int
    missing_post_opening_minutes: int
    post_opening_outcome_clean: bool

    manipulation_signal: str
    manipulation_entry: float | None
    manipulation_target: float | None
    manipulation_trading_stop: float | None
    manipulation_filled: bool | None
    manipulation_outcome: str | None
    manipulation_return_pct: float | None


def _parse_timestamp(value: object) -> datetime:
    text = str(value).strip()

    if text.endswith("Z"):
        text = text[:-1] + "+00:00"

    timestamp = datetime.fromisoformat(text)

    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)

    return timestamp.astimezone(UTC)


def aggregate_minute_bars_to_5m_dicts(
    minute_bars: list[dict],
) -> list[dict]:
    """Aggregate complete five-minute buckets for outcome research."""
    buckets: dict[datetime, dict[datetime, dict]] = {}

    for bar in minute_bars:
        if not {"t", "o", "h", "l", "c"}.issubset(bar):
            continue

        timestamp = _parse_timestamp(bar["t"])
        minute = timestamp.replace(second=0, microsecond=0)
        bucket_start = minute.replace(
            minute=minute.minute - (minute.minute % 5),
        )
        buckets.setdefault(bucket_start, {})[minute] = bar

    result = []

    for bucket_start in sorted(buckets):
        expected = tuple(
            bucket_start + timedelta(minutes=offset)
            for offset in range(5)
        )
        bucket = buckets[bucket_start]

        if not all(timestamp in bucket for timestamp in expected):
            continue

        bars = [bucket[timestamp] for timestamp in expected]
        result.append({
            "t": bucket_start.isoformat().replace("+00:00", "Z"),
            "o": float(bars[0]["o"]),
            "h": max(float(bar["h"]) for bar in bars),
            "l": min(float(bar["l"]) for bar in bars),
            "c": float(bars[-1]["c"]),
            "v": sum(float(bar.get("v", 0) or 0) for bar in bars),
        })

    return result


def evaluate_realized_strategy_observation(
    *,
    session: date,
    symbol: str,
    opening_bar: dict,
    atr_14: float,
    minute_bars: list[dict],
    manipulation_strategy: ManipulationStrategy | None = None,
) -> RealizedStrategyObservation:
    """Evaluate Manipulation for one historical symbol and session."""
    if atr_14 <= 0:
        raise ValueError("ATR14 must be positive.")

    quality = analyze_minute_session(
        session=session,
        bars=minute_bars,
    )
    strategy = manipulation_strategy or ManipulationStrategy()
    stock = strategy.evaluate(
        Stock(symbol=symbol),
        opening_bar,
        float(atr_14),
    )
    outcome = evaluate_manipulation_realized_outcome(
        stock=stock,
        bars=aggregate_minute_bars_to_5m_dicts(minute_bars),
    )

    return RealizedStrategyObservation(
        date=session.isoformat(),
        symbol=symbol,
        atr_14=float(atr_14),
        opening_open=float(opening_bar["o"]),
        opening_high=float(opening_bar["h"]),
        opening_low=float(opening_bar["l"]),
        opening_close=float(opening_bar["c"]),
        minute_bars=quality.observed_regular_minutes,
        missing_minutes=quality.missing_total,
        missing_opening_minutes=quality.missing_opening_minutes,
        missing_post_opening_minutes=(
            quality.missing_post_opening_minutes
        ),
        post_opening_outcome_clean=quality.post_opening_outcome_clean,
        manipulation_signal=stock.signal,
        manipulation_entry=stock.limit_buy,
        manipulation_target=stock.limit_sell,
        manipulation_trading_stop=stock.trading_stop_loss,
        manipulation_filled=(
            outcome.filled if outcome is not None else None
        ),
        manipulation_outcome=(
            outcome.outcome if outcome is not None else None
        ),
        manipulation_return_pct=(
            outcome.return_pct if outcome is not None else None
        ),
    )
