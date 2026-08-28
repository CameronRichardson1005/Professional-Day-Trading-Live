from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from math import isfinite
from typing import Callable

from webull.trade.trade_client import TradeClient

from .config import WEBULL_APP_KEY, WEBULL_APP_SECRET
from .webull_account_parser import (
    WebullResponseError,
    parse_account_list,
    parse_positions,
)
from .webull_sdk_security import build_secure_webull_api_client


ALLOWED_STATUSES = {
    "PENDING",
    "SUBMITTED",
    "PARTIAL_FILLED",
    "FILLED",
    "CANCELLED",
    "FAILED",
}
_BROKER_IDENTIFIER_PATTERN = re.compile(r"[A-Za-z0-9._:/@+\-]+")
_BROKER_SYMBOL_PATTERN = re.compile(r"[A-Za-z0-9.\-]+")
_BROKER_ENUM_PATTERN = re.compile(r"[A-Za-z_]+")


class WebullPnlBrokerError(RuntimeError):
    """A stable, non-sensitive code for failed broker acquisition."""


@dataclass(frozen=True)
class WebullPnlOrderSnapshot:
    order_key: str
    client_order_id: str
    broker_order_id: str
    symbol: str
    side: str
    broker_status: str
    total_quantity: float
    limit_price: float | None
    filled_quantity: float
    filled_price: float | None
    filled_at: datetime | None


@dataclass(frozen=True)
class WebullPnlPositionSnapshot:
    symbol: str
    quantity: float
    market_price: float
    market_value: float


@dataclass(frozen=True)
class WebullPnlBrokerSnapshot:
    orders: tuple[WebullPnlOrderSnapshot, ...]
    positions: tuple[WebullPnlPositionSnapshot, ...]
    observed_at: datetime
    history_start_date: str
    history_end_date: str


@dataclass(frozen=True)
class _ParsedPnlOrder:
    order_key: str
    snapshot: WebullPnlOrderSnapshot | None
    identity: tuple[object, ...]


def _is_missing(value: object) -> bool:
    return value is None or (
        isinstance(value, str)
        and value == ""
    )


def _required_text(
    value: object,
    code: str,
    *,
    pattern: re.Pattern[str] = _BROKER_IDENTIFIER_PATTERN,
    max_length: int = 128,
) -> str:
    if not isinstance(value, str) or _is_missing(value):
        raise WebullPnlBrokerError(code)

    text = value.strip()
    if (
        not text
        or len(text) > max_length
        or pattern.fullmatch(text) is None
    ):
        raise WebullPnlBrokerError(code)

    return text


def _finite_number(value: object) -> float:
    if isinstance(value, bool):
        raise WebullPnlBrokerError("PNL_HISTORY_NUMBER_INVALID")

    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise WebullPnlBrokerError(
            "PNL_HISTORY_NUMBER_INVALID"
        ) from error

    if not isfinite(result):
        raise WebullPnlBrokerError("PNL_HISTORY_NUMBER_INVALID")

    return result


def _optional_limit_price(order: dict[str, object]) -> float | None:
    value = order.get("limit_price")
    if _is_missing(value):
        return None

    price = _finite_number(value)
    if price < 0:
        raise WebullPnlBrokerError("PNL_HISTORY_NUMBER_INVALID")

    return price


def _filled_at(value: object) -> datetime:
    milliseconds = _finite_number(value)
    try:
        return datetime.fromtimestamp(milliseconds / 1000.0, tz=UTC)
    except (OverflowError, OSError, ValueError) as error:
        raise WebullPnlBrokerError("PNL_HISTORY_NUMBER_INVALID") from error


