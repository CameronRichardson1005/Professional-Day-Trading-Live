from __future__ import annotations

import json
import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from fcntl import LOCK_EX, LOCK_SH, LOCK_UN, flock
from math import isfinite
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo

from .webull_pnl_broker import ALLOWED_STATUSES, WebullPnlOrderSnapshot


class WebullPnlLedgerError(RuntimeError):
    """A stable, non-sensitive code for failed ledger operations."""


class WebullPnlLedgerConflictError(WebullPnlLedgerError):
    """A stable code for compare-and-swap conflicts."""


@dataclass(frozen=True)
class WebullPnlOpenLot:
    buy_order_key: str
    symbol: str
    opened_at: datetime
    initial_quantity: float
    remaining_quantity: float
    buy_price: float


@dataclass(frozen=True)
class WebullPnlRealizedMatch:
    match_key: str
    buy_order_key: str
    sell_order_key: str
    symbol: str
    buy_time: datetime
    sell_time: datetime
    quantity: float
    buy_price: float
    sell_price: float
    gross_cost: float
    gross_proceeds: float
    gross_realized_pnl: float
    return_pct: float


@dataclass(frozen=True)
class WebullPnlTrade:
    trade_key: str
    symbol: str
    status: str
    opened_at: datetime
    closed_at: datetime | None
    initial_quantity: float
    remaining_quantity: float
    buy_price: float
    last_sell_price: float | None
    market_price: float | None
    gross_realized_pnl: float
    gross_unrealized_pnl: float | None
    strategy_name: str | None
    fibonacci_target: float | None
    stop_price: float | None
    preview_match_status: str


@dataclass(frozen=True)
class WebullDailyPnlSnapshot:
    date: str
    version: int
    generation: int
    supersedes_generation: int | None
    audit_reason: str
    verified_at: datetime
    closed_trades: int
    open_trades: int
    partial_trades: int
    review_trades: int
    gross_profit: float
    gross_loss: float
    gross_realized_pnl: float
    gross_unrealized_pnl: float | None
    gross_marked_pnl: float | None


@dataclass(frozen=True)
class WebullPnlLedgerState:
    generation: int
    verified_at: datetime
    history_start_date: str
    history_end_date: str
    orders: tuple[WebullPnlOrderSnapshot, ...]
    open_lots: tuple[WebullPnlOpenLot, ...]
    realized_matches: tuple[WebullPnlRealizedMatch, ...]
    trades: tuple[WebullPnlTrade, ...]
    daily_snapshots: tuple[WebullDailyPnlSnapshot, ...]


_VERSION = 1
_TOP_LEVEL_FIELDS = {"version", "state"}
_STATE_FIELDS = set(WebullPnlLedgerState.__dataclass_fields__)
_ORDER_FIELDS = set(WebullPnlOrderSnapshot.__dataclass_fields__)
_LOT_FIELDS = set(WebullPnlOpenLot.__dataclass_fields__)
_MATCH_FIELDS = set(WebullPnlRealizedMatch.__dataclass_fields__)
_TRADE_FIELDS = set(WebullPnlTrade.__dataclass_fields__)
_SNAPSHOT_FIELDS = set(WebullDailyPnlSnapshot.__dataclass_fields__)
_TRADE_STATUSES = {
    "OPEN", "PARTIALLY CLOSED", "CLOSED", "REVIEW REQUIRED"
}
_SENSITIVE_KEYS = {
    "accountid", "appsecret", "approvaltoken", "rawresponse", "credentials"
}
_EASTERN = ZoneInfo("America/New_York")


def _invalid() -> WebullPnlLedgerError:
    return WebullPnlLedgerError("PNL_LEDGER_INVALID")


def _text(value: object, *, uppercase: bool = False) -> str:
    if not isinstance(value, str):
        raise _invalid()
    normalized = value.strip()
    if not normalized:
        raise _invalid()
    return normalized.upper() if uppercase else normalized


