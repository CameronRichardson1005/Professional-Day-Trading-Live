from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Callable, Mapping, Protocol

from .webull_account_parser import ParsedWebullPosition
from .webull_protective_exit import WebullProtectiveExitIntent


class WebullProtectiveExitBrokerError(RuntimeError):
    def __init__(
        self,
        code: str,
        *,
        ambiguous: bool = False,
    ) -> None:
        super().__init__(code)
        self.ambiguous = bool(ambiguous)


@dataclass(frozen=True)
class WebullProtectiveBrokerOrderState:
    client_order_id: str
    broker_order_id: str
    symbol: str
    side: str
    quantity: int
    limit_price: float
    filled_quantity: float
    average_fill_price: float | None
    status: str


@dataclass(frozen=True)
class WebullProtectiveBrokerSnapshot:
    observed_at: datetime
    positions: tuple[ParsedWebullPosition, ...]
    open_orders: tuple[WebullProtectiveBrokerOrderState, ...]
    orders_by_client_id: Mapping[
        str,
        WebullProtectiveBrokerOrderState,
    ]


class WebullProtectiveExitSandboxBroker(Protocol):
    execution_mode: str
    management_enabled: bool

    def snapshot(self) -> WebullProtectiveBrokerSnapshot:
        ...

    def place(
        self,
        intent: WebullProtectiveExitIntent,
    ) -> WebullProtectiveBrokerOrderState:
        ...

    def lookup(
        self,
        client_order_id: str,
    ) -> WebullProtectiveBrokerOrderState | None:
        ...


_OPEN_STATUSES = frozenset({
    "SUBMITTED",
    "PARTIALLY_FILLED",
    "CANCEL_PENDING",
})
_TERMINAL_STATUSES = frozenset({
    "FILLED",
    "CANCELLED",
    "EXPIRED",
    "REJECTED",
})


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


class InMemoryWebullProtectiveExitSandboxBroker:
    """Deterministic sandbox broker for readiness and tests."""

    def __init__(
        self,
        *,
        execution_mode: str,
        management_enabled: bool,
        clock: Callable[[], datetime],
    ) -> None:
        mode = str(execution_mode).strip().upper()
        if mode != "SANDBOX":
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_MODE_REQUIRED"
            )
        self.execution_mode = mode
        self.management_enabled = bool(management_enabled)
        self._clock = clock
        self._positions: dict[str, float] = {}
        self._orders: dict[
            str,
            WebullProtectiveBrokerOrderState,
        ] = {}
        self._place_calls: list[WebullProtectiveExitIntent] = []

    @property
    def place_calls(self) -> tuple[WebullProtectiveExitIntent, ...]:
        return tuple(self._place_calls)

    def _now(self) -> datetime:
        value = self._clock()
        if not _aware(value):
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_CLOCK_INVALID"
            )
        return value.astimezone(UTC)

    def seed_position(
        self,
        *,
        symbol: str,
        quantity: float,
    ) -> None:
        ticker = str(symbol).strip().upper()
        try:
            held = _finite(quantity)
        except (TypeError, ValueError):
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_POSITION_INVALID"
            ) from None
        if not ticker or held < 0:
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_POSITION_INVALID"
            )
        self._positions[ticker] = held

    def snapshot(self) -> WebullProtectiveBrokerSnapshot:
        positions = tuple(
            ParsedWebullPosition(
                symbol=symbol,
                quantity=round(quantity, 6),
                market_price=1.0,
                market_value=round(quantity, 2),
            )
            for symbol, quantity in sorted(self._positions.items())
            if quantity > 0
        )
        open_orders = tuple(
            order
            for _, order in sorted(self._orders.items())
            if order.status in _OPEN_STATUSES
        )
        return WebullProtectiveBrokerSnapshot(
            observed_at=self._now(),
            positions=positions,
            open_orders=open_orders,
            orders_by_client_id=MappingProxyType(
                dict(self._orders)
            ),
        )

    def place(
        self,
        intent: WebullProtectiveExitIntent,
    ) -> WebullProtectiveBrokerOrderState:
        if not self.management_enabled:
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_EXIT_MANAGEMENT_DISABLED"
            )
        if not isinstance(intent, WebullProtectiveExitIntent):
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_INTENT_INVALID"
            )
        if intent.client_order_id in self._orders:
            raise WebullProtectiveExitBrokerError(
                "DUPLICATE_SANDBOX_ORDER"
            )
        if any(
            order.symbol == intent.symbol
            and order.side == "SELL"
            and order.status in _OPEN_STATUSES
            for order in self._orders.values()
        ):
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_ACTIVE_SELL_EXISTS"
            )
        held = self._positions.get(intent.symbol, 0.0)
        if intent.side != "SELL" or intent.quantity > held:
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_REDUCE_ONLY_VIOLATION"
            )
        state = WebullProtectiveBrokerOrderState(
            client_order_id=intent.client_order_id,
            broker_order_id=(
                f"sandbox-{intent.client_order_id}"
            ),
            symbol=intent.symbol,
            side="SELL",
            quantity=intent.quantity,
            limit_price=intent.limit_price,
            filled_quantity=0.0,
            average_fill_price=None,
            status="SUBMITTED",
        )
        self._orders[intent.client_order_id] = state
        self._place_calls.append(intent)
        return state

    def lookup(
        self,
        client_order_id: str,
    ) -> WebullProtectiveBrokerOrderState | None:
        return self._orders.get(str(client_order_id).strip())

    def simulate_fill(
        self,
        *,
        client_order_id: str,
        cumulative_filled_quantity: float,
        average_fill_price: float,
    ) -> WebullProtectiveBrokerOrderState:
        key = str(client_order_id).strip()
        current = self._orders.get(key)
        if current is None:
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_ORDER_NOT_FOUND"
            )
        if current.status in _TERMINAL_STATUSES:
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_ORDER_TERMINAL"
            )
        try:
            filled = _finite(cumulative_filled_quantity)
            average = _finite(average_fill_price)
        except (TypeError, ValueError):
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_FILL_INVALID"
            ) from None
        if (
            filled <= current.filled_quantity
            or filled > current.quantity
            or average <= 0
        ):
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_FILL_INVALID"
            )
        delta = filled - current.filled_quantity
        held = self._positions.get(current.symbol, 0.0)
        if delta > held:
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_REDUCE_ONLY_VIOLATION"
            )
        remaining_position = round(held - delta, 6)
        self._positions[current.symbol] = remaining_position
        status = (
            "FILLED"
            if filled == current.quantity
            else "PARTIALLY_FILLED"
        )
        updated = replace(
            current,
            status=status,
            filled_quantity=round(filled, 6),
            average_fill_price=round(average, 6),
        )
        self._orders[key] = updated
        return updated

    def _terminal_order(
        self,
        *,
        client_order_id: str,
        status: str,
    ) -> WebullProtectiveBrokerOrderState:
        key = str(client_order_id).strip()
        current = self._orders.get(key)
        if current is None:
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_ORDER_NOT_FOUND"
            )
        if current.status in _TERMINAL_STATUSES:
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_ORDER_TERMINAL"
            )
        updated = replace(current, status=status)
        self._orders[key] = updated
        return updated

    def simulate_cancel(
        self,
        *,
        client_order_id: str,
    ) -> WebullProtectiveBrokerOrderState:
        return self._terminal_order(
            client_order_id=client_order_id,
            status="CANCELLED",
        )

    def simulate_expire(
        self,
        *,
        client_order_id: str,
    ) -> WebullProtectiveBrokerOrderState:
        return self._terminal_order(
            client_order_id=client_order_id,
            status="EXPIRED",
        )
