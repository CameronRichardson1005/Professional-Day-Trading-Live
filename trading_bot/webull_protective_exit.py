from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from fcntl import LOCK_EX, LOCK_SH, LOCK_UN, flock
from pathlib import Path
from typing import Callable, Iterator

from .webull_protective_exit_ownership import (
    WebullProtectiveExitOwnership,
)
from .webull_paper_lifecycle import CompletedBar
from .webull_protective_exit_trigger import ProtectiveExitTrigger


class WebullProtectiveExitError(RuntimeError):
    """A stable, non-sensitive protective-exit failure."""


def _aware(value: datetime) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def _finite(value: object) -> float:
    if isinstance(value, bool):
        raise ValueError

    number = float(value)

    if not math.isfinite(number):
        raise ValueError

    return number


def protective_exit_parent_key(
    *,
    bot_position_id: str,
    symbol: str,
    trigger_reason: str,
    trigger_bar_end: datetime,
) -> str:
    bot_key = str(bot_position_id).strip()
    ticker = str(symbol).strip().upper()
    reason = str(trigger_reason).strip().upper()

    if (
        not bot_key
        or not ticker
        or reason not in {"STOP", "TARGET"}
        or not _aware(trigger_bar_end)
    ):
        raise WebullProtectiveExitError(
            "EXIT_IDENTITY_INVALID"
        )

    material = "|".join((
        "1",
        bot_key,
        ticker,
        reason,
        trigger_bar_end.astimezone(UTC).isoformat(),
    ))
    digest = hashlib.sha256(
        material.encode("utf-8")
    ).hexdigest()[:24]
    return f"wpx-{digest}"


def protective_exit_client_order_id(
    *,
    parent_key: str,
    attempt_index: int,
    cumulative_filled_quantity: float,
    quantity: int,
) -> str:
    key = str(parent_key).strip()

    try:
        cumulative = _finite(cumulative_filled_quantity)
    except (TypeError, ValueError):
        raise WebullProtectiveExitError(
            "EXIT_IDENTITY_INVALID"
        ) from None

    if (
        not key
        or isinstance(attempt_index, bool)
        or not isinstance(attempt_index, int)
        or attempt_index < 0
        or isinstance(quantity, bool)
        or not isinstance(quantity, int)
        or quantity <= 0
        or cumulative < 0
    ):
        raise WebullProtectiveExitError(
            "EXIT_IDENTITY_INVALID"
        )

    material = (
        f"{key}|{attempt_index}|"
        f"{cumulative:.6f}|{quantity}"
    )
    digest = hashlib.sha256(
        material.encode("utf-8")
    ).hexdigest()[:24]
    return f"wpxa-{digest}"