def _integer(value: object, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _invalid()
    return value


def _number(
    value: object,
    *,
    places: int,
    positive: bool = False,
    nonnegative: bool = False,
) -> float:
    if isinstance(value, bool):
        raise _invalid()
    try:
        normalized = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise _invalid() from error
    if not isfinite(normalized):
        raise _invalid()
    rounded = round(normalized, places)
    if positive and rounded <= 0:
        raise _invalid()
    if nonnegative and rounded < 0:
        raise _invalid()
    return rounded


def _optional_number(value: object, *, places: int) -> float | None:
    if value is None:
        return None
    return _number(value, places=places, positive=True)


def _timestamp(value: object, *, required: bool = True) -> datetime | None:
    if value is None and not required:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise _invalid()
    try:
        if value.utcoffset() is None:
            raise _invalid()
        return value.astimezone(UTC)
    except (OverflowError, OSError, ValueError) as error:
        raise _invalid() from error


def _date_string(value: object) -> str:
    text = _text(value)
    try:
        parsed = date.fromisoformat(text)
    except ValueError as error:
        raise _invalid() from error
    if parsed.isoformat() != text:
        raise _invalid()
    return text


def _canonical_key(value: str) -> str:
    return "".join(character for character in value.lower() if character.isalnum())


def _reject_sensitive_keys(value: object) -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            if not isinstance(key, str) or _canonical_key(key) in _SENSITIVE_KEYS:
                raise _invalid()
            _reject_sensitive_keys(nested)
    elif isinstance(value, list):
        for nested in value:
            _reject_sensitive_keys(nested)


def _format_datetime(value: datetime) -> str:
    return _timestamp(value).isoformat().replace("+00:00", "Z")


def _parse_datetime(value: object, *, required: bool = True) -> datetime | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value:
        raise _invalid()
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise _invalid() from error
    return _timestamp(parsed, required=required)


def _validate_order(value: object) -> WebullPnlOrderSnapshot:
    if not isinstance(value, WebullPnlOrderSnapshot):
        raise _invalid()
    side = _text(value.side, uppercase=True)
    status = _text(value.broker_status, uppercase=True)
    if side not in {"BUY", "SELL"} or status not in ALLOWED_STATUSES:
        raise _invalid()
    total_quantity = _number(value.total_quantity, places=6, positive=True)
    filled_quantity = _number(value.filled_quantity, places=6, positive=True)
    if filled_quantity > total_quantity:
        raise _invalid()
    filled_price = _optional_number(value.filled_price, places=4)
    filled_at = _timestamp(value.filled_at, required=False)
    if filled_price is None or filled_at is None:
        raise _invalid()
    return replace(
        value,
        order_key=_text(value.order_key),
        client_order_id=_text(value.client_order_id),
        broker_order_id=_text(value.broker_order_id),
        symbol=_text(value.symbol, uppercase=True),
        side=side,
        broker_status=status,
        total_quantity=total_quantity,
        limit_price=_optional_number(value.limit_price, places=4),
        filled_quantity=filled_quantity,
        filled_price=filled_price,
        filled_at=filled_at,
    )


def _validate_lot(value: object) -> WebullPnlOpenLot:
    if not isinstance(value, WebullPnlOpenLot):
        raise _invalid()
    initial = _number(value.initial_quantity, places=6, positive=True)
    remaining = _number(value.remaining_quantity, places=6, nonnegative=True)
    if remaining > initial:
        raise _invalid()
    return replace(
        value,
        buy_order_key=_text(value.buy_order_key),
        symbol=_text(value.symbol, uppercase=True),
        opened_at=_timestamp(value.opened_at),
        initial_quantity=initial,
        remaining_quantity=remaining,
        buy_price=_number(value.buy_price, places=4, positive=True),
    )


def _validate_match(value: object) -> WebullPnlRealizedMatch:
    if not isinstance(value, WebullPnlRealizedMatch):
        raise _invalid()
    buy_time = _timestamp(value.buy_time)
    sell_time = _timestamp(value.sell_time)
    if sell_time < buy_time:
        raise _invalid()
    return replace(
        value,
        match_key=_text(value.match_key),
        buy_order_key=_text(value.buy_order_key),
        sell_order_key=_text(value.sell_order_key),
        symbol=_text(value.symbol, uppercase=True),
        buy_time=buy_time,
        sell_time=sell_time,
        quantity=_number(value.quantity, places=6, positive=True),
        buy_price=_number(value.buy_price, places=4, positive=True),
        sell_price=_number(value.sell_price, places=4, positive=True),
        gross_cost=_number(value.gross_cost, places=2, nonnegative=True),
        gross_proceeds=_number(value.gross_proceeds, places=2, nonnegative=True),
        gross_realized_pnl=_number(value.gross_realized_pnl, places=2),
        return_pct=_number(value.return_pct, places=2),
    )


def _validate_trade(value: object) -> WebullPnlTrade:
    if not isinstance(value, WebullPnlTrade):
        raise _invalid()
    status = _text(value.status, uppercase=True)
    if status not in _TRADE_STATUSES:
        raise _invalid()
    initial = _number(value.initial_quantity, places=6, positive=True)
    remaining = _number(value.remaining_quantity, places=6, nonnegative=True)
    if remaining > initial:
        raise _invalid()
    opened_at = _timestamp(value.opened_at)
    closed_at = _timestamp(value.closed_at, required=False)
    if status == "CLOSED" and (remaining != 0 or closed_at is None):
        raise _invalid()
    if status in {"OPEN", "PARTIALLY CLOSED"} and closed_at is not None:
        raise _invalid()
    if closed_at is not None and closed_at < opened_at:
        raise _invalid()
    return replace(
        value,
        trade_key=_text(value.trade_key),
        symbol=_text(value.symbol, uppercase=True),
        status=status,
        opened_at=opened_at,
        closed_at=closed_at,
        initial_quantity=initial,
        remaining_quantity=remaining,
        buy_price=_number(value.buy_price, places=4, positive=True),
        last_sell_price=_optional_number(value.last_sell_price, places=4),
        market_price=_optional_number(value.market_price, places=4),
        gross_realized_pnl=_number(value.gross_realized_pnl, places=2),
        gross_unrealized_pnl=(
            None if value.gross_unrealized_pnl is None
            else _number(value.gross_unrealized_pnl, places=2)
        ),
        strategy_name=(None if value.strategy_name is None
                       else _text(value.strategy_name)),
        fibonacci_target=_optional_number(value.fibonacci_target, places=4),
        stop_price=_optional_number(value.stop_price, places=4),
        preview_match_status=_text(value.preview_match_status, uppercase=True),
    )


def _validate_snapshot(
    value: object,
    *,
    state_generation: int,
) -> WebullDailyPnlSnapshot:
    if not isinstance(value, WebullDailyPnlSnapshot):
        raise _invalid()
    generation = _integer(value.generation, minimum=1)
    supersedes = value.supersedes_generation
    if supersedes is not None:
        supersedes = _integer(supersedes, minimum=1)
    if generation > state_generation or (
        supersedes is not None and supersedes >= generation
    ):
        raise _invalid()
    return replace(
        value,
        date=_date_string(value.date),
        version=_integer(value.version, minimum=1),
        generation=generation,
        supersedes_generation=supersedes,
        audit_reason=_text(value.audit_reason),
        verified_at=_timestamp(value.verified_at),
        closed_trades=_integer(value.closed_trades),
        open_trades=_integer(value.open_trades),
        partial_trades=_integer(value.partial_trades),
        review_trades=_integer(value.review_trades),
        gross_profit=_number(value.gross_profit, places=2, nonnegative=True),
        gross_loss=_number(value.gross_loss, places=2),
        gross_realized_pnl=_number(value.gross_realized_pnl, places=2),
        gross_unrealized_pnl=(
            None if value.gross_unrealized_pnl is None
            else _number(value.gross_unrealized_pnl, places=2)
        ),
        gross_marked_pnl=(
            None if value.gross_marked_pnl is None
            else _number(value.gross_marked_pnl, places=2)
        ),
    )


def _unique(values: tuple[object, ...], attribute: str) -> None:
    keys = [getattr(value, attribute) for value in values]
    if len(keys) != len(set(keys)):
        raise _invalid()


def _source_order_key(event_key: str) -> str:
    marker = "#fill-"
    if marker not in event_key:
        return event_key
    source_key, sequence = event_key.rsplit(marker, 1)
    if (
        not source_key
        or not sequence.isascii()
        or not sequence.isdigit()
        or int(sequence) < 2
        or sequence != str(int(sequence))
    ):
        raise _invalid()
    return source_key


def _snapshot_trade_counts(
    *,
    snapshot_date: date,
    trades: tuple[WebullPnlTrade, ...],
    matches: tuple[WebullPnlRealizedMatch, ...],
) -> tuple[int, int, int, int]:
    open_count = partial_count = closed_count = review_count = 0
    for trade in trades:
        if trade.opened_at.astimezone(_EASTERN).date() > snapshot_date:
            continue
        if trade.status == "REVIEW REQUIRED":
            review_count += 1
            continue
        sold = round(sum(
            match.quantity
            for match in matches
            if match.buy_order_key == trade.trade_key
            and match.sell_time.astimezone(_EASTERN).date() <= snapshot_date
        ), 6)
        remaining = round(trade.initial_quantity - sold, 6)
        if remaining < 0:
            raise _invalid()
        if remaining == 0:
            closed_count += 1
        elif sold == 0:
            open_count += 1
        else:
            partial_count += 1
    return open_count, partial_count, closed_count, review_count


def _validate_fifo_allocation(
    *,
    trades: tuple[WebullPnlTrade, ...],
    matches: tuple[WebullPnlRealizedMatch, ...],
) -> None:
    """Replay persisted fill events and require oldest-lot allocation."""
    remaining = {
        trade.trade_key: trade.initial_quantity for trade in trades
    }
    sell_events: dict[str, list[WebullPnlRealizedMatch]] = {}
    for match in matches:
        sell_events.setdefault(match.sell_order_key, []).append(match)

    ordered_trades = sorted(
        trades, key=lambda trade: (trade.opened_at, trade.trade_key),
    )
    ordered_sells = sorted(
        sell_events.items(),
        key=lambda item: (
            min(match.sell_time for match in item[1]), item[0],
        ),
    )
    for sell_key, event_matches in ordered_sells:
        sell_time = event_matches[0].sell_time
        symbol = event_matches[0].symbol
        if any(
            match.sell_time != sell_time or match.symbol != symbol
            for match in event_matches
        ):
            raise _invalid()
        quantity_left = round(sum(
            match.quantity for match in event_matches
        ), 6)
        expected: dict[str, float] = {}
        for trade in ordered_trades:
            if quantity_left == 0:
                break
            if (
                trade.symbol != symbol
                or (trade.opened_at, trade.trade_key) > (sell_time, sell_key)
            ):
                continue
            available = remaining[trade.trade_key]
            if available == 0:
                continue
            allocated = round(min(available, quantity_left), 6)
            expected[trade.trade_key] = allocated
            remaining[trade.trade_key] = round(available - allocated, 6)
            quantity_left = round(quantity_left - allocated, 6)
        if quantity_left != 0:
            raise _invalid()
        actual: dict[str, float] = {}
        for match in event_matches:
            actual[match.buy_order_key] = round(
                actual.get(match.buy_order_key, 0.0) + match.quantity,
                6,
            )
        if actual != expected:
            raise _invalid()


def _validate_relations(
    *,
    history_start: str,
    history_end: str,
    orders: tuple[WebullPnlOrderSnapshot, ...],
    lots: tuple[WebullPnlOpenLot, ...],
    matches: tuple[WebullPnlRealizedMatch, ...],
    trades: tuple[WebullPnlTrade, ...],
    snapshots: tuple[WebullDailyPnlSnapshot, ...],
) -> None:
    orders_by_key = {order.order_key: order for order in orders}
    for order in orders:
        if order.order_key != (
            f"{order.client_order_id}:{order.broker_order_id}"
        ):
            raise _invalid()

    _unique(lots, "buy_order_key")
    lots_by_key = {lot.buy_order_key: lot for lot in lots}
    trades_by_key = {trade.trade_key: trade for trade in trades}
    trades_by_source: dict[str, list[WebullPnlTrade]] = {}
    for trade in trades:
        source_key = _source_order_key(trade.trade_key)
        source_order = orders_by_key.get(source_key)
        if (
            source_order is None
            or source_order.side != "BUY"
            or trade.symbol != source_order.symbol
            or trade.buy_price != source_order.filled_price
            or trade.opened_at > source_order.filled_at
        ):
            raise _invalid()
        trades_by_source.setdefault(source_key, []).append(trade)

    for order in orders:
        if order.side != "BUY":
            continue
        source_trades = trades_by_source.get(order.order_key, [])
        if round(sum(
            trade.initial_quantity for trade in source_trades
        ), 6) != order.filled_quantity:
            raise _invalid()

    matches_by_trade: dict[str, list[WebullPnlRealizedMatch]] = {}
    sold_by_source: dict[str, float] = {}
    for match in matches:
        trade = trades_by_key.get(match.buy_order_key)
        sell_source_key = _source_order_key(match.sell_order_key)
        sell_order = orders_by_key.get(sell_source_key)
        if (
            trade is None
            or sell_order is None
            or sell_order.side != "SELL"
            or match.symbol != trade.symbol
            or match.symbol != sell_order.symbol
            or match.buy_time != trade.opened_at
            or match.buy_price != trade.buy_price
            or match.sell_price != sell_order.filled_price
            or match.sell_time > sell_order.filled_at
        ):
            raise _invalid()
        unrounded_cost = match.quantity * match.buy_price
        unrounded_proceeds = match.quantity * match.sell_price
        expected_cost = round(unrounded_cost, 2)
        expected_proceeds = round(unrounded_proceeds, 2)
        if (
            match.gross_cost != expected_cost
            or match.gross_proceeds != expected_proceeds
            or match.gross_realized_pnl
            != round(expected_proceeds - expected_cost, 2)
            or match.return_pct != round(
                (unrounded_proceeds - unrounded_cost)
                / unrounded_cost * 100,
                2,
            )
        ):
            raise _invalid()
        matches_by_trade.setdefault(match.buy_order_key, []).append(match)
        sold_by_source[sell_source_key] = round(
            sold_by_source.get(sell_source_key, 0.0) + match.quantity,
            6,
        )

    for order in orders:
        if (
            order.side == "SELL"
            and sold_by_source.get(order.order_key, 0.0)
            != order.filled_quantity
        ):
            raise _invalid()

    _validate_fifo_allocation(trades=trades, matches=matches)

    for trade in trades:
        trade_matches = matches_by_trade.get(trade.trade_key, [])
        sold = round(sum(match.quantity for match in trade_matches), 6)
        expected_remaining = round(trade.initial_quantity - sold, 6)
        if expected_remaining < 0:
            raise _invalid()
        expected_realized = round(sum(
            match.gross_realized_pnl for match in trade_matches
        ), 2)
        if (
            trade.remaining_quantity != expected_remaining
            or trade.gross_realized_pnl != expected_realized
        ):
            raise _invalid()

        if expected_remaining == 0:
            expected_status = "CLOSED"
        elif not trade_matches:
            expected_status = "OPEN"
        else:
            expected_status = "PARTIALLY CLOSED"
        if (
            trade.status != "REVIEW REQUIRED"
            and trade.status != expected_status
        ):
            raise _invalid()

        latest_match = max(
            trade_matches,
            key=lambda item: (
                item.sell_time, item.sell_order_key, item.match_key
            ),
            default=None,
        )
        if expected_status == "CLOSED":
            if (
                latest_match is None
                or trade.closed_at != latest_match.sell_time
                or trade.last_sell_price != latest_match.sell_price
            ):
                raise _invalid()
        elif trade.closed_at is not None:
            raise _invalid()
        if (
            latest_match is None and trade.last_sell_price is not None
        ) or (
            latest_match is not None
            and trade.last_sell_price != latest_match.sell_price
        ):
            raise _invalid()

        lot = lots_by_key.get(trade.trade_key)
        if expected_remaining == 0:
            if lot is not None:
                raise _invalid()
        elif (
            lot is None
            or lot.symbol != trade.symbol
            or lot.opened_at != trade.opened_at
            or lot.initial_quantity != trade.initial_quantity
            or lot.remaining_quantity != expected_remaining
            or lot.buy_price != trade.buy_price
        ):
            raise _invalid()

        if expected_remaining == 0:
            if (
                trade.market_price is not None
                or trade.gross_unrealized_pnl != 0.0
            ):
                raise _invalid()
        elif trade.market_price is None:
            if trade.gross_unrealized_pnl is not None:
                raise _invalid()
        elif trade.gross_unrealized_pnl != round(
            expected_remaining * (trade.market_price - trade.buy_price),
            2,
        ):
            raise _invalid()

    for lot in lots:
        if lot.buy_order_key not in trades_by_key:
            raise _invalid()

    snapshots_by_date: dict[str, list[WebullDailyPnlSnapshot]] = {}
    for snapshot in snapshots:
        if not history_start <= snapshot.date < history_end:
            raise _invalid()
        if (
            snapshot.gross_loss > 0
            or snapshot.gross_realized_pnl
            != round(snapshot.gross_profit + snapshot.gross_loss, 2)
        ):
            raise _invalid()
        if snapshot.gross_unrealized_pnl is None:
            if snapshot.gross_marked_pnl is not None:
                raise _invalid()
        elif snapshot.gross_marked_pnl != round(
            snapshot.gross_realized_pnl
            + snapshot.gross_unrealized_pnl,
            2,
        ):
            raise _invalid()
        snapshots_by_date.setdefault(snapshot.date, []).append(snapshot)

    for snapshot_date_text, date_snapshots in snapshots_by_date.items():
        ordered = sorted(date_snapshots, key=lambda item: item.version)
        for index, snapshot in enumerate(ordered):
            previous = None if index == 0 else ordered[index - 1]
            if (
                (previous is None and snapshot.supersedes_generation is not None)
                or (
                    previous is not None
                    and snapshot.supersedes_generation != previous.generation
                )
                or (
                    previous is not None
                    and snapshot.generation <= previous.generation
                )
            ):
                raise _invalid()

        latest = ordered[-1]
        snapshot_date = date.fromisoformat(snapshot_date_text)
        daily_results = tuple(
            match.gross_realized_pnl
            for match in matches
            if match.sell_time.astimezone(_EASTERN).date() == snapshot_date
        )
        expected_profit = round(sum(
            result for result in daily_results if result > 0
        ), 2)
        expected_loss = round(sum(
            result for result in daily_results if result < 0
        ), 2)
        counts = _snapshot_trade_counts(
            snapshot_date=snapshot_date,
            trades=trades,
            matches=matches,
        )
        if (
            latest.gross_profit != expected_profit
            or latest.gross_loss != expected_loss
            or latest.gross_realized_pnl
            != round(expected_profit + expected_loss, 2)
            or (
                latest.open_trades,
                latest.partial_trades,
                latest.closed_trades,
                latest.review_trades,
            ) != counts
        ):
            raise _invalid()


def _validate_state(value: object) -> WebullPnlLedgerState:
    if not isinstance(value, WebullPnlLedgerState):
        raise _invalid()
    generation = _integer(value.generation, minimum=1)
    history_start = _date_string(value.history_start_date)
    history_end = _date_string(value.history_end_date)
    if history_end <= history_start:
        raise _invalid()
    collections = (
        value.orders, value.open_lots, value.realized_matches,
        value.trades, value.daily_snapshots,
    )
    if not all(isinstance(items, tuple) for items in collections):
        raise _invalid()
    orders = tuple(_validate_order(item) for item in value.orders)
    lots = tuple(_validate_lot(item) for item in value.open_lots)
    matches = tuple(_validate_match(item) for item in value.realized_matches)
    trades = tuple(_validate_trade(item) for item in value.trades)
    snapshots = tuple(
        _validate_snapshot(item, state_generation=generation)
        for item in value.daily_snapshots
    )
    _unique(orders, "order_key")
    _unique(matches, "match_key")
    _unique(trades, "trade_key")
    versions_by_date: dict[str, list[int]] = {}
    for snapshot in snapshots:
        versions_by_date.setdefault(snapshot.date, []).append(snapshot.version)
    if any(
        sorted(versions) != list(range(1, len(versions) + 1))
        for versions in versions_by_date.values()
    ):
        raise _invalid()
    _validate_relations(
        history_start=history_start,
        history_end=history_end,
        orders=orders,
        lots=lots,
        matches=matches,
        trades=trades,
        snapshots=snapshots,
    )
    return WebullPnlLedgerState(
        generation=generation,
        verified_at=_timestamp(value.verified_at),
        history_start_date=history_start,
        history_end_date=history_end,
        orders=orders,
        open_lots=lots,
        realized_matches=matches,
        trades=trades,
        daily_snapshots=snapshots,
    )


def _serialize(value: object) -> object:
    if isinstance(value, datetime):
        return _format_datetime(value)
    if hasattr(value, "__dataclass_fields__"):
        return {
            name: _serialize(getattr(value, name))
            for name in value.__dataclass_fields__
        }
    if isinstance(value, tuple):
        return [_serialize(item) for item in value]
    return value


def _object(payload: object, fields: set[str]) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != fields:
        raise _invalid()
    return payload


def _list(payload: object) -> list[Any]:
    if not isinstance(payload, list):
        raise _invalid()
    return payload


def _build_records(
    values: list[Any],
    fields: set[str],
    record_type: type,
    timestamps: tuple[tuple[str, bool], ...],
) -> tuple[Any, ...]:
    records = []
    for value in values:
        record = _object(value, fields)
        normalized = dict(record)
        for field, required in timestamps:
            normalized[field] = _parse_datetime(record[field], required=required)
        records.append(record_type(**normalized))
    return tuple(records)


def _deserialize_state(payload: object) -> WebullPnlLedgerState:
    state = _object(payload, _STATE_FIELDS)
    return _validate_state(WebullPnlLedgerState(
        generation=state["generation"],
        verified_at=_parse_datetime(state["verified_at"]),
        history_start_date=state["history_start_date"],
        history_end_date=state["history_end_date"],
        orders=_build_records(
            _list(state["orders"]), _ORDER_FIELDS, WebullPnlOrderSnapshot,
            (("filled_at", False),),
        ),
        open_lots=_build_records(
            _list(state["open_lots"]), _LOT_FIELDS, WebullPnlOpenLot,
            (("opened_at", True),),
        ),
        realized_matches=_build_records(
            _list(state["realized_matches"]), _MATCH_FIELDS,
            WebullPnlRealizedMatch,
            (("buy_time", True), ("sell_time", True)),
        ),
        trades=_build_records(
            _list(state["trades"]), _TRADE_FIELDS, WebullPnlTrade,
            (("opened_at", True), ("closed_at", False)),
        ),
        daily_snapshots=_build_records(
            _list(state["daily_snapshots"]), _SNAPSHOT_FIELDS,
            WebullDailyPnlSnapshot, (("verified_at", True),),
        ),
    ))


def _reject_json_constant(_value: str) -> None:
    raise ValueError("non-standard JSON number")


def _reject_duplicate_json_members(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    payload: dict[str, object] = {}
    for key, value in pairs:
        if key in payload:
            raise ValueError("duplicate JSON member")
        payload[key] = value
    return payload


class WebullPnlLedgerStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        self.temp_path = self.path.with_suffix(self.path.suffix + ".tmp")

    @contextmanager
    def _locked(self, *, exclusive: bool) -> Iterator[None]:
        lock_file: Any | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            os.fchmod(descriptor, 0o600)
            lock_file = os.fdopen(descriptor, "a+b")
            flock(lock_file.fileno(), LOCK_EX if exclusive else LOCK_SH)
        except OSError as error:
            if lock_file is not None:
                try:
                    lock_file.close()
                except OSError:
                    pass
            raise WebullPnlLedgerError(
                "PNL_LEDGER_PERSISTENCE_FAILED"
            ) from error

        completed = False
        failed = False
        try:
            yield
        except BaseException:
            failed = True
            raise
        else:
            completed = True
        finally:
            cleanup_error: OSError | None = None
            try:
                flock(lock_file.fileno(), LOCK_UN)
            except OSError as error:
                cleanup_error = error
            try:
                lock_file.close()
            except OSError as error:
                if cleanup_error is None:
                    cleanup_error = error
            if cleanup_error is not None and not completed and not failed:
                raise WebullPnlLedgerError(
                    "PNL_LEDGER_PERSISTENCE_FAILED"
                ) from cleanup_error

    def _load_unlocked(self) -> WebullPnlLedgerState | None:
        if not self.path.exists():
            return None
        try:
            if stat.S_IMODE(self.path.stat().st_mode) != 0o600:
                raise WebullPnlLedgerError(
                    "PNL_LEDGER_PERSISTENCE_FAILED"
                )
        except WebullPnlLedgerError:
            raise
        except OSError as error:
            raise WebullPnlLedgerError(
                "PNL_LEDGER_PERSISTENCE_FAILED"
            ) from error
        try:
            payload = json.loads(
                self.path.read_text(encoding="utf-8"),
                parse_constant=_reject_json_constant,
                object_pairs_hook=_reject_duplicate_json_members,
            )
            _reject_sensitive_keys(payload)
            top = _object(payload, _TOP_LEVEL_FIELDS)
            if type(top["version"]) is not int or top["version"] != _VERSION:
                raise _invalid()
            return _deserialize_state(top["state"])
        except WebullPnlLedgerError:
            raise
        except (
            OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError,
            TypeError, ValueError,
        ) as error:
            raise _invalid() from error

    def _write_unlocked(self, state: WebullPnlLedgerState) -> None:
        encoded = json.dumps(
            {"version": _VERSION, "state": _serialize(state)},
            allow_nan=False,
            indent=2,
            sort_keys=True,
        ) + "\n"
        replaced = False
        directory_descriptor: int | None = None
        try:
            directory_descriptor = os.open(self.path.parent, os.O_RDONLY)
            descriptor = os.open(
                self.temp_path,
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                0o600,
            )
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as temp_file:
                temp_file.write(encoded)
                temp_file.flush()
                os.fsync(temp_file.fileno())
            os.replace(self.temp_path, self.path)
            replaced = True
            os.fsync(directory_descriptor)
        except (OSError, TypeError, ValueError) as error:
            if not replaced:
                try:
                    self.temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise WebullPnlLedgerError(
                    "PNL_LEDGER_PERSISTENCE_FAILED"
                ) from error
        finally:
            if directory_descriptor is not None:
                try:
                    os.close(directory_descriptor)
                except OSError:
                    pass

    def load(self) -> WebullPnlLedgerState | None:
        with self._locked(exclusive=False):
            return self._load_unlocked()

    def commit(
        self,
        state: WebullPnlLedgerState,
        *,
        expected_generation: int | None,
    ) -> WebullPnlLedgerState:
        if expected_generation is not None:
            _integer(expected_generation, minimum=0)
        with self._locked(exclusive=True):
            current = self._load_unlocked()
            actual_generation = None if current is None else current.generation
            if actual_generation != expected_generation:
                raise WebullPnlLedgerConflictError(
                    "PNL_LEDGER_GENERATION_CONFLICT"
                )
            validated = _validate_state(state)
            required_generation = 1 if current is None else current.generation + 1
            if validated.generation != required_generation:
                raise _invalid()
            self._write_unlocked(validated)
            return validated
