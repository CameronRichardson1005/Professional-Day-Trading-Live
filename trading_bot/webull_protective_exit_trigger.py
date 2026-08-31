from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from typing import Literal

from .webull_paper_lifecycle import CompletedBar


class WebullProtectiveExitTriggerError(RuntimeError):
    """A stable, non-sensitive protective-trigger failure."""


@dataclass(frozen=True)
class ProtectiveExitLevels:
    stop_price: float
    target_price: float
    entry_price: float


@dataclass(frozen=True)
class ProtectiveExitTrigger:
    reason: Literal["NO_EXIT", "STOP", "TARGET"]
    limit_price: float | None
    stop_price: float
    target_price: float
    bar_started_at: datetime
    bar_ended_at: datetime


def _aware(value: datetime) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def _validate_levels(
    levels: ProtectiveExitLevels,
) -> tuple[float, float, float]:
    try:
        stop = float(levels.stop_price)
        target = float(levels.target_price)
        entry = float(levels.entry_price)
    except (AttributeError, TypeError, ValueError) as error:
        raise WebullProtectiveExitTriggerError(
            "EXIT_LEVELS_UNAVAILABLE"
        ) from error

    if (
        not all(isfinite(value) for value in (stop, target, entry))
        or stop <= 0
        or not stop < entry < target
    ):
        raise WebullProtectiveExitTriggerError(
            "EXIT_LEVELS_UNAVAILABLE"
        )

    return stop, target, entry


def _validate_completed_bar(
    *,
    symbol: str,
    bar: CompletedBar,
    now: datetime,
) -> None:
    if not _aware(now):
        raise WebullProtectiveExitTriggerError(
            "EXIT_BAR_INVALID"
        )

    if (
        not isinstance(bar, CompletedBar)
        or not symbol.strip()
        or bar.symbol != symbol.strip().upper()
        or not _aware(bar.started_at)
        or not _aware(bar.ended_at)
        or bar.high_price < bar.low_price
    ):
        raise WebullProtectiveExitTriggerError(
            "EXIT_BAR_INVALID"
        )

    if bar.ended_at > now.astimezone(UTC):
        raise WebullProtectiveExitTriggerError(
            "EXIT_BAR_INCOMPLETE"
        )


def evaluate_protective_exit(
    *,
    symbol: str,
    levels: ProtectiveExitLevels,
    bar: CompletedBar,
    last_evaluated_bar_end: datetime | None,
    now: datetime,
) -> ProtectiveExitTrigger:
    _validate_completed_bar(
        symbol=symbol,
        bar=bar,
        now=now,
    )
    stop, target, _ = _validate_levels(levels)

    if last_evaluated_bar_end is not None:
        if not _aware(last_evaluated_bar_end):
            raise WebullProtectiveExitTriggerError(
                "EXIT_BAR_INVALID"
            )

        if bar.ended_at <= last_evaluated_bar_end.astimezone(UTC):
            raise WebullProtectiveExitTriggerError(
                "EXIT_BAR_ALREADY_APPLIED"
            )

    if bar.low_price <= stop:
        reason: Literal["NO_EXIT", "STOP", "TARGET"] = "STOP"
        limit_price = min(stop, bar.open_price)
    elif bar.high_price >= target:
        reason = "TARGET"
        limit_price = target
    else:
        reason = "NO_EXIT"
        limit_price = None

    return ProtectiveExitTrigger(
        reason=reason,
        limit_price=(
            None
            if limit_price is None
            else round(limit_price, 4)
        ),
        stop_price=round(stop, 4),
        target_price=round(target, 4),
        bar_started_at=bar.started_at.astimezone(UTC),
        bar_ended_at=bar.ended_at.astimezone(UTC),
    )
