from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from math import isfinite
from typing import Callable
from zoneinfo import ZoneInfo

from .webull_pnl_broker import (
    ALLOWED_STATUSES, WebullPnlBrokerError, WebullPnlBrokerReader,
    WebullPnlBrokerSnapshot, WebullPnlOrderSnapshot, WebullPnlPositionSnapshot,
)
from .webull_pnl_ledger import (
    WebullDailyPnlSnapshot, WebullPnlLedgerError, WebullPnlLedgerState,
    WebullPnlLedgerStore, WebullPnlOpenLot, WebullPnlRealizedMatch,
    WebullPnlTrade,
)
from .webull_preview_store import WebullPreviewStore, WebullPreviewStoreError


_EASTERN = ZoneInfo("America/New_York")
_EPSILON = 1e-6
_STATUS_RANK = {
    "PENDING": 0, "SUBMITTED": 1, "PARTIAL_FILLED": 2,
    "FILLED": 3, "CANCELLED": 3, "FAILED": 3,
}
WEBULL_PNL_DIAGNOSTIC_CODES = frozenset({
    "BROKER_DATA_UNAVAILABLE",
    "BROKER_HISTORY_CONFLICT",
    "BROKER_HISTORY_INCOMPLETE",
    "BROKER_HISTORY_INVALID",
    "BROKER_POSITION_MISMATCH",
    "PNL_LEDGER_GENERATION_CONFLICT",
    "PNL_LEDGER_INVALID",
    "PNL_LEDGER_PERSISTENCE_FAILED",
    "PREVIEW_DATA_INVALID",
    "RECONCILIATION_FAILED",
    "RECONCILIATION_INPUT_INVALID",
    "RECONCILIATION_RESULT_INVALID",
    "SHEETS_PROJECTION_FAILED",
    "UNMATCHED_SELL_INVENTORY",
})
_BROKER_UNAVAILABLE_CODES = frozenset({
    "PNL_ACCOUNT_INVALID",
    "PNL_ACCOUNT_REQUEST_FAILED",
    "PNL_ACCOUNT_RESPONSE_INVALID",
    "PNL_BROKER_CREDENTIALS_MISSING",
    "PNL_HISTORY_HTTP_ERROR",
    "PNL_HISTORY_REQUEST_FAILED",
    "PNL_POSITIONS_INVALID",
    "PNL_POSITIONS_REQUEST_FAILED",
    "PNL_POSITIONS_RESPONSE_INVALID",
})
_BROKER_INCOMPLETE_CODES = frozenset({
    "PNL_HISTORY_CURSOR_STALLED",
    "PNL_HISTORY_PAGE_ORDER_INVALID",
    "PNL_HISTORY_PAGINATION_INCOMPLETE",
})
_BROKER_CONFLICT_CODES = frozenset({
    "PNL_HISTORY_CLIENT_ID_CONFLICT",
    "PNL_HISTORY_IDENTITY_CONFLICT",
})


class WebullPnlReconciliationError(RuntimeError):
    """A stable, non-sensitive code for reconciliation failures."""


@dataclass(frozen=True)
class WebullPnlReconciliationResult:
    verified: bool
    outcome: str
    state: WebullPnlLedgerState | None
    daily_snapshot: WebullDailyPnlSnapshot | None
    diagnostic_code: str | None = None
    appended_daily_snapshots: tuple[WebullDailyPnlSnapshot, ...] = ()


@dataclass(frozen=True)
class _FillEvent:
    order_key: str
    source_order_key: str
    symbol: str
    side: str
    quantity: float
    price: float
    filled_at: datetime


def _error(code: str) -> WebullPnlReconciliationError:
    return WebullPnlReconciliationError(code)


