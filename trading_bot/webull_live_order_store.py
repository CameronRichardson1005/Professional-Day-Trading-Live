from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from fcntl import LOCK_EX, LOCK_SH, LOCK_UN, flock
from math import isfinite
from pathlib import Path
from typing import Any, Iterator

from . import config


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
_BROKER_ORDER_STATES = frozenset(
    {
        "SUBMITTED",
        "PARTIAL_FILLED",
        "FILLED",
        "CANCELLED",
        "FAILED",
    }
)
_TERMINAL_ORDER_STATES = frozenset(
    {"FILLED", "CANCELLED", "FAILED"}
)
_RECORD_FIELDS = frozenset(
    {
        "idempotency_key",
        "client_order_id",
        "strategy_name",
        "trading_date",
        "symbol",
        "side",
        "quantity",
        "limit_price",
        "proposed_exposure",
        "state",
        "created_at",
        "updated_at",
        "broker_order_id",
        "filled_quantity",
        "filled_price",
        "last_reconciled_at",
        "failure_reason",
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


class WebullLiveOrderStore:
    def __init__(self, path: Path | str | None = None) -> None:
        configured_path = (
            config.WEBULL_LIVE_ORDER_STORE_FILE
            if path is None
            else path
        )
        self.path = Path(configured_path)
        self.lock_path = self.path.with_suffix(
            self.path.suffix + ".lock"
        )
        self.temp_path = self.path.with_suffix(
            self.path.suffix + ".tmp"
        )

    @staticmethod
    def _format_datetime(value: datetime | None) -> str | None:
        if value is None:
            return None
        normalized = _normalized_utc_datetime(
            value,
            "timestamp",
            required=True,
        )
        return normalized.isoformat().replace("+00:00", "Z")

    @staticmethod
    def _parse_datetime(
        value: Any,
        field_name: str,
        *,
        required: bool,
    ) -> datetime | None:
        if value is None and not required:
            return None
        if not isinstance(value, str) or not value:
            raise WebullLiveOrderStoreError(
                "LIVE_ORDER_STORE_UNAVAILABLE"
            )
        try:
            parsed = datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )
        except ValueError as error:
            raise WebullLiveOrderStoreError(
                "LIVE_ORDER_STORE_UNAVAILABLE"
            ) from error
        return _normalized_utc_datetime(
            parsed,
            field_name,
            required=required,
        )

    @classmethod
    def _serialize_record(
        cls,
        record: WebullLiveOrderRecord,
    ) -> dict[str, Any]:
        payload = asdict(validate_live_order_record(record))
        payload["trading_date"] = record.trading_date.isoformat()
        payload["created_at"] = cls._format_datetime(record.created_at)
        payload["updated_at"] = cls._format_datetime(record.updated_at)
        payload["last_reconciled_at"] = cls._format_datetime(
            record.last_reconciled_at
        )
        return payload

    @classmethod
    def _parse_record(cls, payload: Any) -> WebullLiveOrderRecord:
        if not isinstance(payload, dict) or set(payload) != _RECORD_FIELDS:
            raise WebullLiveOrderStoreError(
                "LIVE_ORDER_STORE_UNAVAILABLE"
            )
        trading_date = payload["trading_date"]
        if not isinstance(trading_date, str):
            raise WebullLiveOrderStoreError(
                "LIVE_ORDER_STORE_UNAVAILABLE"
            )
        try:
            parsed_date = date.fromisoformat(trading_date)
        except ValueError as error:
            raise WebullLiveOrderStoreError(
                "LIVE_ORDER_STORE_UNAVAILABLE"
            ) from error
        if parsed_date.isoformat() != trading_date:
            raise WebullLiveOrderStoreError(
                "LIVE_ORDER_STORE_UNAVAILABLE"
            )
        return validate_live_order_record(
            WebullLiveOrderRecord(
                idempotency_key=payload["idempotency_key"],
                client_order_id=payload["client_order_id"],
                strategy_name=payload["strategy_name"],
                trading_date=parsed_date,
                symbol=payload["symbol"],
                side=payload["side"],
                quantity=payload["quantity"],
                limit_price=payload["limit_price"],
                proposed_exposure=payload["proposed_exposure"],
                state=payload["state"],
                created_at=cls._parse_datetime(
                    payload["created_at"],
                    "created_at",
                    required=True,
                ),
                updated_at=cls._parse_datetime(
                    payload["updated_at"],
                    "updated_at",
                    required=True,
                ),
                broker_order_id=payload["broker_order_id"],
                filled_quantity=payload["filled_quantity"],
                filled_price=payload["filled_price"],
                last_reconciled_at=cls._parse_datetime(
                    payload["last_reconciled_at"],
                    "last_reconciled_at",
                    required=False,
                ),
                failure_reason=payload["failure_reason"],
            )
        )

    @contextmanager
    def _locked(self, *, exclusive: bool) -> Iterator[None]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(
                self.lock_path,
                os.O_RDWR | os.O_CREAT,
                0o600,
            )
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "a+b") as lock_file:
                flock(lock_file.fileno(), LOCK_EX if exclusive else LOCK_SH)
                try:
                    yield
                finally:
                    flock(lock_file.fileno(), LOCK_UN)
        except WebullLiveOrderStoreError:
            raise
        except OSError as error:
            raise WebullLiveOrderStoreError(
                "LIVE_ORDER_STORE_UNAVAILABLE"
            ) from error

    def _load_unlocked(self) -> dict[str, WebullLiveOrderRecord]:
        if not self.path.exists():
            return {}
        try:
            with self.path.open("r", encoding="utf-8") as store_file:
                payload = json.load(store_file)
            if (
                not isinstance(payload, dict)
                or set(payload) != {"version", "records"}
                or isinstance(payload["version"], bool)
                or payload["version"] != 1
                or not isinstance(payload["records"], list)
            ):
                raise WebullLiveOrderStoreError(
                    "LIVE_ORDER_STORE_UNAVAILABLE"
                )

            records: dict[str, WebullLiveOrderRecord] = {}
            idempotency_keys: set[str] = set()
            for raw_record in payload["records"]:
                record = self._parse_record(raw_record)
                if (
                    record.client_order_id in records
                    or record.idempotency_key in idempotency_keys
                ):
                    raise WebullLiveOrderStoreError(
                        "LIVE_ORDER_STORE_UNAVAILABLE"
                    )
                records[record.client_order_id] = record
                idempotency_keys.add(record.idempotency_key)
            return records
        except WebullLiveOrderStoreError as error:
            raise WebullLiveOrderStoreError(
                "LIVE_ORDER_STORE_UNAVAILABLE"
            ) from error
        except (
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            KeyError,
            TypeError,
        ) as error:
            raise WebullLiveOrderStoreError(
                "LIVE_ORDER_STORE_UNAVAILABLE"
            ) from error

    def _save_unlocked(
        self,
        records: dict[str, WebullLiveOrderRecord],
    ) -> None:
        try:
            validated: list[WebullLiveOrderRecord] = []
            idempotency_keys: set[str] = set()
            for client_order_id, raw_record in records.items():
                record = validate_live_order_record(raw_record)
                if (
                    client_order_id != record.client_order_id
                    or record.idempotency_key in idempotency_keys
                ):
                    raise WebullLiveOrderStoreError(
                        "LIVE_ORDER_STORE_UNAVAILABLE"
                    )
                idempotency_keys.add(record.idempotency_key)
                validated.append(record)

            payload = {
                "version": 1,
                "records": [
                    self._serialize_record(record)
                    for record in sorted(
                        validated,
                        key=lambda item: (
                            item.created_at,
                            item.client_order_id,
                        ),
                    )
                ],
            }
            encoded = json.dumps(
                payload,
                indent=2,
                sort_keys=True,
                allow_nan=False,
            ) + "\n"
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
        except WebullLiveOrderStoreError:
            raise
        except (OSError, TypeError, ValueError) as error:
            try:
                self.temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise WebullLiveOrderStoreError(
                "LIVE_ORDER_STORE_UNAVAILABLE"
            ) from error

    def load(self) -> dict[str, WebullLiveOrderRecord]:
        with self._locked(exclusive=False):
            return self._load_unlocked()

    def get(
        self,
        client_order_id: str,
    ) -> WebullLiveOrderRecord | None:
        with self._locked(exclusive=False):
            return self._load_unlocked().get(client_order_id)

    def reserve(
        self,
        intent: WebullOrderIntent,
        *,
        now: datetime,
    ) -> WebullLiveOrderRecord:
        normalized_strategy = " ".join(
            str(intent.strategy_name)
            .strip()
            .replace("_", " ")
            .casefold()
            .split()
        )

        if normalized_strategy == "quick flip":
            raise WebullLiveOrderStoreError(
                "RETIRED_STRATEGY"
            )

        with self._locked(exclusive=True):
            identity = build_order_identity(intent)
            record = validate_live_order_record(
                WebullLiveOrderRecord(
                    idempotency_key=identity.idempotency_key,
                    client_order_id=identity.client_order_id,
                    strategy_name=intent.strategy_name,
                    trading_date=intent.trading_date,
                    symbol=intent.symbol,
                    side=intent.side,
                    quantity=intent.quantity,
                    limit_price=float(intent.limit_price),
                    proposed_exposure=round(
                        intent.quantity * float(intent.limit_price),
                        2,
                    ),
                    state="RESERVED",
                    created_at=now,
                    updated_at=now,
                )
            )
            records = self._load_unlocked()
            if (
                identity.client_order_id in records
                or any(
                    item.idempotency_key == identity.idempotency_key
                    for item in records.values()
                )
                or (
                    record.strategy_name
                    == config.MANIPULATION_STRATEGY_NAME
                    and any(
                        item.strategy_name
                        == config.MANIPULATION_STRATEGY_NAME
                        and item.trading_date == record.trading_date
                        and item.symbol == record.symbol
                        for item in records.values()
                    )
                )
            ):
                raise WebullLiveOrderStoreError(
                    "DUPLICATE_ORDER_INTENT"
                )
            records[record.client_order_id] = record
            self._save_unlocked(records)
            return record

    def _require_record_unlocked(
        self,
        records: dict[str, WebullLiveOrderRecord],
        client_order_id: str,
    ) -> WebullLiveOrderRecord:
        record = records.get(client_order_id)
        if record is None:
            raise WebullLiveOrderStoreError("ORDER_INTENT_NOT_TRACKED")
        return record

    @staticmethod
    def _validated_update_time(
        value: datetime,
        record: WebullLiveOrderRecord,
    ) -> datetime:
        normalized = _normalized_utc_datetime(
            value,
            "updated_at",
            required=True,
        )
        if normalized < record.updated_at:
            raise WebullLiveOrderStoreError(
                "ORDER_TIMESTAMP_INVALID"
            )
        return normalized

    def mark_submission_unknown(
        self,
        client_order_id: str,
        *,
        now: datetime,
    ) -> WebullLiveOrderRecord:
        with self._locked(exclusive=True):
            records = self._load_unlocked()
            current = self._require_record_unlocked(
                records,
                client_order_id,
            )
            if current.state != "RESERVED":
                raise WebullLiveOrderStoreError(
                    "ORDER_STATE_TRANSITION_INVALID"
                )
            updated = validate_live_order_record(
                replace(
                    current,
                    state="SUBMISSION_UNKNOWN",
                    updated_at=self._validated_update_time(now, current),
                )
            )
            records[client_order_id] = updated
            self._save_unlocked(records)
            return updated

    @staticmethod
    def _transition_allowed(current_state: str, state: str) -> bool:
        if current_state == "SUBMISSION_UNKNOWN":
            return state in _BROKER_ORDER_STATES
        if current_state == "SUBMITTED":
            return state in _BROKER_ORDER_STATES
        if current_state == "PARTIAL_FILLED":
            return state in {
                "PARTIAL_FILLED",
                "FILLED",
                "CANCELLED",
                "FAILED",
            }
        if current_state in _TERMINAL_ORDER_STATES:
            return state == current_state
        return False

    def record_reconciliation(
        self,
        client_order_id: str,
        *,
        state: str,
        broker_order_id: str,
        filled_quantity: float,
        filled_price: float | None,
        checked_at: datetime,
    ) -> WebullLiveOrderRecord:
        with self._locked(exclusive=True):
            records = self._load_unlocked()
            current = self._require_record_unlocked(
                records,
                client_order_id,
            )
            normalized_state = _normalized_required_code(state, "state")
            if not self._transition_allowed(
                current.state,
                normalized_state,
            ):
                raise WebullLiveOrderStoreError(
                    "ORDER_STATE_TRANSITION_INVALID"
                )
            normalized_broker_order_id = _normalized_required_code(
                broker_order_id,
                "broker_order_id",
            )
            if current.broker_order_id not in {
                None,
                normalized_broker_order_id,
            }:
                raise WebullLiveOrderStoreError(
                    "ORDER_BROKER_ID_MISMATCH"
                )
            normalized_filled_quantity = _normalized_nonnegative_number(
                filled_quantity,
                "filled_quantity",
            )
            if normalized_filled_quantity < current.filled_quantity:
                raise WebullLiveOrderStoreError(
                    "ORDER_FILL_QUANTITY_DECREASED"
                )
            normalized_filled_price = (
                None
                if filled_price is None
                else _normalized_positive_price(
                    filled_price,
                    "filled_price",
                )
            )
            normalized_checked_at = self._validated_update_time(
                checked_at,
                current,
            )
            updated = validate_live_order_record(
                replace(
                    current,
                    state=normalized_state,
                    updated_at=normalized_checked_at,
                    broker_order_id=normalized_broker_order_id,
                    filled_quantity=normalized_filled_quantity,
                    filled_price=normalized_filled_price,
                    last_reconciled_at=normalized_checked_at,
                    failure_reason=None,
                )
            )
            records[client_order_id] = updated
            self._save_unlocked(records)
            return updated

    def record_failure(
        self,
        client_order_id: str,
        *,
        reason: str,
        checked_at: datetime,
    ) -> WebullLiveOrderRecord:
        with self._locked(exclusive=True):
            records = self._load_unlocked()
            current = self._require_record_unlocked(
                records,
                client_order_id,
            )
            normalized_checked_at = self._validated_update_time(
                checked_at,
                current,
            )
            updated = validate_live_order_record(
                replace(
                    current,
                    updated_at=normalized_checked_at,
                    last_reconciled_at=normalized_checked_at,
                    failure_reason=_normalized_required_code(
                        reason,
                        "failure_reason",
                    ),
                )
            )
            records[client_order_id] = updated
            self._save_unlocked(records)
            return updated

    def reconcilable(self) -> list[WebullLiveOrderRecord]:
        with self._locked(exclusive=False):
            records = self._load_unlocked()
        return sorted(
            (
                record
                for record in records.values()
                if record.state
                in {"SUBMISSION_UNKNOWN", "SUBMITTED", "PARTIAL_FILLED"}
            ),
            key=lambda item: (item.created_at, item.client_order_id),
        )
