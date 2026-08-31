from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import UTC, datetime

from .webull_protective_exit_ownership import (
    WebullProtectiveExitOwnership,
)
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
            or bot_sold + bot_remaining > bot_filled + 0.000001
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