def _diagnostic_code(error: Exception) -> str:
    """Map expected failures to an allowlisted, non-sensitive status code."""
    if isinstance(error, WebullPnlBrokerError):
        broker_code = str(error)
        if broker_code in _BROKER_UNAVAILABLE_CODES:
            return "BROKER_DATA_UNAVAILABLE"
        if broker_code in _BROKER_INCOMPLETE_CODES:
            return "BROKER_HISTORY_INCOMPLETE"
        if broker_code in _BROKER_CONFLICT_CODES:
            return "BROKER_HISTORY_CONFLICT"
        return "BROKER_HISTORY_INVALID"
    if isinstance(error, WebullPnlLedgerError):
        ledger_code = str(error)
        if ledger_code in {
            "PNL_LEDGER_GENERATION_CONFLICT",
            "PNL_LEDGER_INVALID",
            "PNL_LEDGER_PERSISTENCE_FAILED",
        }:
            return ledger_code
        return "PNL_LEDGER_PERSISTENCE_FAILED"
    if isinstance(error, WebullPreviewStoreError):
        return "PREVIEW_DATA_INVALID"
    if isinstance(error, WebullPnlReconciliationError):
        return {
            "AMBIGUOUS_CUMULATIVE_FILL": "BROKER_HISTORY_CONFLICT",
            "BROKER_POSITION_MISMATCH": "BROKER_POSITION_MISMATCH",
            "CONFLICTING_BROKER_EVIDENCE": "BROKER_HISTORY_CONFLICT",
            "MALFORMED_BROKER_EVIDENCE": "BROKER_HISTORY_INVALID",
            "MALFORMED_PREVIEW_EVIDENCE": "PREVIEW_DATA_INVALID",
            "UNMATCHED_SELL_INVENTORY": "UNMATCHED_SELL_INVENTORY",
        }.get(str(error), "RECONCILIATION_FAILED")
    if isinstance(error, ValueError):
        return "RECONCILIATION_INPUT_INVALID"
    return "RECONCILIATION_FAILED"