@dataclass(frozen=True)
class WebullProtectiveExitIntent:
    parent_key: str
    client_order_id: str
    attempt_index: int
    bot_position_id: str
    symbol: str
    quantity: int
    limit_price: float
    trigger_reason: str
    trigger_bar_started_at: datetime
    trigger_bar_ended_at: datetime
    pricing_bar_started_at: datetime
    pricing_bar_ended_at: datetime
    stop_price: float
    target_price: float
    bot_filled_quantity: float
    verified_bot_sold_quantity: float
    bot_remaining_quantity: float
    protected_quantity: float
    broker_position_quantity: float
    safe_exit_quantity: int
    ownership_observed_at: datetime
    pnl_generation: int
    cumulative_filled_quantity: float
    created_at: datetime
    strategy_name: str = "PROTECTIVE_REDUCE_ONLY_EXIT"
    side: str = "SELL"
    order_type: str = "LIMIT"
    time_in_force: str = "DAY"
    support_trading_session: str = "CORE"

    def __post_init__(self) -> None:
        bot_key = str(self.bot_position_id).strip()
        symbol = str(self.symbol).strip().upper()
        reason = str(self.trigger_reason).strip().upper()

        if (
            not bot_key
            or not symbol
            or reason not in {"STOP", "TARGET"}
            or self.strategy_name != "PROTECTIVE_REDUCE_ONLY_EXIT"
            or self.side != "SELL"
            or self.order_type != "LIMIT"
            or self.time_in_force != "DAY"
            or self.support_trading_session != "CORE"
            or isinstance(self.attempt_index, bool)
            or not isinstance(self.attempt_index, int)
            or self.attempt_index < 0
            or isinstance(self.quantity, bool)
            or not isinstance(self.quantity, int)
            or self.quantity <= 0
            or isinstance(self.safe_exit_quantity, bool)
            or not isinstance(self.safe_exit_quantity, int)
            or self.safe_exit_quantity <= 0
            or isinstance(self.pnl_generation, bool)
            or not isinstance(self.pnl_generation, int)
            or self.pnl_generation <= 0
            or not _aware(self.trigger_bar_started_at)
            or not _aware(self.trigger_bar_ended_at)
            or self.trigger_bar_ended_at
            <= self.trigger_bar_started_at
            or not _aware(self.pricing_bar_started_at)
            or not _aware(self.pricing_bar_ended_at)
            or self.pricing_bar_ended_at
            <= self.pricing_bar_started_at
            or not _aware(self.ownership_observed_at)
            or not _aware(self.created_at)
        ):
            raise WebullProtectiveExitError(
                "EXIT_INTENT_INVALID"
            )

        try:
            limit_price = _finite(self.limit_price)
            stop_price = _finite(self.stop_price)
            target_price = _finite(self.target_price)
            bot_filled = _finite(self.bot_filled_quantity)
            bot_sold = _finite(
                self.verified_bot_sold_quantity
            )
            bot_remaining = _finite(
                self.bot_remaining_quantity
            )
            protected = _finite(self.protected_quantity)
            broker_quantity = _finite(
                self.broker_position_quantity
            )
            cumulative = _finite(
                self.cumulative_filled_quantity
            )
        except (TypeError, ValueError):
            raise WebullProtectiveExitError(
                "EXIT_INTENT_INVALID"
            ) from None

        if (
            limit_price <= 0
            or stop_price <= 0
            or target_price <= stop_price
            or bot_filled <= 0
            or bot_sold < 0
            or bot_remaining <= 0
            or protected < 0
            or broker_quantity <= 0
            or cumulative < 0
            or abs(
                bot_sold + bot_remaining - bot_filled
            )
            > 0.000001
            or cumulative > bot_sold + 0.000001
            or protected > broker_quantity
            or (
                reason == "STOP"
                and limit_price > stop_price
            )
            or (
                reason == "TARGET"
                and abs(limit_price - target_price) > 0.000001
            )
        ):
            raise WebullProtectiveExitError(
                "EXIT_INTENT_INVALID"
            )

        available = min(
            float(self.safe_exit_quantity),
            bot_remaining,
            broker_quantity - protected,
        )

        if self.quantity > available + 0.000001:
            raise WebullProtectiveExitError(
                "EXIT_QUANTITY_EXCEEDS_OWNERSHIP"
            )

        expected_parent = protective_exit_parent_key(
            bot_position_id=bot_key,
            symbol=symbol,
            trigger_reason=reason,
            trigger_bar_end=self.trigger_bar_ended_at,
        )
        expected_client = protective_exit_client_order_id(
            parent_key=expected_parent,
            attempt_index=self.attempt_index,
            cumulative_filled_quantity=cumulative,
            quantity=self.quantity,
        )

        if (
            self.parent_key != expected_parent
            or self.client_order_id != expected_client
        ):
            raise WebullProtectiveExitError(
                "EXIT_IDENTITY_INVALID"
            )

        object.__setattr__(self, "bot_position_id", bot_key)
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "trigger_reason", reason)
        object.__setattr__(
            self,
            "limit_price",
            round(limit_price, 4),
        )
        object.__setattr__(
            self,
            "stop_price",
            round(stop_price, 4),
        )
        object.__setattr__(
            self,
            "target_price",
            round(target_price, 4),
        )
        object.__setattr__(
            self,
            "trigger_bar_started_at",
            self.trigger_bar_started_at.astimezone(UTC),
        )
        object.__setattr__(
            self,
            "trigger_bar_ended_at",
            self.trigger_bar_ended_at.astimezone(UTC),
        )
        object.__setattr__(
            self,
            "pricing_bar_started_at",
            self.pricing_bar_started_at.astimezone(UTC),
        )
        object.__setattr__(
            self,
            "pricing_bar_ended_at",
            self.pricing_bar_ended_at.astimezone(UTC),
        )
        object.__setattr__(
            self,
            "ownership_observed_at",
            self.ownership_observed_at.astimezone(UTC),
        )
        object.__setattr__(
            self,
            "created_at",
            self.created_at.astimezone(UTC),
        )

    def broker_payload(self) -> dict[str, str]:
        return {
            "combo_type": "NORMAL",
            "client_order_id": self.client_order_id,
            "symbol": self.symbol,
            "instrument_type": "EQUITY",
            "market": "US",
            "order_type": "LIMIT",
            "limit_price": f"{self.limit_price:.4f}",
            "quantity": str(self.quantity),
            "support_trading_session": "CORE",
            "side": "SELL",
            "time_in_force": "DAY",
            "entrust_type": "QTY",
        }


def build_webull_protective_exit_intent(
    *,
    ownership: WebullProtectiveExitOwnership,
    trigger: ProtectiveExitTrigger,
    attempt_index: int,
    cumulative_filled_quantity: float,
    created_at: datetime,
    quantity: int | None = None,
) -> WebullProtectiveExitIntent:
    selected_quantity = (
        ownership.safe_exit_quantity
        if quantity is None
        else quantity
    )

    if (
        isinstance(selected_quantity, bool)
        or not isinstance(selected_quantity, int)
        or selected_quantity <= 0
    ):
        raise WebullProtectiveExitError(
            "EXIT_INTENT_INVALID"
        )

    try:
        cumulative = _finite(cumulative_filled_quantity)
    except (TypeError, ValueError):
        raise WebullProtectiveExitError(
            "EXIT_INTENT_INVALID"
        ) from None

    if (
        isinstance(attempt_index, bool)
        or not isinstance(attempt_index, int)
        or attempt_index < 0
        or cumulative < 0
        or not _aware(created_at)
        or not _aware(trigger.bar_started_at)
        or not _aware(trigger.bar_ended_at)
    ):
        raise WebullProtectiveExitError(
            "EXIT_INTENT_INVALID"
        )

    if selected_quantity > ownership.safe_exit_quantity:
        raise WebullProtectiveExitError(
            "EXIT_QUANTITY_EXCEEDS_OWNERSHIP"
        )

    if (
        trigger.reason not in {"STOP", "TARGET"}
        or trigger.limit_price is None
    ):
        raise WebullProtectiveExitError(
            "EXIT_INTENT_INVALID"
        )

    parent_key = protective_exit_parent_key(
        bot_position_id=ownership.bot_position_id,
        symbol=ownership.symbol,
        trigger_reason=trigger.reason,
        trigger_bar_end=trigger.bar_ended_at,
    )
    client_order_id = protective_exit_client_order_id(
        parent_key=parent_key,
        attempt_index=attempt_index,
        cumulative_filled_quantity=cumulative,
        quantity=selected_quantity,
    )

    return WebullProtectiveExitIntent(
        parent_key=parent_key,
        client_order_id=client_order_id,
        attempt_index=attempt_index,
        bot_position_id=ownership.bot_position_id,
        symbol=ownership.symbol,
        quantity=selected_quantity,
        limit_price=trigger.limit_price,
        trigger_reason=trigger.reason,
        trigger_bar_started_at=trigger.bar_started_at,
        trigger_bar_ended_at=trigger.bar_ended_at,
        pricing_bar_started_at=trigger.bar_started_at,
        pricing_bar_ended_at=trigger.bar_ended_at,
        stop_price=trigger.stop_price,
        target_price=trigger.target_price,
        bot_filled_quantity=ownership.bot_filled_quantity,
        verified_bot_sold_quantity=(
            ownership.verified_bot_sold_quantity
        ),
        bot_remaining_quantity=ownership.bot_remaining_quantity,
        protected_quantity=ownership.protected_quantity,
        broker_position_quantity=(
            ownership.broker_position_quantity
        ),
        safe_exit_quantity=ownership.safe_exit_quantity,
        ownership_observed_at=ownership.observed_at,
        pnl_generation=ownership.pnl_generation,
        cumulative_filled_quantity=cumulative,
        created_at=created_at,
    )