def _parse_order(
    group: object,
) -> _ParsedPnlOrder:
    if not isinstance(group, dict):
        raise WebullPnlBrokerError("PNL_HISTORY_GROUP_INVALID")

    client_order_id = _required_text(
        group.get("client_order_id"),
        "PNL_HISTORY_CLIENT_ID_MISSING",
    )
    nested_orders = group.get("orders")
    if not isinstance(nested_orders, list) or len(nested_orders) != 1:
        raise WebullPnlBrokerError("PNL_HISTORY_ORDER_COUNT_INVALID")

    order = nested_orders[0]
    if not isinstance(order, dict):
        raise WebullPnlBrokerError("PNL_HISTORY_GROUP_INVALID")

    nested_client_order_id = _required_text(
        order.get("client_order_id"),
        "PNL_HISTORY_CLIENT_ID_MISSING",
    )
    if nested_client_order_id != client_order_id:
        raise WebullPnlBrokerError("PNL_HISTORY_CLIENT_ID_CONFLICT")

    broker_order_id = _required_text(
        order.get("order_id"),
        "PNL_HISTORY_ORDER_ID_MISSING",
    )
    symbol = _required_text(
        order.get("symbol"),
        "PNL_HISTORY_SYMBOL_MISSING",
        pattern=_BROKER_SYMBOL_PATTERN,
        max_length=32,
    ).upper()
    side = _required_text(
        order.get("side"),
        "PNL_HISTORY_SIDE_UNSUPPORTED",
        pattern=_BROKER_ENUM_PATTERN,
        max_length=32,
    ).upper()
    if side not in {"BUY", "SELL"}:
        raise WebullPnlBrokerError("PNL_HISTORY_SIDE_UNSUPPORTED")

    status = _required_text(
        order.get("status"),
        "PNL_HISTORY_STATUS_UNSUPPORTED",
        pattern=_BROKER_ENUM_PATTERN,
        max_length=32,
    ).upper()
    if status not in ALLOWED_STATUSES:
        raise WebullPnlBrokerError("PNL_HISTORY_STATUS_UNSUPPORTED")

    instrument_type = _required_text(
        order.get("instrument_type"),
        "PNL_HISTORY_INSTRUMENT_UNSUPPORTED",
        pattern=_BROKER_ENUM_PATTERN,
        max_length=32,
    ).upper()
    if instrument_type not in {"EQUITY", "STOCK"}:
        raise WebullPnlBrokerError("PNL_HISTORY_INSTRUMENT_UNSUPPORTED")

    total_quantity = _finite_number(order.get("total_quantity"))
    filled_quantity = _finite_number(order.get("filled_quantity"))
    if total_quantity <= 0 or filled_quantity < 0 or filled_quantity > total_quantity:
        raise WebullPnlBrokerError("PNL_HISTORY_QUANTITY_CONFLICT")

    limit_price = _optional_limit_price(order)
    order_key = f"{client_order_id}:{broker_order_id}"
    identity = (
        client_order_id,
        broker_order_id,
        symbol,
        side,
        status,
        instrument_type,
        total_quantity,
        limit_price,
        filled_quantity,
    )
    if filled_quantity == 0:
        return _ParsedPnlOrder(
            order_key=order_key,
            snapshot=None,
            identity=identity,
        )

    filled_price_value = order.get("filled_price")
    filled_time_value = order.get("filled_time")
    if (
        _is_missing(filled_price_value)
        or _is_missing(filled_time_value)
    ):
        raise WebullPnlBrokerError("PNL_HISTORY_FILL_INCOMPLETE")

    filled_price = _finite_number(filled_price_value)
    if filled_price <= 0:
        raise WebullPnlBrokerError("PNL_HISTORY_FILL_INCOMPLETE")
    filled_at = _filled_at(filled_time_value)

    return _ParsedPnlOrder(
        order_key=order_key,
        snapshot=WebullPnlOrderSnapshot(
            order_key=order_key,
            client_order_id=client_order_id,
            broker_order_id=broker_order_id,
            symbol=symbol,
            side=side,
            broker_status=status,
            total_quantity=total_quantity,
            limit_price=limit_price,
            filled_quantity=filled_quantity,
            filled_price=filled_price,
            filled_at=filled_at,
        ),
        identity=identity + (filled_price, filled_at),
    )