def _ny_datetime(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise _error("MALFORMED_BROKER_EVIDENCE")
    if value.utcoffset() is None:
        raise _error("MALFORMED_BROKER_EVIDENCE")
    return value.astimezone(_EASTERN)


def _ny_date(value: datetime) -> str:
    return _ny_datetime(value).date().isoformat()


def _finite(value: object, *, positive: bool = False) -> float:
    if isinstance(value, bool):
        raise _error("MALFORMED_BROKER_EVIDENCE")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise _error("MALFORMED_BROKER_EVIDENCE") from error
    if not isfinite(result) or (positive and result <= 0):
        raise _error("MALFORMED_BROKER_EVIDENCE")
    return result


def _validated_orders(
    orders: tuple[WebullPnlOrderSnapshot, ...],
) -> tuple[WebullPnlOrderSnapshot, ...]:
    if not isinstance(orders, tuple):
        raise _error("MALFORMED_BROKER_EVIDENCE")
    by_key: dict[str, WebullPnlOrderSnapshot] = {}
    for order in orders:
        if not isinstance(order, WebullPnlOrderSnapshot):
            raise _error("MALFORMED_BROKER_EVIDENCE")
        if (
            not isinstance(order.order_key, str) or not order.order_key.strip()
            or not isinstance(order.client_order_id, str)
            or not order.client_order_id.strip()
            or not isinstance(order.broker_order_id, str)
            or not order.broker_order_id.strip()
            or not isinstance(order.symbol, str) or not order.symbol.strip()
            or order.side not in {"BUY", "SELL"}
            or order.broker_status not in ALLOWED_STATUSES
            or order.filled_at is None or order.filled_price is None
        ):
            raise _error("MALFORMED_BROKER_EVIDENCE")
        _ny_datetime(order.filled_at)
        total = _finite(order.total_quantity, positive=True)
        filled = _finite(order.filled_quantity, positive=True)
        price = _finite(order.filled_price, positive=True)
        limit_price = (
            None
            if order.limit_price is None
            else round(_finite(order.limit_price, positive=True), 4)
        )
        if filled - total > _EPSILON:
            raise _error("MALFORMED_BROKER_EVIDENCE")
        normalized = replace(
            order,
            order_key=order.order_key.strip(),
            client_order_id=order.client_order_id.strip(),
            broker_order_id=order.broker_order_id.strip(),
            symbol=order.symbol.strip().upper(),
            side=order.side.upper(),
            broker_status=order.broker_status.upper(),
            total_quantity=round(total, 6),
            limit_price=limit_price,
            filled_quantity=round(filled, 6),
            filled_price=round(price, 4),
            filled_at=order.filled_at.astimezone(UTC),
        )
        existing = by_key.get(normalized.order_key)
        if existing is not None and existing != normalized:
            raise _error("CONFLICTING_BROKER_EVIDENCE")
        by_key[normalized.order_key] = normalized
    return tuple(sorted(
        by_key.values(), key=lambda order: (order.filled_at, order.order_key)
    ))


def _position_map(
    positions: tuple[WebullPnlPositionSnapshot, ...],
) -> dict[str, WebullPnlPositionSnapshot]:
    if not isinstance(positions, tuple):
        raise _error("MALFORMED_BROKER_EVIDENCE")
    normalized: dict[str, WebullPnlPositionSnapshot] = {}
    for position in positions:
        if not isinstance(position, WebullPnlPositionSnapshot):
            raise _error("MALFORMED_BROKER_EVIDENCE")
        if not isinstance(position.symbol, str) or not position.symbol.strip():
            raise _error("MALFORMED_BROKER_EVIDENCE")
        quantity = _finite(position.quantity)
        market_price = _finite(position.market_price, positive=True)
        market_value = _finite(position.market_value)
        symbol = position.symbol.strip().upper()
        if symbol in normalized:
            raise _error("CONFLICTING_BROKER_EVIDENCE")
        normalized[symbol] = WebullPnlPositionSnapshot(
            symbol=symbol, quantity=round(quantity, 6),
            market_price=round(market_price, 4), market_value=round(market_value, 2),
        )
    return normalized


def _compare_previous(
    previous: WebullPnlLedgerState | None,
    orders: tuple[WebullPnlOrderSnapshot, ...],
) -> set[str]:
    """Validate progression and return every changed broker order key."""
    if previous is None:
        return set()
    old_orders = {order.order_key: order for order in previous.orders}
    new_orders = {order.order_key: order for order in orders}
    if set(old_orders) - set(new_orders):
        raise _error("CONFLICTING_BROKER_EVIDENCE")
    changed = set(new_orders) - set(old_orders)
    for key, old in old_orders.items():
        new = new_orders[key]
        if (
            old.client_order_id != new.client_order_id
            or old.broker_order_id != new.broker_order_id
            or old.symbol != new.symbol or old.side != new.side
            or new.total_quantity + _EPSILON < old.total_quantity
            or new.filled_quantity + _EPSILON < old.filled_quantity
            or _STATUS_RANK[new.broker_status] < _STATUS_RANK[old.broker_status]
            or new.filled_at < old.filled_at
        ):
            raise _error("CONFLICTING_BROKER_EVIDENCE")
        if new != old:
            changed.add(key)
    return changed


def _prior_fill_events(
    previous: WebullPnlLedgerState | None,
    order: WebullPnlOrderSnapshot,
) -> list[_FillEvent]:
    if previous is None or not any(
        old.order_key == order.order_key for old in previous.orders
    ):
        return []
    prior_trades = [
        trade for trade in previous.trades
        if trade.trade_key == order.order_key
        or trade.trade_key.startswith(order.order_key + "#fill-")
    ]
    if order.side == "BUY" and prior_trades:
        return [
            _FillEvent(
                order_key=trade.trade_key, source_order_key=order.order_key,
                symbol=order.symbol, side="BUY", quantity=trade.initial_quantity,
                price=trade.buy_price, filled_at=trade.opened_at,
            )
            for trade in sorted(prior_trades, key=lambda trade: trade.trade_key)
        ]
    if order.side == "SELL":
        grouped: dict[str, list[WebullPnlRealizedMatch]] = {}
        for match in previous.realized_matches:
            if (
                match.sell_order_key == order.order_key
                or match.sell_order_key.startswith(order.order_key + "#fill-")
            ):
                grouped.setdefault(match.sell_order_key, []).append(match)
        return [
            _FillEvent(
                order_key=key, source_order_key=order.order_key,
                symbol=order.symbol, side="SELL",
                quantity=round(sum(match.quantity for match in matches), 6),
                price=matches[0].sell_price, filled_at=matches[0].sell_time,
            )
            for key, matches in sorted(grouped.items())
        ]
    return []


def _fill_events(
    previous: WebullPnlLedgerState | None,
    orders: tuple[WebullPnlOrderSnapshot, ...],
    observed_at: datetime,
) -> tuple[_FillEvent, ...]:
    events: list[_FillEvent] = []
    prior_orders = (
        {} if previous is None
        else {old.order_key: old for old in previous.orders}
    )
    for order in orders:
        prior = _prior_fill_events(previous, order)
        old = prior_orders.get(order.order_key)
        if (
            old is not None
            and order.filled_quantity > old.filled_quantity + _EPSILON
            and (
                (
                    previous is not None
                    and _ny_date(previous.verified_at) != _ny_date(observed_at)
                )
                or
                _ny_date(order.filled_at) != _ny_date(old.filled_at)
                or order.filled_price != old.filled_price
            )
        ):
            raise _error("AMBIGUOUS_CUMULATIVE_FILL")
        if (
            old is not None
            and order.filled_quantity == old.filled_quantity
            and order != old
        ):
            # A same-sized historical correction must be recomputed from
            # the corrected broker record, not an earlier ledger event.
            prior = []
        prior_quantity = round(sum(event.quantity for event in prior), 6)
        if prior_quantity - order.filled_quantity > _EPSILON:
            raise _error("CONFLICTING_BROKER_EVIDENCE")
        if prior and abs(prior_quantity - order.filled_quantity) <= _EPSILON:
            events.extend(prior)
            continue
        events.extend(prior)
        delta = round(order.filled_quantity - prior_quantity, 6)
        if delta <= _EPSILON:
            continue
        events.append(_FillEvent(
            order_key=(
                order.order_key if not prior
                else f"{order.order_key}#fill-{len(prior) + 1}"
            ),
            source_order_key=order.order_key, symbol=order.symbol,
            side=order.side, quantity=delta, price=order.filled_price,
            filled_at=order.filled_at,
        ))
    return tuple(sorted(events, key=lambda event: (event.filled_at, event.order_key)))


def match_webull_buy_to_preview(
    order: WebullPnlOrderSnapshot,
    previews: tuple[dict, ...],
) -> tuple[str, str | None, float | None, float | None]:
    """Match a broker BUY only from exact durable preview evidence."""
    if (
        not isinstance(order, WebullPnlOrderSnapshot)
        or order.side != "BUY"
        or not isinstance(previews, tuple)
        or not isinstance(order.symbol, str)
        or not order.symbol.strip()
        or isinstance(order.total_quantity, bool)
        or isinstance(order.limit_price, bool)
    ):
        raise _error("MALFORMED_PREVIEW_EVIDENCE")
    normalized_symbol = order.symbol.strip().upper()
    candidates = []
    for raw_preview in previews:
        try:
            preview = WebullPreviewStore._validate_preview(raw_preview)
            price = float(preview["limitPrice"])
            quantity = float(preview["quantity"])
            created_at = datetime.fromisoformat(
                preview["createdAt"].replace("Z", "+00:00")
            )
        except (TypeError, ValueError, WebullPreviewStoreError) as error:
            raise _error("MALFORMED_PREVIEW_EVIDENCE") from error
        if not isfinite(price) or not isfinite(quantity):
            raise _error("MALFORMED_PREVIEW_EVIDENCE")
        if (
            created_at.tzinfo is None
            or created_at.utcoffset() is None
            or order.limit_price is None
        ):
            continue
        if (
            preview["symbol"] == normalized_symbol
            and _ny_date(created_at) == _ny_date(order.filled_at)
            and quantity == order.total_quantity
            and round(price, 4) == round(order.limit_price, 4)
        ):
            candidates.append(preview)
    if len(candidates) > 1:
        return "AMBIGUOUS", None, None, None
    if not candidates:
        return "UNMATCHED", None, None, None
    preview = candidates[0]
    return (
        "MATCHED", preview.get("strategyName"), preview.get("targetPrice"),
        preview.get("tradingStopPrice"),
    )


def _daily_snapshot(
    *, target: date, generation: int, broker: WebullPnlBrokerSnapshot,
    trades: tuple[WebullPnlTrade, ...],
    matches: tuple[WebullPnlRealizedMatch, ...], marked: bool,
    previous: WebullPnlLedgerState | None, corrected: bool,
    current_orders: tuple[WebullPnlOrderSnapshot, ...] = (),
    changed_order_keys: frozenset[str] = frozenset(),
) -> WebullDailyPnlSnapshot:
    target_text = target.isoformat()
    prior = [] if previous is None else [
        snapshot for snapshot in previous.daily_snapshots if snapshot.date == target_text
    ]
    latest = max(prior, key=lambda snapshot: snapshot.version, default=None)
    daily_results = tuple(
        match.gross_realized_pnl for match in matches
        if _ny_date(match.sell_time) == target_text
    )
    gross_profit = round(sum(
        value for value in daily_results if value > 0
    ), 2)
    gross_loss = round(sum(
        value for value in daily_results if value < 0
    ), 2)
    realized = round(gross_profit + gross_loss, 2)
    if marked:
        unrealized = round(sum(
            trade.gross_unrealized_pnl or 0.0 for trade in trades
        ), 2)
    elif latest is None:
        unrealized = None
    elif corrected:
        mark_source = min(
            (
                snapshot for snapshot in prior
                if snapshot.gross_unrealized_pnl is not None
            ),
            key=lambda snapshot: snapshot.version,
            default=latest,
        )
        unrealized = _corrected_historical_unrealized(
            latest=latest,
            mark_observed_at=mark_source.verified_at,
            previous=previous,
            current_orders=current_orders,
            changed_order_keys=changed_order_keys,
            trades=trades,
            matches=matches,
        )
    else:
        # A correction may revise realized P&L but cannot manufacture a
        # historical broker mark that was not retained in the ledger.
        unrealized = latest.gross_unrealized_pnl
    open_trades, partial_trades, closed_trades = _trade_counts_as_of(
        target=target,
        trades=trades,
        matches=matches,
    )
    return WebullDailyPnlSnapshot(
        date=target_text, version=1 if latest is None else latest.version + 1,
        generation=generation,
        supersedes_generation=None if latest is None else latest.generation,
        audit_reason=("BROKER_HISTORY_CORRECTION" if corrected else "BROKER_HISTORY_VERIFIED"),
        verified_at=broker.observed_at.astimezone(UTC),
        closed_trades=closed_trades,
        open_trades=open_trades,
        partial_trades=partial_trades,
        review_trades=0, gross_profit=gross_profit,
        gross_loss=gross_loss, gross_realized_pnl=realized,
        gross_unrealized_pnl=unrealized,
        gross_marked_pnl=None if unrealized is None else round(realized + unrealized, 2),
    )


def _matches_buy_order(match: WebullPnlRealizedMatch, order_key: str) -> bool:
    return (
        match.buy_order_key == order_key
        or match.buy_order_key.startswith(order_key + "#fill-")
    )


def _trade_belongs_to_order(trade: WebullPnlTrade, order_key: str) -> bool:
    return (
        trade.trade_key == order_key
        or trade.trade_key.startswith(order_key + "#fill-")
    )


def _remaining_for_buy_order_at(
    *,
    order_key: str,
    observed_at: datetime,
    trades: tuple[WebullPnlTrade, ...],
    matches: tuple[WebullPnlRealizedMatch, ...],
) -> float:
    """Return the lot quantity that existed at one exact verified instant."""
    instant = observed_at.astimezone(UTC)
    initial = sum(
        trade.initial_quantity
        for trade in trades
        if _trade_belongs_to_order(trade, order_key)
        and trade.opened_at <= instant
    )
    sold = sum(
        match.quantity
        for match in matches
        if _matches_buy_order(match, order_key)
        and match.sell_time <= instant
    )
    return round(max(initial - sold, 0.0), 6)


def _trade_counts_as_of(
    *,
    target: date,
    trades: tuple[WebullPnlTrade, ...],
    matches: tuple[WebullPnlRealizedMatch, ...],
) -> tuple[int, int, int]:
    open_count = partial_count = closed_count = 0
    for trade in trades:
        if _ny_datetime(trade.opened_at).date() > target:
            continue
        sold = round(sum(
            match.quantity
            for match in matches
            if match.buy_order_key == trade.trade_key
            and _ny_datetime(match.sell_time).date() <= target
        ), 6)
        remaining = round(max(trade.initial_quantity - sold, 0.0), 6)
        if remaining <= _EPSILON:
            closed_count += 1
        elif sold <= _EPSILON:
            open_count += 1
        else:
            partial_count += 1
    return open_count, partial_count, closed_count


def _corrected_historical_unrealized(
    *,
    latest: WebullDailyPnlSnapshot,
    mark_observed_at: datetime,
    previous: WebullPnlLedgerState | None,
    current_orders: tuple[WebullPnlOrderSnapshot, ...],
    changed_order_keys: frozenset[str],
    trades: tuple[WebullPnlTrade, ...],
    matches: tuple[WebullPnlRealizedMatch, ...],
) -> float | None:
    """Adjust a retained final mark only when the correction is derivable."""
    if latest.gross_unrealized_pnl is None or previous is None:
        return None
    old_orders = {order.order_key: order for order in previous.orders}
    new_orders = {order.order_key: order for order in current_orders}
    adjustment = 0.0
    for key in changed_order_keys:
        old = old_orders.get(key)
        new = new_orders.get(key)
        if new is None:
            return None
        if old is None:
            if new.filled_at <= mark_observed_at:
                return None
            continue
        old_date = _ny_datetime(old.filled_at).date()
        new_date = _ny_datetime(new.filled_at).date()
        if old_date != new_date:
            # The retained aggregate mark does not contain enough per-lot
            # market-price evidence to reconstruct a changed EOD inventory.
            return None
        old_existed_at_mark = old.filled_at <= mark_observed_at
        new_existed_at_mark = new.filled_at <= mark_observed_at
        if old_existed_at_mark != new_existed_at_mark:
            return None
        if old.filled_quantity != new.filled_quantity:
            if new.filled_at <= mark_observed_at:
                return None
            continue
        if old.side == "BUY" and old.filled_price != new.filled_price:
            remaining = _remaining_for_buy_order_at(
                order_key=key,
                observed_at=mark_observed_at,
                trades=trades,
                matches=matches,
            )
            adjustment += remaining * (old.filled_price - new.filled_price)
    return round(latest.gross_unrealized_pnl + adjustment, 2)


def _date_economic_signature(
    *,
    target: date,
    trades: tuple[WebullPnlTrade, ...],
    matches: tuple[WebullPnlRealizedMatch, ...],
) -> tuple[object, ...]:
    """Return only FIFO economics that a daily snapshot can summarize."""
    target_text = target.isoformat()
    daily_results = tuple(
        match.gross_realized_pnl
        for match in matches
        if _ny_date(match.sell_time) == target_text
    )
    profit = round(sum(value for value in daily_results if value > 0), 2)
    loss = round(sum(value for value in daily_results if value < 0), 2)
    open_count, partial_count, closed_count = _trade_counts_as_of(
        target=target,
        trades=trades,
        matches=matches,
    )
    inventory = []
    for trade in trades:
        if _ny_datetime(trade.opened_at).date() > target:
            continue
        sold = round(sum(
            match.quantity
            for match in matches
            if match.buy_order_key == trade.trade_key
            and _ny_datetime(match.sell_time).date() <= target
        ), 6)
        inventory.append((
            trade.trade_key,
            trade.symbol,
            trade.opened_at,
            trade.initial_quantity,
            round(max(trade.initial_quantity - sold, 0.0), 6),
            trade.buy_price,
        ))
    match_economics = tuple(sorted(
        (
            match.match_key,
            match.buy_order_key,
            match.sell_order_key,
            match.sell_time,
            match.quantity,
            match.buy_price,
            match.sell_price,
        )
        for match in matches
        if _ny_datetime(match.sell_time).date() <= target
    ))
    return (
        profit,
        loss,
        round(profit + loss, 2),
        open_count,
        partial_count,
        closed_count,
        tuple(sorted(inventory)),
        match_economics,
    )


def _affected_snapshot_dates(
    *,
    previous: WebullPnlLedgerState | None,
    current_orders: tuple[WebullPnlOrderSnapshot, ...],
    changed_order_keys: set[str],
    target: date,
    trades: tuple[WebullPnlTrade, ...],
    matches: tuple[WebullPnlRealizedMatch, ...],
) -> tuple[date, ...]:
    """Find existing/prior dates whose complete FIFO economics changed."""
    if previous is None:
        return ()
    prior_snapshot_dates = {
        date.fromisoformat(snapshot.date)
        for snapshot in previous.daily_snapshots
    }
    affected = {
        item for item in prior_snapshot_dates
        if _date_economic_signature(
            target=item,
            trades=previous.trades,
            matches=previous.realized_matches,
        ) != _date_economic_signature(
            target=item,
            trades=trades,
            matches=matches,
        )
    }
    current_by_key = {order.order_key: order for order in current_orders}
    for key in changed_order_keys:
        order = current_by_key.get(key)
        if order is None or order.side != "SELL":
            continue
        sell_date = _ny_datetime(order.filled_at).date()
        if sell_date < target:
            affected.add(sell_date)
    return tuple(sorted(affected))


def _economic_state(state: WebullPnlLedgerState) -> WebullPnlLedgerState:
    """Remove acquisition-only timestamps for safe replay idempotency."""
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    return replace(
        state,
        generation=0,
        verified_at=epoch,
        daily_snapshots=tuple(
            replace(snapshot, verified_at=epoch)
            for snapshot in state.daily_snapshots
        ),
    )


def build_webull_pnl_state(
    *, previous: WebullPnlLedgerState | None, broker: WebullPnlBrokerSnapshot,
    history_start_date: str, target_date: str, final_mark: bool,
    previews: tuple[dict, ...] = (),
) -> WebullPnlLedgerState:
    """Rebuild deterministic long-equity FIFO gross P&L from broker snapshots."""
    if not isinstance(broker, WebullPnlBrokerSnapshot):
        raise _error("MALFORMED_BROKER_EVIDENCE")
    try:
        history_start = date.fromisoformat(history_start_date)
        target = date.fromisoformat(target_date)
        broker_start = date.fromisoformat(broker.history_start_date)
        broker_end = date.fromisoformat(broker.history_end_date)
    except (TypeError, ValueError) as error:
        raise _error("MALFORMED_BROKER_EVIDENCE") from error
    if (
        target < history_start or broker_start != history_start
        or broker_end <= target
    ):
        raise _error("MALFORMED_BROKER_EVIDENCE")
    observed = _ny_datetime(broker.observed_at)
    orders = _validated_orders(broker.orders)
    if any(order.filled_at > broker.observed_at.astimezone(UTC) for order in orders):
        raise _error("MALFORMED_BROKER_EVIDENCE")
    positions = _position_map(broker.positions)
    changed_order_keys = _compare_previous(previous, orders)
    events = _fill_events(previous, orders, broker.observed_at)
    lots: list[dict[str, object]] = []
    matches: list[WebullPnlRealizedMatch] = []
    sequences: dict[str, int] = {}
    for event in events:
        if event.side == "BUY":
            lots.append({"event": event, "remaining": event.quantity})
            continue
        remaining_sell = event.quantity
        for lot in lots:
            if remaining_sell <= _EPSILON:
                break
            buy = lot["event"]
            remaining = float(lot["remaining"])
            if buy.symbol != event.symbol or remaining <= _EPSILON:
                continue
            quantity = round(min(remaining, remaining_sell), 6)
            sequence = sequences.get(event.order_key, 0) + 1
            sequences[event.order_key] = sequence
            unrounded_cost = quantity * buy.price
            unrounded_proceeds = quantity * event.price
            cost = round(unrounded_cost, 2)
            proceeds = round(unrounded_proceeds, 2)
            matches.append(WebullPnlRealizedMatch(
                match_key=sha256(f"{buy.order_key}|{event.order_key}|{sequence}".encode()).hexdigest()[:24],
                buy_order_key=buy.order_key, sell_order_key=event.order_key,
                symbol=event.symbol, buy_time=buy.filled_at, sell_time=event.filled_at,
                quantity=quantity, buy_price=buy.price, sell_price=event.price,
                gross_cost=cost, gross_proceeds=proceeds,
                gross_realized_pnl=round(proceeds - cost, 2),
                return_pct=round(
                    (unrounded_proceeds - unrounded_cost)
                    / unrounded_cost * 100,
                    2,
                ),
            ))
            lot["remaining"] = round(remaining - quantity, 6)
            remaining_sell = round(remaining_sell - quantity, 6)
        if remaining_sell > _EPSILON:
            raise _error("UNMATCHED_SELL_INVENTORY")
    calculated: dict[str, float] = {}
    for lot in lots:
        remaining = float(lot["remaining"])
        if remaining > _EPSILON:
            event = lot["event"]
            calculated[event.symbol] = round(calculated.get(event.symbol, 0) + remaining, 6)
    for symbol in set(calculated) | set(positions):
        if abs(calculated.get(symbol, 0.0) - positions.get(symbol, WebullPnlPositionSnapshot(symbol, 0, 1, 0)).quantity) > _EPSILON:
            raise _error("BROKER_POSITION_MISMATCH")
    observed_date = observed.date()
    missed = target < observed_date
    quote_available = target == observed_date
    orders_by_key = {order.order_key: order for order in orders}
    trades: list[WebullPnlTrade] = []
    for lot in lots:
        event = lot["event"]
        remaining = float(lot["remaining"])
        trade_matches = [match for match in matches if match.buy_order_key == event.order_key]
        realized = round(sum(match.gross_realized_pnl for match in trade_matches), 2)
        if remaining <= _EPSILON:
            status, closed_at = "CLOSED", trade_matches[-1].sell_time
        elif not trade_matches:
            status, closed_at = "OPEN", None
        else:
            status, closed_at = "PARTIALLY CLOSED", None
        market_price = None if remaining <= _EPSILON or not quote_available else positions[event.symbol].market_price
        unrealized = 0.0 if remaining <= _EPSILON else None if market_price is None else round(remaining * (market_price - event.price), 2)
        preview_status, strategy, fibonacci, stop = match_webull_buy_to_preview(
            orders_by_key[event.source_order_key], previews
        )
        trades.append(WebullPnlTrade(
            trade_key=event.order_key, symbol=event.symbol, status=status,
            opened_at=event.filled_at, closed_at=closed_at, initial_quantity=event.quantity,
            remaining_quantity=round(max(remaining, 0.0), 6), buy_price=event.price,
            last_sell_price=None if not trade_matches else trade_matches[-1].sell_price,
            market_price=market_price, gross_realized_pnl=realized,
            gross_unrealized_pnl=unrealized, strategy_name=strategy,
            fibonacci_target=fibonacci, stop_price=stop, preview_match_status=preview_status,
        ))
    generation = 1 if previous is None else previous.generation + 1
    snapshots = [] if previous is None else list(previous.daily_snapshots)
    final_now = final_mark and target == observed_date and observed.timetz().replace(tzinfo=None) >= time(16, 0)
    previous_target = [snapshot for snapshot in snapshots if snapshot.date == target.isoformat()]
    corrected_dates = _affected_snapshot_dates(
        previous=previous,
        current_orders=orders,
        changed_order_keys=changed_order_keys,
        target=target,
        trades=tuple(trades),
        matches=tuple(matches),
    )
    for corrected_date in corrected_dates:
        snapshots.append(_daily_snapshot(
            target=corrected_date,
            generation=generation,
            broker=broker,
            trades=tuple(trades),
            matches=tuple(matches),
            marked=(final_now and corrected_date == target),
            previous=previous,
            corrected=True,
            current_orders=orders,
            changed_order_keys=frozenset(changed_order_keys),
        ))
    if (
        (final_now or (final_mark and missed))
        and target not in corrected_dates
        and not previous_target
    ):
        snapshots.append(_daily_snapshot(
            target=target, generation=generation, broker=broker, trades=tuple(trades),
            matches=tuple(matches), marked=final_now, previous=previous, corrected=False,
        ))
    open_lots = tuple(WebullPnlOpenLot(
        buy_order_key=lot["event"].order_key, symbol=lot["event"].symbol,
        opened_at=lot["event"].filled_at, initial_quantity=lot["event"].quantity,
        remaining_quantity=round(float(lot["remaining"]), 6), buy_price=lot["event"].price,
    ) for lot in lots if float(lot["remaining"]) > _EPSILON)
    return WebullPnlLedgerState(
        generation=generation, verified_at=broker.observed_at.astimezone(UTC),
        history_start_date=history_start.isoformat(), history_end_date=broker.history_end_date,
        orders=orders, open_lots=open_lots, realized_matches=tuple(matches),
        trades=tuple(trades), daily_snapshots=tuple(snapshots),
    )


class WebullPnlReconciler:
    """Store-backed, read-only Webull P&L reconciliation service."""

    def __init__(
        self, *, store: WebullPnlLedgerStore, broker_reader: WebullPnlBrokerReader,
        history_start_date: str, preview_store: WebullPreviewStore | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not callable(clock):
            raise ValueError("PNL_RECONCILER_CLOCK_INVALID")
        self.store = store
        self.broker_reader = broker_reader
        self.history_start_date = date.fromisoformat(history_start_date)
        self.preview_store = preview_store
        self.clock = clock

    def _previews(self, broker: WebullPnlBrokerSnapshot) -> tuple[dict, ...]:
        del broker
        if self.preview_store is None:
            return ()
        return self.preview_store.load_previews()

    @staticmethod
    def _review_required(
        *, previous: WebullPnlLedgerState | None, error: Exception,
    ) -> WebullPnlReconciliationResult:
        return WebullPnlReconciliationResult(
            False,
            "REVIEW_REQUIRED",
            previous,
            None,
            diagnostic_code=_diagnostic_code(error),
        )

    def reconcile(self, *, target_date: str, final_mark: bool) -> WebullPnlReconciliationResult:
        previous: WebullPnlLedgerState | None = None
        try:
            previous = self.store.load()
            target = date.fromisoformat(target_date)
            broker = self.broker_reader.get_snapshot(
                start_date=self.history_start_date.isoformat(),
                end_date=(target + timedelta(days=1)).isoformat(),
            )
            next_state = build_webull_pnl_state(
                previous=previous, broker=broker,
                history_start_date=self.history_start_date.isoformat(),
                target_date=target.isoformat(), final_mark=final_mark,
                previews=self._previews(broker),
            )
            if (
                previous is not None
                and _economic_state(next_state) == _economic_state(previous)
            ):
                daily = (
                    previous.daily_snapshots[-1]
                    if final_mark and previous.daily_snapshots
                    and previous.daily_snapshots[-1].date == target_date
                    else None
                )
                return WebullPnlReconciliationResult(
                    True,
                    "VERIFIED",
                    previous,
                    daily,
                )
            committed = self.store.commit(
                next_state,
                expected_generation=None if previous is None else previous.generation,
            )
        except (
            ValueError, WebullPnlBrokerError, WebullPnlLedgerError,
            WebullPnlReconciliationError, WebullPreviewStoreError,
        ) as error:
            return self._review_required(previous=previous, error=error)
        daily = (
            committed.daily_snapshots[-1]
            if final_mark and committed.daily_snapshots
            and committed.daily_snapshots[-1].date == target_date else None
        )
        return WebullPnlReconciliationResult(
            True,
            "VERIFIED",
            committed,
            daily,
            appended_daily_snapshots=tuple(
                snapshot for snapshot in committed.daily_snapshots
                if snapshot.generation == committed.generation
            ),
        )