def build_webull_protective_exit_residual_intent(
    *,
    original_intent: WebullProtectiveExitIntent,
    ownership: WebullProtectiveExitOwnership,
    pricing_bar: CompletedBar,
    attempt_index: int,
    cumulative_filled_quantity: float,
    created_at: datetime,
    quantity: int | None = None,
) -> WebullProtectiveExitIntent:
    if (
        not isinstance(pricing_bar, CompletedBar)
        or pricing_bar.symbol != original_intent.symbol
        or ownership.bot_position_id
        != original_intent.bot_position_id
        or ownership.symbol != original_intent.symbol
    ):
        raise WebullProtectiveExitError(
            "EXIT_INTENT_INVALID"
        )
    selected_limit = (
        original_intent.target_price
        if original_intent.trigger_reason == "TARGET"
        else min(
            original_intent.stop_price,
            pricing_bar.open_price,
        )
    )
    original_trigger = ProtectiveExitTrigger(
        reason=original_intent.trigger_reason,
        limit_price=selected_limit,
        stop_price=original_intent.stop_price,
        target_price=original_intent.target_price,
        bar_started_at=original_intent.trigger_bar_started_at,
        bar_ended_at=original_intent.trigger_bar_ended_at,
    )
    prepared = build_webull_protective_exit_intent(
        ownership=ownership,
        trigger=original_trigger,
        attempt_index=attempt_index,
        cumulative_filled_quantity=cumulative_filled_quantity,
        created_at=created_at,
        quantity=quantity,
    )
    if prepared.parent_key != original_intent.parent_key:
        raise WebullProtectiveExitError(
            "EXIT_IDENTITY_INVALID"
        )
    return replace(
        prepared,
        pricing_bar_started_at=pricing_bar.started_at,
        pricing_bar_ended_at=pricing_bar.ended_at,
    )


class WebullProtectiveExitLedgerError(
    WebullProtectiveExitError
):
    """A stable durable-ledger failure."""


class WebullProtectiveExitLedgerConflictError(
    WebullProtectiveExitLedgerError
):
    """A compare-and-swap generation conflict."""


ACTIVE_ATTEMPT_STATUSES = frozenset({
    "PREPARED",
    "SUBMITTING",
    "SUBMITTED",
    "PARTIALLY_FILLED",
    "CANCEL_PENDING",
    "SUBMISSION_UNKNOWN",
    "BROKER_STATE_UNKNOWN",
    "POSITION_STATE_UNKNOWN",
    "REVIEW_REQUIRED",
})
TERMINAL_ATTEMPT_STATUSES = frozenset({
    "FILLED",
    "CANCELLED",
    "REJECTED",
})
ATTEMPT_STATUSES = (
    ACTIVE_ATTEMPT_STATUSES | TERMINAL_ATTEMPT_STATUSES
)
LEGAL_ATTEMPT_TRANSITIONS = {
    "PREPARED": frozenset({
        "SUBMITTING",
        "REJECTED",
        "REVIEW_REQUIRED",
    }),
    "SUBMITTING": frozenset({
        "SUBMITTED",
        "PARTIALLY_FILLED",
        "FILLED",
        "REJECTED",
        "SUBMISSION_UNKNOWN",
        "BROKER_STATE_UNKNOWN",
        "POSITION_STATE_UNKNOWN",
    }),
    "SUBMITTED": frozenset({
        "SUBMITTED",
        "PARTIALLY_FILLED",
        "FILLED",
        "CANCEL_PENDING",
        "CANCELLED",
        "BROKER_STATE_UNKNOWN",
        "POSITION_STATE_UNKNOWN",
        "REVIEW_REQUIRED",
    }),
    "PARTIALLY_FILLED": frozenset({
        "PARTIALLY_FILLED",
        "FILLED",
        "CANCEL_PENDING",
        "CANCELLED",
        "BROKER_STATE_UNKNOWN",
        "POSITION_STATE_UNKNOWN",
        "REVIEW_REQUIRED",
    }),
    "CANCEL_PENDING": frozenset({
        "CANCEL_PENDING",
        "CANCELLED",
        "FILLED",
        "BROKER_STATE_UNKNOWN",
        "POSITION_STATE_UNKNOWN",
        "REVIEW_REQUIRED",
    }),
    "SUBMISSION_UNKNOWN": frozenset({
        "SUBMISSION_UNKNOWN",
        "SUBMITTED",
        "PARTIALLY_FILLED",
        "FILLED",
        "BROKER_STATE_UNKNOWN",
        "POSITION_STATE_UNKNOWN",
        "REVIEW_REQUIRED",
    }),
    "BROKER_STATE_UNKNOWN": frozenset({
        "BROKER_STATE_UNKNOWN",
        "REVIEW_REQUIRED",
    }),
    "POSITION_STATE_UNKNOWN": frozenset({
        "POSITION_STATE_UNKNOWN",
        "REVIEW_REQUIRED",
    }),
    "REVIEW_REQUIRED": frozenset({"REVIEW_REQUIRED"}),
    "FILLED": frozenset({"FILLED"}),
    "CANCELLED": frozenset({"CANCELLED"}),
    "REJECTED": frozenset({"REJECTED"}),
}


