from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from math import isfinite


class WebullLiveOrderStoreError(RuntimeError):
    pass


@dataclass(frozen=True)
class WebullOrderIntent:
    strategy_name: str
    trading_date: date
    symbol: str
    side: str
    quantity: int
    limit_price: float


@dataclass(frozen=True)
class WebullOrderIdentity:
    idempotency_key: str
    client_order_id: str


@dataclass(frozen=True)
class WebullLiveOrderRecord:
    idempotency_key: str
    client_order_id: str
    strategy_name: str
    trading_date: date
    symbol: str
    side: str
    quantity: int
    limit_price: float
    proposed_exposure: float
    state: str
    created_at: datetime
    updated_at: datetime
    broker_order_id: str | None = None
    filled_quantity: float = 0.0
    filled_price: float | None = None
    last_reconciled_at: datetime | None = None
    failure_reason: str | None = None


_SAFE_CODE = re.compile(r"[A-Z0-9_:.-]+\Z")
_LIVE_ORDER_STATES = frozenset(
    {
        "RESERVED",
        "SUBMISSION_UNKNOWN",
        "SUBMITTED",
        "PARTIAL_FILLED",
        "FILLED",
        "CANCELLED",
        "FAILED",
    }
)


def _normalized_required_code(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise WebullLiveOrderStoreError(
            f"{field_name} must be a non-empty string."
        )

    normalized = value.strip().upper()
    if not normalized or _SAFE_CODE.fullmatch(normalized) is None:
        raise WebullLiveOrderStoreError(
            f"{field_name} must be a sanitized identifier."
        )

    return normalized


def _normalized_optional_code(
    value: object,
    field_name: str,
) -> str | None:
    if value is None:
        return None

    return _normalized_required_code(value, field_name)


def _required_string(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WebullLiveOrderStoreError(
            f"{field_name} must be a non-empty string."
        )

    return value.strip()


def _normalized_positive_price(value: object, field_name: str) -> float:
    if isinstance(value, bool):
        raise WebullLiveOrderStoreError(
            f"{field_name} must be a positive finite number."
        )

    try:
        normalized = float(value)
    except (TypeError, ValueError) as error:
        raise WebullLiveOrderStoreError(
            f"{field_name} must be a positive finite number."
        ) from error

    if not isfinite(normalized) or normalized <= 0:
        raise WebullLiveOrderStoreError(
            f"{field_name} must be a positive finite number."
        )

    return normalized


def _normalized_nonnegative_number(
    value: object,
    field_name: str,
) -> float:
    if isinstance(value, bool):
        raise WebullLiveOrderStoreError(
            f"{field_name} must be a non-negative finite number."
        )

    try:
        normalized = float(value)
    except (TypeError, ValueError) as error:
        raise WebullLiveOrderStoreError(
            f"{field_name} must be a non-negative finite number."
        ) from error

    if not isfinite(normalized) or normalized < 0:
        raise WebullLiveOrderStoreError(
            f"{field_name} must be a non-negative finite number."
        )

    return normalized


def _normalized_quantity(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise WebullLiveOrderStoreError(
            "quantity must be an integer above zero."
        )

    return value


def _normalized_trading_date(value: object) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise WebullLiveOrderStoreError(
            "trading_date must be a date."
        )

    return value


def _normalized_utc_datetime(
    value: object,
    field_name: str,
    *,
    required: bool,
) -> datetime | None:
    if value is None and not required:
        return None

    if not isinstance(value, datetime) or value.tzinfo is None:
        raise WebullLiveOrderStoreError(
            f"{field_name} must be UTC-aware."
        )

    try:
        offset = value.utcoffset()
    except ValueError as error:
        raise WebullLiveOrderStoreError(
            f"{field_name} must be UTC-aware."
        ) from error

    if offset is None:
        raise WebullLiveOrderStoreError(
            f"{field_name} must be UTC-aware."
        )

    return value.astimezone(UTC)


def build_order_identity(intent: WebullOrderIntent) -> WebullOrderIdentity:
    strategy_name = _normalized_required_code(
        intent.strategy_name,
        "strategy_name",
    )
    trading_date = _normalized_trading_date(intent.trading_date)
    symbol = _normalized_required_code(intent.symbol, "symbol")
    side = _normalized_required_code(intent.side, "side")
    quantity = _normalized_quantity(intent.quantity)
    limit_price = _normalized_positive_price(
        intent.limit_price,
        "limit_price",
    )

    if side != "BUY":
        raise WebullLiveOrderStoreError("side must be BUY.")

    canonical = "|".join(
        [
            "v1",
            strategy_name,
            trading_date.isoformat(),
            symbol,
            "BUY",
            str(quantity),
            f"{limit_price:.4f}",
        ]
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return WebullOrderIdentity(
        idempotency_key=digest,
        client_order_id="ctd" + digest[:29],
    )


def validate_live_order_record(
    record: WebullLiveOrderRecord,
) -> WebullLiveOrderRecord:
    strategy_name = _normalized_required_code(
        record.strategy_name,
        "strategy_name",
    )
    trading_date = _normalized_trading_date(record.trading_date)
    symbol = _normalized_required_code(record.symbol, "symbol")
    side = _normalized_required_code(record.side, "side")
    quantity = _normalized_quantity(record.quantity)
    limit_price = _normalized_positive_price(
        record.limit_price,
        "limit_price",
    )
    proposed_exposure = _normalized_positive_price(
        record.proposed_exposure,
        "proposed_exposure",
    )
    state = _normalized_required_code(record.state, "state")
    created_at = _normalized_utc_datetime(
        record.created_at,
        "created_at",
        required=True,
    )
    updated_at = _normalized_utc_datetime(
        record.updated_at,
        "updated_at",
        required=True,
    )
    last_reconciled_at = _normalized_utc_datetime(
        record.last_reconciled_at,
        "last_reconciled_at",
        required=False,
    )
    broker_order_id = _normalized_optional_code(
        record.broker_order_id,
        "broker_order_id",
    )
    failure_reason = _normalized_optional_code(
        record.failure_reason,
        "failure_reason",
    )
    filled_quantity = _normalized_nonnegative_number(
        record.filled_quantity,
        "filled_quantity",
    )
    filled_price = (
        None
        if record.filled_price is None
        else _normalized_positive_price(
            record.filled_price,
            "filled_price",
        )
    )

    identity = build_order_identity(
        WebullOrderIntent(
            strategy_name=strategy_name,
            trading_date=trading_date,
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=limit_price,
        )
    )
    idempotency_key = _required_string(
        record.idempotency_key,
        "idempotency_key",
    )
    client_order_id = _required_string(
        record.client_order_id,
        "client_order_id",
    )

    if idempotency_key != identity.idempotency_key:
        raise WebullLiveOrderStoreError("ORDER_IDENTITY_MISMATCH")

    if client_order_id != identity.client_order_id:
        raise WebullLiveOrderStoreError("ORDER_IDENTITY_MISMATCH")

    if round(quantity * limit_price, 2) != proposed_exposure:
        raise WebullLiveOrderStoreError("ORDER_EXPOSURE_MISMATCH")

    if state not in _LIVE_ORDER_STATES:
        raise WebullLiveOrderStoreError("ORDER_STATE_INVALID")

    if filled_quantity > quantity:
        raise WebullLiveOrderStoreError("ORDER_FILL_QUANTITY_INVALID")

    if filled_price is not None and filled_quantity == 0:
        raise WebullLiveOrderStoreError("ORDER_FILL_PRICE_INVALID")

    if (
        state in {"RESERVED", "SUBMISSION_UNKNOWN"}
        and filled_quantity != 0
    ):
        raise WebullLiveOrderStoreError("ORDER_FILL_STATE_INVALID")

    if state == "RESERVED" and broker_order_id is not None:
        raise WebullLiveOrderStoreError(
            "ORDER_BROKER_ID_STATE_INVALID"
        )

    if state == "SUBMITTED" and filled_quantity != 0:
        raise WebullLiveOrderStoreError("ORDER_FILL_STATE_INVALID")

    if state == "PARTIAL_FILLED" and not 0 < filled_quantity < quantity:
        raise WebullLiveOrderStoreError("ORDER_FILL_STATE_INVALID")

    if state == "FILLED" and filled_quantity != quantity:
        raise WebullLiveOrderStoreError("ORDER_FILL_STATE_INVALID")

    if updated_at < created_at:
        raise WebullLiveOrderStoreError("ORDER_TIMESTAMP_INVALID")

    if last_reconciled_at is not None and (
        last_reconciled_at < created_at
        or last_reconciled_at > updated_at
    ):
        raise WebullLiveOrderStoreError("ORDER_TIMESTAMP_INVALID")

    return replace(
        record,
        idempotency_key=identity.idempotency_key,
        client_order_id=identity.client_order_id,
        strategy_name=strategy_name,
        trading_date=trading_date,
        symbol=symbol,
        side=side,
        quantity=quantity,
        limit_price=limit_price,
        proposed_exposure=proposed_exposure,
        state=state,
        created_at=created_at,
        updated_at=updated_at,
        broker_order_id=broker_order_id,
        filled_quantity=filled_quantity,
        filled_price=filled_price,
        last_reconciled_at=last_reconciled_at,
        failure_reason=failure_reason,
    )
