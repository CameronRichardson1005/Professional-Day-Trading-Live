from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from .webull_account_parser import ParsedWebullPosition
from .webull_pnl_reconciler import WebullPnlReconciliationResult


class WebullProtectiveExitOwnershipError(RuntimeError):
    """A stable, non-sensitive ownership verification failure."""


@dataclass(frozen=True)
class WebullProtectiveExitOwnership:
    bot_position_id: str
    symbol: str
    bot_filled_quantity: float
    verified_bot_sold_quantity: float
    bot_remaining_quantity: float
    protected_quantity: float
    broker_position_quantity: float
    safe_exit_quantity: int
    observed_at: datetime
    pnl_generation: int


def _aware(value: datetime | None) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def _finite_number(
    value: object,
    *,
    nonnegative: bool = False,
    positive: bool = False,
) -> float:
    if isinstance(value, bool):
        raise ValueError

    number = float(value)

    if not math.isfinite(number):
        raise ValueError

    if positive and number <= 0:
        raise ValueError

    if nonnegative and number < 0:
        raise ValueError

    return number


def _protected_quantity(
    *,
    symbol: str,
    whole_symbol_protection: frozenset[str],
    protected_quantities: Mapping[str, float],
    broker_quantity: float,
) -> float:
    whole = {
        str(value).strip().upper()
        for value in whole_symbol_protection
    }

    if symbol in whole:
        return broker_quantity

    normalized: dict[str, float] = {}

    try:
        for raw_symbol, raw_quantity in protected_quantities.items():
            key = str(raw_symbol).strip().upper()

            if not key or key in normalized:
                raise ValueError

            normalized[key] = _finite_number(
                raw_quantity,
                nonnegative=True,
            )
    except (AttributeError, TypeError, ValueError):
        raise WebullProtectiveExitOwnershipError(
            "PROTECTED_QUANTITY_UNVERIFIED"
        ) from None

    protected = normalized.get(symbol, 0.0)

    if protected > broker_quantity:
        raise WebullProtectiveExitOwnershipError(
            "PROTECTED_QUANTITY_UNVERIFIED"
        )

    return protected


def resolve_webull_protective_exit_ownership(
    *,
    reconciliation: WebullPnlReconciliationResult,
    bot_position_id: str,
    broker_positions: Sequence[ParsedWebullPosition],
    whole_symbol_protection: frozenset[str],
    protected_quantities: Mapping[str, float],
    now: datetime,
    max_snapshot_age_seconds: int = 60,
) -> WebullProtectiveExitOwnership:
    key = str(bot_position_id).strip()

    if (
        not key
        or not _aware(now)
        or isinstance(max_snapshot_age_seconds, bool)
        or not isinstance(max_snapshot_age_seconds, int)
        or max_snapshot_age_seconds <= 0
    ):
        raise WebullProtectiveExitOwnershipError(
            "EXIT_OWNERSHIP_UNVERIFIED"
        )

    state = getattr(reconciliation, "state", None)

    if (
        not getattr(reconciliation, "verified", False)
        or getattr(reconciliation, "outcome", None) != "VERIFIED"
        or state is None
        or isinstance(state.generation, bool)
        or not isinstance(state.generation, int)
        or state.generation <= 0
    ):
        raise WebullProtectiveExitOwnershipError(
            "EXIT_OWNERSHIP_UNVERIFIED"
        )

    observed_at = getattr(reconciliation, "observed_at", None)

    if not _aware(observed_at):
        raise WebullProtectiveExitOwnershipError(
            "EXIT_SNAPSHOT_STALE"
        )

    observed_utc = observed_at.astimezone(UTC)
    age = now.astimezone(UTC) - observed_utc

    if (
        age.total_seconds() < 0
        or age.total_seconds() > max_snapshot_age_seconds
    ):
        raise WebullProtectiveExitOwnershipError(
            "EXIT_SNAPSHOT_STALE"
        )

    selected = [
        item
        for item in state.trades
        if item.trade_key == key
    ]

    if len(selected) != 1:
        raise WebullProtectiveExitOwnershipError(
            "EXIT_OWNERSHIP_UNVERIFIED"
        )

    selected_trade = selected[0]
    symbol = str(selected_trade.symbol).strip().upper()

    if (
        not symbol
        or selected_trade.preview_match_status != "MATCHED"
        or selected_trade.status not in {"OPEN", "PARTIALLY CLOSED"}
    ):
        raise WebullProtectiveExitOwnershipError(
            "EXIT_OWNERSHIP_UNVERIFIED"
        )

    ambiguous_trades = [
        item
        for item in state.trades
        if (
            item.trade_key != key
            and str(item.symbol).strip().upper() == symbol
            and item.preview_match_status == "MATCHED"
            and item.status in {"OPEN", "PARTIALLY CLOSED"}
            and float(item.remaining_quantity) > 0
        )
    ]

    if ambiguous_trades:
        raise WebullProtectiveExitOwnershipError(
            "EXIT_OWNERSHIP_UNVERIFIED"
        )

    try:
        initial = _finite_number(
            selected_trade.initial_quantity,
            positive=True,
        )
        remaining = _finite_number(
            selected_trade.remaining_quantity,
            positive=True,
        )
    except (TypeError, ValueError):
        raise WebullProtectiveExitOwnershipError(
            "EXIT_OWNERSHIP_UNVERIFIED"
        ) from None

    if remaining > initial:
        raise WebullProtectiveExitOwnershipError(
            "EXIT_OWNERSHIP_UNVERIFIED"
        )

    sold = round(initial - remaining, 6)

    try:
        matched_sold = round(sum(
            _finite_number(match.quantity, positive=True)
            for match in state.realized_matches
            if match.buy_order_key == key
        ), 6)
    except (TypeError, ValueError):
        raise WebullProtectiveExitOwnershipError(
            "EXIT_OWNERSHIP_UNVERIFIED"
        ) from None

    if abs(matched_sold - sold) > 0.000001:
        raise WebullProtectiveExitOwnershipError(
            "EXIT_OWNERSHIP_UNVERIFIED"
        )

    matches = [
        item
        for item in broker_positions
        if str(item.symbol).strip().upper() == symbol
    ]

    if len(matches) != 1:
        raise WebullProtectiveExitOwnershipError(
            "EXIT_POSITION_MISMATCH"
        )

    try:
        broker_quantity = _finite_number(
            matches[0].quantity,
            positive=True,
        )
    except (TypeError, ValueError):
        raise WebullProtectiveExitOwnershipError(
            "EXIT_POSITION_MISMATCH"
        ) from None

    protected = _protected_quantity(
        symbol=symbol,
        whole_symbol_protection=whole_symbol_protection,
        protected_quantities=protected_quantities,
        broker_quantity=broker_quantity,
    )
    safe_quantity = math.floor(min(
        remaining,
        broker_quantity - protected,
    ))

    if safe_quantity <= 0:
        raise WebullProtectiveExitOwnershipError(
            "NO_BOT_OWNED_SHARES_AVAILABLE"
        )

    return WebullProtectiveExitOwnership(
        bot_position_id=key,
        symbol=symbol,
        bot_filled_quantity=round(initial, 6),
        verified_bot_sold_quantity=sold,
        bot_remaining_quantity=round(remaining, 6),
        protected_quantity=round(protected, 6),
        broker_position_quantity=round(broker_quantity, 6),
        safe_exit_quantity=safe_quantity,
        observed_at=observed_utc,
        pnl_generation=state.generation,
    )