@dataclass(frozen=True)
class WebullProtectiveExitAttemptRecord:
    intent: WebullProtectiveExitIntent
    status: str
    updated_at: datetime
    broker_order_id: str | None = None
    broker_status: str | None = None
    filled_quantity: float = 0.0
    average_fill_price: float | None = None
    last_reconciled_at: datetime | None = None
    last_error: str | None = None

    @property
    def client_order_id(self) -> str:
        return self.intent.client_order_id

    @property
    def attempt_index(self) -> int:
        return self.intent.attempt_index


@dataclass(frozen=True)
class WebullProtectiveExitParentRecord:
    parent_key: str
    bot_position_id: str
    symbol: str
    trigger_reason: str
    trigger_bar_started_at: datetime
    trigger_bar_ended_at: datetime
    stop_price: float
    target_price: float
    initial_bot_remaining_quantity: float
    cumulative_filled_quantity: float
    bot_remaining_quantity: float
    current_attempt_index: int
    status: str
    created_at: datetime
    updated_at: datetime
    attempts: tuple[WebullProtectiveExitAttemptRecord, ...]


@dataclass(frozen=True)
class WebullProtectiveExitWatermark:
    bot_position_id: str
    symbol: str
    last_evaluated_bar_end: datetime
    updated_at: datetime


@dataclass(frozen=True)
class WebullProtectiveExitLedgerState:
    version: int
    generation: int
    parents: tuple[WebullProtectiveExitParentRecord, ...]
    watermarks: tuple[WebullProtectiveExitWatermark, ...]


_LEDGER_VERSION = 1
_TOP_FIELDS = {"version", "generation", "parents", "watermarks"}
_PARENT_FIELDS = set(
    WebullProtectiveExitParentRecord.__dataclass_fields__
)
_ATTEMPT_FIELDS = set(
    WebullProtectiveExitAttemptRecord.__dataclass_fields__
)
_WATERMARK_FIELDS = set(
    WebullProtectiveExitWatermark.__dataclass_fields__
)
_INTENT_FIELDS = set(WebullProtectiveExitIntent.__dataclass_fields__)
_DATETIME_INTENT_FIELDS = {
    "trigger_bar_started_at",
    "trigger_bar_ended_at",
    "pricing_bar_started_at",
    "pricing_bar_ended_at",
    "ownership_observed_at",
    "created_at",
}
_REVIEW_ATTEMPT_STATUSES = {
    "BROKER_STATE_UNKNOWN",
    "POSITION_STATE_UNKNOWN",
    "REVIEW_REQUIRED",
}


def _datetime_text(value: datetime) -> str:
    if not _aware(value):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    return value.astimezone(UTC).isoformat()


def _parse_datetime(value: object) -> datetime:
    if not isinstance(value, str):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        ) from None
    if not _aware(parsed):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    return parsed.astimezone(UTC)


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    return value.strip()


def _optional_datetime(value: object) -> datetime | None:
    return None if value is None else _parse_datetime(value)


def _intent_to_data(
    intent: WebullProtectiveExitIntent,
) -> dict[str, object]:
    result: dict[str, object] = {}
    for name in _INTENT_FIELDS:
        value = getattr(intent, name)
        result[name] = (
            _datetime_text(value)
            if name in _DATETIME_INTENT_FIELDS
            else value
        )
    return result


def _intent_from_data(value: object) -> WebullProtectiveExitIntent:
    if not isinstance(value, dict) or set(value) != _INTENT_FIELDS:
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    fields = dict(value)
    for name in _DATETIME_INTENT_FIELDS:
        fields[name] = _parse_datetime(fields[name])
    try:
        return WebullProtectiveExitIntent(**fields)
    except (TypeError, ValueError, WebullProtectiveExitError):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        ) from None


def _attempt_to_data(
    attempt: WebullProtectiveExitAttemptRecord,
) -> dict[str, object]:
    return {
        "intent": _intent_to_data(attempt.intent),
        "status": attempt.status,
        "updated_at": _datetime_text(attempt.updated_at),
        "broker_order_id": attempt.broker_order_id,
        "broker_status": attempt.broker_status,
        "filled_quantity": attempt.filled_quantity,
        "average_fill_price": attempt.average_fill_price,
        "last_reconciled_at": (
            None
            if attempt.last_reconciled_at is None
            else _datetime_text(attempt.last_reconciled_at)
        ),
        "last_error": attempt.last_error,
    }


def _validate_attempt(
    attempt: WebullProtectiveExitAttemptRecord,
) -> None:
    if attempt.status not in ATTEMPT_STATUSES or not _aware(
        attempt.updated_at
    ):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    try:
        filled = _finite(attempt.filled_quantity)
        average = (
            None
            if attempt.average_fill_price is None
            else _finite(attempt.average_fill_price)
        )
    except (TypeError, ValueError):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        ) from None
    if (
        filled < 0
        or filled > attempt.intent.quantity
        or (average is not None and average <= 0)
        or (
            attempt.last_reconciled_at is not None
            and not _aware(attempt.last_reconciled_at)
        )
    ):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    _optional_text(attempt.broker_order_id)
    _optional_text(attempt.broker_status)
    _optional_text(attempt.last_error)


def _attempt_from_data(
    value: object,
) -> WebullProtectiveExitAttemptRecord:
    if not isinstance(value, dict) or set(value) != _ATTEMPT_FIELDS:
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    try:
        attempt = WebullProtectiveExitAttemptRecord(
            intent=_intent_from_data(value["intent"]),
            status=str(value["status"]),
            updated_at=_parse_datetime(value["updated_at"]),
            broker_order_id=_optional_text(
                value["broker_order_id"]
            ),
            broker_status=_optional_text(value["broker_status"]),
            filled_quantity=_finite(value["filled_quantity"]),
            average_fill_price=(
                None
                if value["average_fill_price"] is None
                else _finite(value["average_fill_price"])
            ),
            last_reconciled_at=_optional_datetime(
                value["last_reconciled_at"]
            ),
            last_error=_optional_text(value["last_error"]),
        )
    except (TypeError, ValueError):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        ) from None
    _validate_attempt(attempt)
    return attempt