def parse_webull_pnl_orders(
    payload: object,
) -> tuple[WebullPnlOrderSnapshot, ...]:
    """Fail closed and return only normalized cumulative fills."""
    if not isinstance(payload, list):
        raise WebullPnlBrokerError("PNL_HISTORY_PAYLOAD_INVALID")

    by_order_key: dict[str, _ParsedPnlOrder] = {}
    for group in payload:
        order = _parse_order(group)
        if (
            order.order_key in by_order_key
            and by_order_key[order.order_key].identity != order.identity
        ):
            raise WebullPnlBrokerError("PNL_HISTORY_IDENTITY_CONFLICT")
        by_order_key[order.order_key] = order

    orders = [
        order.snapshot
        for order in by_order_key.values()
        if order.snapshot is not None
    ]
    return tuple(
        sorted(
            orders,
            key=lambda order: (
                order.filled_at
                or datetime.min.replace(tzinfo=UTC),
                order.order_key,
            ),
        )
    )


class WebullPnlBrokerReader:
    """Strictly read-only source for Webull P&L acquisition data."""

    def __init__(
        self,
        *,
        trade_client: object | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        page_size: int = 100,
        max_pages: int = 1000,
    ) -> None:
        if not callable(clock):
            raise WebullPnlBrokerError("PNL_BROKER_CLOCK_INVALID")
        if (
            isinstance(page_size, bool)
            or not isinstance(page_size, int)
            or not 1 <= page_size <= 100
        ):
            raise WebullPnlBrokerError("PNL_HISTORY_PAGE_SIZE_INVALID")
        if (
            isinstance(max_pages, bool)
            or not isinstance(max_pages, int)
            or max_pages <= 0
        ):
            raise WebullPnlBrokerError("PNL_HISTORY_MAX_PAGES_INVALID")

        self._trade_client = trade_client or self._build_trade_client()
        self._clock = clock
        self._page_size = page_size
        self._max_pages = max_pages

    @staticmethod
    def _build_trade_client() -> object:
        if not WEBULL_APP_KEY or not WEBULL_APP_SECRET:
            raise WebullPnlBrokerError("PNL_BROKER_CREDENTIALS_MISSING")

        api_client = build_secure_webull_api_client(
            WEBULL_APP_KEY,
            WEBULL_APP_SECRET,
        )
        return TradeClient(api_client)

    @staticmethod
    def _response_payload(response: object, *, code: str) -> object:
        if getattr(response, "status_code", None) != 200:
            raise WebullPnlBrokerError(code)

        try:
            return response.json()
        except Exception as error:
            raise WebullPnlBrokerError(code) from error

    @staticmethod
    def _validated_date_range(start_date: str, end_date: str) -> tuple[date, date]:
        if not isinstance(start_date, str) or not isinstance(end_date, str):
            raise WebullPnlBrokerError("PNL_HISTORY_DATE_RANGE_INVALID")

        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
        except ValueError as error:
            raise WebullPnlBrokerError(
                "PNL_HISTORY_DATE_RANGE_INVALID"
            ) from error

        if end <= start:
            raise WebullPnlBrokerError("PNL_HISTORY_DATE_RANGE_INVALID")

        return start, end

    def _single_account_id(self) -> str:
        try:
            response = self._trade_client.account_v2.get_account_list()
        except Exception as error:
            raise WebullPnlBrokerError("PNL_ACCOUNT_REQUEST_FAILED") from error

        payload = self._response_payload(
            response,
            code="PNL_ACCOUNT_RESPONSE_INVALID",
        )
        try:
            return parse_account_list(payload).account_id
        except WebullResponseError as error:
            raise WebullPnlBrokerError("PNL_ACCOUNT_INVALID") from error

    @staticmethod
    def _page_cursor(page: list[object]) -> str:
        final_group = page[-1]
        if not isinstance(final_group, dict):
            raise WebullPnlBrokerError("PNL_HISTORY_GROUP_INVALID")
        return _required_text(
            final_group.get("client_order_id"),
            "PNL_HISTORY_CLIENT_ID_MISSING",
        )

    @staticmethod
    def _page_client_order_ids(page: list[object]) -> tuple[str, ...]:
        identifiers = []
        for group in page:
            if not isinstance(group, dict):
                raise WebullPnlBrokerError("PNL_HISTORY_GROUP_INVALID")
            identifiers.append(_required_text(
                group.get("client_order_id"),
                "PNL_HISTORY_CLIENT_ID_MISSING",
            ))
        if len(identifiers) != len(set(identifiers)):
            raise WebullPnlBrokerError("PNL_HISTORY_PAGE_ORDER_INVALID")
        return tuple(identifiers)

    def _read_complete_history(
        self,
        *,
        account_id: str,
        start_date: str,
        end_date: str,
    ) -> list[object]:
        history: list[object] = []
        cursor: str | None = None
        emitted_cursors: set[str] = set()
        seen_client_order_ids: set[str] = set()
        known_orders: dict[str, WebullPnlOrderSnapshot] = {}

        for _ in range(self._max_pages):
            try:
                response = self._trade_client.order_v3.get_order_history(
                    account_id,
                    page_size=self._page_size,
                    start_date=start_date,
                    end_date=end_date,
                    last_client_order_id=cursor,
                )
            except Exception as error:
                raise WebullPnlBrokerError(
                    "PNL_HISTORY_REQUEST_FAILED"
                ) from error

            page = self._response_payload(
                response,
                code="PNL_HISTORY_HTTP_ERROR",
            )
            if not isinstance(page, list):
                raise WebullPnlBrokerError("PNL_HISTORY_PAGE_INVALID")

            if not page:
                return history

            page_client_order_ids = self._page_client_order_ids(page)
            for order in parse_webull_pnl_orders(page):
                existing = known_orders.get(order.order_key)
                if existing is not None and existing != order:
                    raise WebullPnlBrokerError(
                        "PNL_HISTORY_IDENTITY_CONFLICT"
                    )
                known_orders[order.order_key] = order
            next_cursor = self._page_cursor(page)
            if next_cursor in emitted_cursors:
                raise WebullPnlBrokerError("PNL_HISTORY_CURSOR_STALLED")
            permitted_overlap = (
                {cursor}
                if cursor is not None
                and page_client_order_ids[0] == cursor
                else set()
            )
            if (
                cursor is not None
                and cursor in page_client_order_ids
                and page_client_order_ids[0] != cursor
            ) or (
                set(page_client_order_ids) & seen_client_order_ids
                - permitted_overlap
            ):
                raise WebullPnlBrokerError("PNL_HISTORY_PAGE_ORDER_INVALID")

            history.extend(page)
            emitted_cursors.add(next_cursor)
            seen_client_order_ids.update(page_client_order_ids)
            cursor = next_cursor

        raise WebullPnlBrokerError("PNL_HISTORY_PAGINATION_INCOMPLETE")

    def _read_positions(
        self,
        *,
        account_id: str,
    ) -> tuple[WebullPnlPositionSnapshot, ...]:
        try:
            response = self._trade_client.account_v2.get_account_position(
                account_id
            )
        except Exception as error:
            raise WebullPnlBrokerError("PNL_POSITIONS_REQUEST_FAILED") from error

        payload = self._response_payload(
            response,
            code="PNL_POSITIONS_RESPONSE_INVALID",
        )
        try:
            positions = parse_positions(payload)
        except WebullResponseError as error:
            raise WebullPnlBrokerError("PNL_POSITIONS_INVALID") from error

        snapshots = tuple(
            WebullPnlPositionSnapshot(
                symbol=position.symbol,
                quantity=position.quantity,
                market_price=position.market_price,
                market_value=position.market_value,
            )
            for position in positions
        )
        if any(not position.symbol for position in snapshots):
            raise WebullPnlBrokerError("PNL_POSITIONS_INVALID")
        return snapshots

    @staticmethod
    def _validated_observed_at(value: object) -> datetime:
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise WebullPnlBrokerError("PNL_BROKER_CLOCK_INVALID")
        if value.utcoffset() is None:
            raise WebullPnlBrokerError("PNL_BROKER_CLOCK_INVALID")
        return value

    def get_snapshot(
        self,
        *,
        start_date: str,
        end_date: str,
    ) -> WebullPnlBrokerSnapshot:
        start, end = self._validated_date_range(start_date, end_date)
        account_id = self._single_account_id()
        history = self._read_complete_history(
            account_id=account_id,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
        )
        positions = self._read_positions(account_id=account_id)
        observed_at = self._validated_observed_at(self._clock())
        return WebullPnlBrokerSnapshot(
            orders=parse_webull_pnl_orders(history),
            positions=positions,
            observed_at=observed_at,
            history_start_date=start.isoformat(),
            history_end_date=end.isoformat(),
        )