def _parent_to_data(
    parent: WebullProtectiveExitParentRecord,
) -> dict[str, object]:
    return {
        "parent_key": parent.parent_key,
        "bot_position_id": parent.bot_position_id,
        "symbol": parent.symbol,
        "trigger_reason": parent.trigger_reason,
        "trigger_bar_started_at": _datetime_text(
            parent.trigger_bar_started_at
        ),
        "trigger_bar_ended_at": _datetime_text(
            parent.trigger_bar_ended_at
        ),
        "stop_price": parent.stop_price,
        "target_price": parent.target_price,
        "initial_bot_remaining_quantity": (
            parent.initial_bot_remaining_quantity
        ),
        "cumulative_filled_quantity": (
            parent.cumulative_filled_quantity
        ),
        "bot_remaining_quantity": parent.bot_remaining_quantity,
        "current_attempt_index": parent.current_attempt_index,
        "status": parent.status,
        "created_at": _datetime_text(parent.created_at),
        "updated_at": _datetime_text(parent.updated_at),
        "attempts": [
            _attempt_to_data(attempt)
            for attempt in parent.attempts
        ],
    }


def _validate_parent(
    parent: WebullProtectiveExitParentRecord,
) -> None:
    if (
        not parent.attempts
        or parent.status not in {"ACTIVE", "CLOSED", "REVIEW_REQUIRED"}
        or not _aware(parent.trigger_bar_started_at)
        or not _aware(parent.trigger_bar_ended_at)
        or not _aware(parent.created_at)
        or not _aware(parent.updated_at)
    ):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    indexes = [attempt.attempt_index for attempt in parent.attempts]
    if (
        indexes != list(range(len(indexes)))
        or parent.current_attempt_index != indexes[-1]
    ):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    first = parent.attempts[0].intent
    if (
        parent.parent_key != first.parent_key
        or parent.bot_position_id != first.bot_position_id
        or parent.symbol != first.symbol
        or parent.trigger_reason != first.trigger_reason
        or parent.trigger_bar_started_at
        != first.trigger_bar_started_at
        or parent.trigger_bar_ended_at != first.trigger_bar_ended_at
        or parent.stop_price != first.stop_price
        or parent.target_price != first.target_price
        or any(
            attempt.intent.parent_key != parent.parent_key
            or attempt.intent.bot_position_id != parent.bot_position_id
            or attempt.intent.symbol != parent.symbol
            for attempt in parent.attempts
        )
    ):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    for attempt in parent.attempts:
        _validate_attempt(attempt)
    cumulative = round(sum(
        attempt.filled_quantity for attempt in parent.attempts
    ), 6)
    expected_remaining = round(max(
        parent.initial_bot_remaining_quantity - cumulative,
        0.0,
    ), 6)
    if (
        abs(parent.cumulative_filled_quantity - cumulative) > 0.000001
        or abs(parent.bot_remaining_quantity - expected_remaining)
        > 0.000001
        or (parent.status == "CLOSED") != (expected_remaining == 0)
    ):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )


def _parent_from_data(
    value: object,
) -> WebullProtectiveExitParentRecord:
    if not isinstance(value, dict) or set(value) != _PARENT_FIELDS:
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    try:
        parent = WebullProtectiveExitParentRecord(
            parent_key=str(value["parent_key"]),
            bot_position_id=str(value["bot_position_id"]),
            symbol=str(value["symbol"]),
            trigger_reason=str(value["trigger_reason"]),
            trigger_bar_started_at=_parse_datetime(
                value["trigger_bar_started_at"]
            ),
            trigger_bar_ended_at=_parse_datetime(
                value["trigger_bar_ended_at"]
            ),
            stop_price=_finite(value["stop_price"]),
            target_price=_finite(value["target_price"]),
            initial_bot_remaining_quantity=_finite(
                value["initial_bot_remaining_quantity"]
            ),
            cumulative_filled_quantity=_finite(
                value["cumulative_filled_quantity"]
            ),
            bot_remaining_quantity=_finite(
                value["bot_remaining_quantity"]
            ),
            current_attempt_index=int(
                value["current_attempt_index"]
            ),
            status=str(value["status"]),
            created_at=_parse_datetime(value["created_at"]),
            updated_at=_parse_datetime(value["updated_at"]),
            attempts=tuple(
                _attempt_from_data(item)
                for item in value["attempts"]
            ),
        )
    except (KeyError, TypeError, ValueError):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        ) from None
    _validate_parent(parent)
    return parent


def _watermark_to_data(
    watermark: WebullProtectiveExitWatermark,
) -> dict[str, object]:
    return {
        "bot_position_id": watermark.bot_position_id,
        "symbol": watermark.symbol,
        "last_evaluated_bar_end": _datetime_text(
            watermark.last_evaluated_bar_end
        ),
        "updated_at": _datetime_text(watermark.updated_at),
    }


def _watermark_from_data(
    value: object,
) -> WebullProtectiveExitWatermark:
    if not isinstance(value, dict) or set(value) != _WATERMARK_FIELDS:
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    watermark = WebullProtectiveExitWatermark(
        bot_position_id=str(value["bot_position_id"]).strip(),
        symbol=str(value["symbol"]).strip().upper(),
        last_evaluated_bar_end=_parse_datetime(
            value["last_evaluated_bar_end"]
        ),
        updated_at=_parse_datetime(value["updated_at"]),
    )
    if not watermark.bot_position_id or not watermark.symbol:
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    return watermark


def _validate_state(
    state: WebullProtectiveExitLedgerState,
) -> None:
    if (
        state.version != _LEDGER_VERSION
        or isinstance(state.generation, bool)
        or not isinstance(state.generation, int)
        or state.generation < 0
    ):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    parent_keys: set[str] = set()
    client_ids: set[str] = set()
    active_symbols: set[str] = set()
    for parent in state.parents:
        _validate_parent(parent)
        if parent.parent_key in parent_keys:
            raise WebullProtectiveExitLedgerError(
                "EXIT_LEDGER_CORRUPT"
            )
        parent_keys.add(parent.parent_key)
        if parent.status != "CLOSED":
            if parent.symbol in active_symbols:
                raise WebullProtectiveExitLedgerError(
                    "EXIT_LEDGER_CORRUPT"
                )
            active_symbols.add(parent.symbol)
        for attempt in parent.attempts:
            if attempt.client_order_id in client_ids:
                raise WebullProtectiveExitLedgerError(
                    "EXIT_LEDGER_CORRUPT"
                )
            client_ids.add(attempt.client_order_id)
    watermark_keys: set[str] = set()
    for watermark in state.watermarks:
        key = watermark.bot_position_id
        if key in watermark_keys:
            raise WebullProtectiveExitLedgerError(
                "EXIT_LEDGER_CORRUPT"
            )
        watermark_keys.add(key)


def _state_to_data(
    state: WebullProtectiveExitLedgerState,
) -> dict[str, object]:
    _validate_state(state)
    return {
        "version": state.version,
        "generation": state.generation,
        "parents": [
            _parent_to_data(parent) for parent in state.parents
        ],
        "watermarks": [
            _watermark_to_data(watermark)
            for watermark in state.watermarks
        ],
    }


def _state_from_data(value: object) -> WebullProtectiveExitLedgerState:
    if not isinstance(value, dict) or set(value) != _TOP_FIELDS:
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        )
    try:
        state = WebullProtectiveExitLedgerState(
            version=value["version"],
            generation=value["generation"],
            parents=tuple(
                _parent_from_data(item)
                for item in value["parents"]
            ),
            watermarks=tuple(
                _watermark_from_data(item)
                for item in value["watermarks"]
            ),
        )
    except (KeyError, TypeError):
        raise WebullProtectiveExitLedgerError(
            "EXIT_LEDGER_CORRUPT"
        ) from None
    _validate_state(state)
    return state


class WebullProtectiveExitLedger:
    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.path = Path(path)
        self.lock_path = self.path.with_name(
            self.path.name + ".lock"
        )
        self._clock = clock or (lambda: datetime.now(UTC))

    def _now(self) -> datetime:
        value = self._clock()
        if not _aware(value):
            raise WebullProtectiveExitLedgerError(
                "EXIT_LEDGER_CLOCK_INVALID"
            )
        return value.astimezone(UTC)

    @contextmanager
    def _lock(self, *, exclusive: bool) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(
            self.lock_path,
            os.O_CREAT | os.O_RDWR,
            0o600,
        )
        os.chmod(self.lock_path, 0o600)
        try:
            flock(descriptor, LOCK_EX if exclusive else LOCK_SH)
            yield
        finally:
            flock(descriptor, LOCK_UN)
            os.close(descriptor)

    @staticmethod
    def _empty() -> WebullProtectiveExitLedgerState:
        return WebullProtectiveExitLedgerState(
            version=_LEDGER_VERSION,
            generation=0,
            parents=(),
            watermarks=(),
        )

    def _read_unlocked(self) -> WebullProtectiveExitLedgerState:
        if not self.path.exists():
            return self._empty()
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            raise WebullProtectiveExitLedgerError(
                "EXIT_LEDGER_CORRUPT"
            ) from None
        return _state_from_data(value)

    def load(self) -> WebullProtectiveExitLedgerState:
        with self._lock(exclusive=False):
            return self._read_unlocked()

    def _write_unlocked(
        self,
        state: WebullProtectiveExitLedgerState,
    ) -> None:
        data = _state_to_data(state)
        temporary = self.path.with_name(self.path.name + ".tmp")
        encoded = json.dumps(
            data,
            sort_keys=True,
            separators=(",", ":"),
        )
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                os.chmod(temporary, 0o600)
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            raise WebullProtectiveExitLedgerError(
                "EXIT_LEDGER_WRITE_FAILED"
            ) from None

    @staticmethod
    def _require_generation(
        state: WebullProtectiveExitLedgerState,
        expected_generation: int,
    ) -> None:
        if state.generation != expected_generation:
            raise WebullProtectiveExitLedgerConflictError(
                "EXIT_LEDGER_CONFLICT"
            )

    def compare_and_swap(
        self,
        *,
        expected_generation: int,
        state: WebullProtectiveExitLedgerState,
    ) -> WebullProtectiveExitLedgerState:
        with self._lock(exclusive=True):
            current = self._read_unlocked()
            self._require_generation(current, expected_generation)
            candidate = WebullProtectiveExitLedgerState(
                version=_LEDGER_VERSION,
                generation=current.generation + 1,
                parents=state.parents,
                watermarks=state.watermarks,
            )
            _validate_state(candidate)
            self._write_unlocked(candidate)
            return candidate

    def create_parent_and_attempt(
        self,
        intent: WebullProtectiveExitIntent,
        *,
        expected_generation: int,
    ) -> tuple[
        WebullProtectiveExitParentRecord,
        WebullProtectiveExitAttemptRecord,
    ]:
        with self._lock(exclusive=True):
            state = self._read_unlocked()
            self._require_generation(state, expected_generation)
            if any(
                parent.parent_key == intent.parent_key
                for parent in state.parents
            ):
                raise WebullProtectiveExitLedgerError(
                    "DUPLICATE_EXIT_PARENT"
                )
            if any(
                parent.symbol == intent.symbol
                and parent.status != "CLOSED"
                for parent in state.parents
            ):
                raise WebullProtectiveExitLedgerError(
                    "ACTIVE_SELL_ALREADY_EXISTS"
                )
            now = self._now()
            attempt = WebullProtectiveExitAttemptRecord(
                intent=intent,
                status="PREPARED",
                updated_at=now,
            )
            parent = WebullProtectiveExitParentRecord(
                parent_key=intent.parent_key,
                bot_position_id=intent.bot_position_id,
                symbol=intent.symbol,
                trigger_reason=intent.trigger_reason,
                trigger_bar_started_at=(
                    intent.trigger_bar_started_at
                ),
                trigger_bar_ended_at=intent.trigger_bar_ended_at,
                stop_price=intent.stop_price,
                target_price=intent.target_price,
                initial_bot_remaining_quantity=(
                    intent.bot_remaining_quantity
                ),
                cumulative_filled_quantity=0.0,
                bot_remaining_quantity=(
                    intent.bot_remaining_quantity
                ),
                current_attempt_index=0,
                status="ACTIVE",
                created_at=now,
                updated_at=now,
                attempts=(attempt,),
            )
            next_state = WebullProtectiveExitLedgerState(
                version=_LEDGER_VERSION,
                generation=state.generation + 1,
                parents=(*state.parents, parent),
                watermarks=state.watermarks,
            )
            self._write_unlocked(next_state)
            return parent, attempt

    def record_no_exit_bar(
        self,
        *,
        bot_position_id: str,
        symbol: str,
        bar_ended_at: datetime,
        expected_generation: int,
    ) -> WebullProtectiveExitWatermark:
        key = str(bot_position_id).strip()
        ticker = str(symbol).strip().upper()
        if not key or not ticker or not _aware(bar_ended_at):
            raise WebullProtectiveExitLedgerError(
                "EXIT_LEDGER_CORRUPT"
            )
        with self._lock(exclusive=True):
            state = self._read_unlocked()
            self._require_generation(state, expected_generation)
            existing = next(
                (
                    item
                    for item in state.watermarks
                    if item.bot_position_id == key
                ),
                None,
            )
            ended_at = bar_ended_at.astimezone(UTC)
            if (
                existing is not None
                and ended_at <= existing.last_evaluated_bar_end
            ):
                raise WebullProtectiveExitLedgerError(
                    "EXIT_BAR_ALREADY_APPLIED"
                )
            watermark = WebullProtectiveExitWatermark(
                bot_position_id=key,
                symbol=ticker,
                last_evaluated_bar_end=ended_at,
                updated_at=self._now(),
            )
            watermarks = tuple(
                item
                for item in state.watermarks
                if item.bot_position_id != key
            ) + (watermark,)
            next_state = WebullProtectiveExitLedgerState(
                version=_LEDGER_VERSION,
                generation=state.generation + 1,
                parents=state.parents,
                watermarks=watermarks,
            )
            self._write_unlocked(next_state)
            return watermark

    def add_residual_attempt(
        self,
        intent: WebullProtectiveExitIntent,
        *,
        expected_generation: int,
    ) -> WebullProtectiveExitAttemptRecord:
        with self._lock(exclusive=True):
            state = self._read_unlocked()
            self._require_generation(state, expected_generation)
            matches = [
                (index, parent)
                for index, parent in enumerate(state.parents)
                if parent.parent_key == intent.parent_key
            ]
            if len(matches) != 1:
                raise WebullProtectiveExitLedgerError(
                    "EXIT_PARENT_NOT_FOUND"
                )
            parent_index, parent = matches[0]
            latest = parent.attempts[-1]
            if (
                parent.status != "ACTIVE"
                or latest.status != "CANCELLED"
                or parent.bot_remaining_quantity <= 0
                or intent.bot_position_id != parent.bot_position_id
                or intent.symbol != parent.symbol
                or intent.trigger_reason != parent.trigger_reason
                or intent.trigger_bar_started_at
                != parent.trigger_bar_started_at
                or intent.trigger_bar_ended_at
                != parent.trigger_bar_ended_at
                or intent.attempt_index
                != parent.current_attempt_index + 1
                or abs(
                    intent.cumulative_filled_quantity
                    - parent.cumulative_filled_quantity
                )
                > 0.000001
                or intent.quantity > parent.bot_remaining_quantity
                or abs(
                    intent.bot_filled_quantity
                    - parent.attempts[0].intent.bot_filled_quantity
                )
                > 0.000001
                or abs(
                    intent.verified_bot_sold_quantity
                    - (
                        parent.attempts[0].intent
                        .verified_bot_sold_quantity
                        + parent.cumulative_filled_quantity
                    )
                )
                > 0.000001
                or abs(
                    intent.bot_remaining_quantity
                    - parent.bot_remaining_quantity
                )
                > 0.000001
                or abs(
                    intent.protected_quantity
                    - parent.attempts[0].intent.protected_quantity
                )
                > 0.000001
                or abs(
                    intent.broker_position_quantity
                    - (
                        parent.attempts[0].intent
                        .broker_position_quantity
                        - parent.cumulative_filled_quantity
                    )
                )
                > 0.000001
                or any(
                    attempt.client_order_id
                    == intent.client_order_id
                    for existing_parent in state.parents
                    for attempt in existing_parent.attempts
                )
            ):
                raise WebullProtectiveExitLedgerError(
                    "EXIT_RESIDUAL_INVALID"
                )
            now = self._now()
            attempt = WebullProtectiveExitAttemptRecord(
                intent=intent,
                status="PREPARED",
                updated_at=now,
            )
            updated_parent = WebullProtectiveExitParentRecord(
                parent_key=parent.parent_key,
                bot_position_id=parent.bot_position_id,
                symbol=parent.symbol,
                trigger_reason=parent.trigger_reason,
                trigger_bar_started_at=(
                    parent.trigger_bar_started_at
                ),
                trigger_bar_ended_at=parent.trigger_bar_ended_at,
                stop_price=parent.stop_price,
                target_price=parent.target_price,
                initial_bot_remaining_quantity=(
                    parent.initial_bot_remaining_quantity
                ),
                cumulative_filled_quantity=(
                    parent.cumulative_filled_quantity
                ),
                bot_remaining_quantity=parent.bot_remaining_quantity,
                current_attempt_index=intent.attempt_index,
                status="ACTIVE",
                created_at=parent.created_at,
                updated_at=now,
                attempts=(*parent.attempts, attempt),
            )
            parents = list(state.parents)
            parents[parent_index] = updated_parent
            next_state = WebullProtectiveExitLedgerState(
                version=_LEDGER_VERSION,
                generation=state.generation + 1,
                parents=tuple(parents),
                watermarks=state.watermarks,
            )
            self._write_unlocked(next_state)
            return attempt

    def transition_attempt(
        self,
        *,
        client_order_id: str,
        expected_status: str,
        resulting_status: str,
        broker_order_id: str | None = None,
        broker_status: str | None = None,
        filled_quantity: float | None = None,
        average_fill_price: float | None = None,
        last_reconciled_at: datetime | None = None,
        last_error: str | None = None,
    ) -> WebullProtectiveExitAttemptRecord:
        key = str(client_order_id).strip()
        with self._lock(exclusive=True):
            state = self._read_unlocked()
            found_parent_index = -1
            found_attempt_index = -1
            for parent_index, parent in enumerate(state.parents):
                for attempt_index, attempt in enumerate(parent.attempts):
                    if attempt.client_order_id == key:
                        found_parent_index = parent_index
                        found_attempt_index = attempt_index
            if found_parent_index < 0:
                raise WebullProtectiveExitLedgerError(
                    "EXIT_ATTEMPT_NOT_FOUND"
                )
            parent = state.parents[found_parent_index]
            attempt = parent.attempts[found_attempt_index]
            if attempt.status != expected_status:
                raise WebullProtectiveExitLedgerConflictError(
                    "EXIT_LEDGER_CONFLICT"
                )
            if resulting_status not in LEGAL_ATTEMPT_TRANSITIONS.get(
                attempt.status,
                frozenset(),
            ):
                raise WebullProtectiveExitLedgerError(
                    "EXIT_ATTEMPT_TRANSITION_INVALID"
                )
            next_broker_id = (
                attempt.broker_order_id
                if broker_order_id is None
                else str(broker_order_id).strip()
            )
            if (
                attempt.broker_order_id is not None
                and broker_order_id is not None
                and next_broker_id != attempt.broker_order_id
            ):
                raise WebullProtectiveExitLedgerError(
                    "EXIT_BROKER_IDENTITY_CHANGED"
                )
            try:
                next_filled = (
                    attempt.filled_quantity
                    if filled_quantity is None
                    else _finite(filled_quantity)
                )
            except (TypeError, ValueError):
                raise WebullProtectiveExitLedgerError(
                    "EXIT_FILLED_QUANTITY_INVALID"
                ) from None
            if (
                next_filled < attempt.filled_quantity
                or next_filled > attempt.intent.quantity
            ):
                raise WebullProtectiveExitLedgerError(
                    "EXIT_FILLED_QUANTITY_INVALID"
                )
            try:
                next_average = (
                    attempt.average_fill_price
                    if average_fill_price is None
                    else _finite(average_fill_price)
                )
            except (TypeError, ValueError):
                raise WebullProtectiveExitLedgerError(
                    "EXIT_LEDGER_CORRUPT"
                ) from None
            now = self._now()
            updated_attempt = WebullProtectiveExitAttemptRecord(
                intent=attempt.intent,
                status=resulting_status,
                updated_at=now,
                broker_order_id=(next_broker_id or None),
                broker_status=(
                    attempt.broker_status
                    if broker_status is None
                    else str(broker_status).strip() or None
                ),
                filled_quantity=round(next_filled, 6),
                average_fill_price=(
                    None
                    if next_average is None
                    else round(next_average, 6)
                ),
                last_reconciled_at=(
                    attempt.last_reconciled_at
                    if last_reconciled_at is None
                    else (
                        last_reconciled_at.astimezone(UTC)
                        if _aware(last_reconciled_at)
                        else None
                    )
                ),
                last_error=(
                    attempt.last_error
                    if last_error is None
                    else str(last_error).strip() or None
                ),
            )
            if (
                last_reconciled_at is not None
                and not _aware(last_reconciled_at)
            ):
                raise WebullProtectiveExitLedgerError(
                    "EXIT_LEDGER_CORRUPT"
                )
            _validate_attempt(updated_attempt)
            attempts = list(parent.attempts)
            attempts[found_attempt_index] = updated_attempt
            cumulative = round(sum(
                item.filled_quantity for item in attempts
            ), 6)
            remaining = round(max(
                parent.initial_bot_remaining_quantity - cumulative,
                0.0,
            ), 6)
            if remaining == 0:
                parent_status = "CLOSED"
            elif resulting_status in _REVIEW_ATTEMPT_STATUSES:
                parent_status = "REVIEW_REQUIRED"
            else:
                parent_status = "ACTIVE"
            updated_parent = WebullProtectiveExitParentRecord(
                parent_key=parent.parent_key,
                bot_position_id=parent.bot_position_id,
                symbol=parent.symbol,
                trigger_reason=parent.trigger_reason,
                trigger_bar_started_at=(
                    parent.trigger_bar_started_at
                ),
                trigger_bar_ended_at=parent.trigger_bar_ended_at,
                stop_price=parent.stop_price,
                target_price=parent.target_price,
                initial_bot_remaining_quantity=(
                    parent.initial_bot_remaining_quantity
                ),
                cumulative_filled_quantity=cumulative,
                bot_remaining_quantity=remaining,
                current_attempt_index=parent.current_attempt_index,
                status=parent_status,
                created_at=parent.created_at,
                updated_at=now,
                attempts=tuple(attempts),
            )
            parents = list(state.parents)
            parents[found_parent_index] = updated_parent
            next_state = WebullProtectiveExitLedgerState(
                version=_LEDGER_VERSION,
                generation=state.generation + 1,
                parents=tuple(parents),
                watermarks=state.watermarks,
            )
            self._write_unlocked(next_state)
            return updated_attempt
