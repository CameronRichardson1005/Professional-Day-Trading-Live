from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite

from .webull_live_order_store import (
    WebullLiveOrderRecord,
    WebullLiveOrderStoreError,
)
from .webull_order_status_client import (
    WebullBrokerOrderStatus,
    WebullOrderStatusError,
)


class WebullOrderReconciliationError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class WebullOrderReconciliationResult:
    client_order_id: str
    symbol: str
    previous_state: str
    current_state: str
    outcome: str


_STATUS_FAILURE_CODES = frozenset(
    {
        "ORDER_DETAIL_ACCOUNT_INVALID",
        "ORDER_DETAIL_CLIENT_ORDER_ID_MISMATCH",
        "ORDER_DETAIL_CREDENTIALS_MISSING",
        "ORDER_DETAIL_FILLED_PRICE_CONTRADICTS_QUANTITY",
        "ORDER_DETAIL_FILLED_PRICE_INVALID",
        "ORDER_DETAIL_FILLED_QUANTITY_EXCEEDS_TOTAL",
        "ORDER_DETAIL_FILLED_QUANTITY_INVALID",
        "ORDER_DETAIL_FILLED_QUANTITY_MISMATCH",
        "ORDER_DETAIL_HTTP_ERROR",
        "ORDER_DETAIL_INVALID_JSON",
        "ORDER_DETAIL_INVALID_SHAPE",
        "ORDER_DETAIL_LIMIT_PRICE_INVALID",
        "ORDER_DETAIL_ORDER_COUNT_INVALID",
        "ORDER_DETAIL_REQUEST_FAILED",
        "ORDER_DETAIL_REQUIRED_FIELD_MISSING",
        "ORDER_DETAIL_TOTAL_QUANTITY_INVALID",
        "ORDER_DETAIL_UNSUPPORTED_COMBO",
        "ORDER_DETAIL_UNSUPPORTED_ENTRUST_TYPE",
        "ORDER_DETAIL_UNSUPPORTED_INSTRUMENT_TYPE",
        "ORDER_DETAIL_UNSUPPORTED_ORDER_TYPE",
        "ORDER_DETAIL_UNSUPPORTED_SIDE",
        "ORDER_DETAIL_UNSUPPORTED_STATUS",
    }
)
_STORE_RECONCILIATION_FAILURE_CODES = frozenset(
    {
        "ORDER_BROKER_ID_MISMATCH",
        "ORDER_FILL_PRICE_INVALID",
        "ORDER_FILL_QUANTITY_DECREASED",
        "ORDER_FILL_QUANTITY_INVALID",
        "ORDER_FILL_STATE_INVALID",
        "ORDER_STATE_INVALID",
        "ORDER_STATE_TRANSITION_INVALID",
    }
)


class WebullOrderReconciler:
    def __init__(self, *, store, status_client, clock=None) -> None:
        self.store = store
        self.status_client = status_client
        self.clock = clock or (lambda: datetime.now(UTC))

    def reconcile_one(
        self,
        client_order_id: str,
    ) -> WebullOrderReconciliationResult:
        record = self._require_reconcilable_record(client_order_id)

        try:
            status = self.status_client.get_order_status(client_order_id)
        except WebullOrderStatusError as error:
            reason = (
                error.code
                if error.code in _STATUS_FAILURE_CODES
                else "ORDER_DETAIL_REQUEST_FAILED"
            )
            return self._manual_review(record, reason)
        except Exception:
            return self._manual_review(
                record,
                "ORDER_DETAIL_REQUEST_FAILED",
            )

        try:
            self._verify_identity(record, status)
        except (AttributeError, TypeError, ValueError):
            return self._manual_review(
                record,
                "BROKER_ORDER_IDENTITY_MISMATCH",
            )
        except WebullOrderReconciliationError as error:
            return self._manual_review(record, error.code)

        checked_at = self._safe_checked_at(record)
        if checked_at is None:
            return self._result(
                record,
                record,
                "MANUAL_REVIEW_REQUIRED",
            )

        try:
            updated = self.store.record_reconciliation(
                client_order_id,
                state=status.local_state,
                broker_order_id=status.broker_order_id,
                filled_quantity=status.filled_quantity,
                filled_price=status.filled_price,
                checked_at=checked_at,
            )
        except WebullLiveOrderStoreError as error:
            code = str(error)
            if code in {
                "LIVE_ORDER_STORE_UNAVAILABLE",
                "ORDER_INTENT_NOT_TRACKED",
            }:
                raise
            reason = (
                code
                if code in _STORE_RECONCILIATION_FAILURE_CODES
                else "BROKER_ORDER_STATUS_INVALID"
            )
            return self._manual_review(
                record,
                reason,
                checked_at=checked_at,
            )

        return self._result(record, updated, "RECONCILED")

    def reconcile_all(self) -> list[WebullOrderReconciliationResult]:
        return [
            self._reconcile_isolated(record)
            for record in self.store.reconcilable()
        ]

    def _require_reconcilable_record(
        self,
        client_order_id: str,
    ) -> WebullLiveOrderRecord:
        record = self.store.get(client_order_id)
        if record is None:
            raise WebullOrderReconciliationError(
                "ORDER_INTENT_NOT_TRACKED"
            )
        if record.state == "RESERVED":
            raise WebullOrderReconciliationError(
                "ORDER_INTENT_NOT_BROKER_ELIGIBLE"
            )
        return record

    @staticmethod
    def _verify_identity(
        record: WebullLiveOrderRecord,
        status: WebullBrokerOrderStatus,
    ) -> None:
        try:
            total_quantity = float(status.total_quantity)
            limit_price = (
                None
                if status.limit_price is None
                else float(status.limit_price)
            )
        except (TypeError, ValueError):
            raise WebullOrderReconciliationError(
                "BROKER_ORDER_IDENTITY_MISMATCH"
            ) from None

        mismatch = (
            status.client_order_id != record.client_order_id
            or not isinstance(status.symbol, str)
            or status.symbol.strip().upper() != record.symbol
            or not isinstance(status.side, str)
            or status.side.strip().upper() != record.side
            or not isfinite(total_quantity)
            or total_quantity != float(record.quantity)
            or not isinstance(status.instrument_type, str)
            or status.instrument_type.strip().upper() != "EQUITY"
            or not isinstance(status.order_type, str)
            or status.order_type.strip().upper() != "LIMIT"
            or (
                limit_price is not None
                and (
                    not isfinite(limit_price)
                    or round(limit_price, 4)
                    != round(record.limit_price, 4)
                )
            )
        )
        if mismatch:
            raise WebullOrderReconciliationError(
                "BROKER_ORDER_IDENTITY_MISMATCH"
            )

    def _safe_checked_at(
        self,
        record: WebullLiveOrderRecord,
    ) -> datetime | None:
        try:
            checked_at = self.clock()
            if not isinstance(checked_at, datetime):
                return None
            if checked_at.tzinfo is None or checked_at.utcoffset() is None:
                return None
            normalized = checked_at.astimezone(UTC)
        except Exception:
            return None
        if normalized < record.updated_at:
            return None
        return normalized

    def _manual_review(
        self,
        record: WebullLiveOrderRecord,
        reason: str,
        *,
        checked_at: datetime | None = None,
    ) -> WebullOrderReconciliationResult:
        safe_checked_at = checked_at or self._safe_checked_at(record)
        if safe_checked_at is None:
            return self._result(
                record,
                record,
                "MANUAL_REVIEW_REQUIRED",
            )

        try:
            updated = self.store.record_failure(
                record.client_order_id,
                reason=reason,
                checked_at=safe_checked_at,
            )
        except WebullLiveOrderStoreError as error:
            if str(error) == "ORDER_TIMESTAMP_INVALID":
                return self._result(
                    record,
                    record,
                    "MANUAL_REVIEW_REQUIRED",
                )
            raise
        return self._result(
            record,
            updated,
            "MANUAL_REVIEW_REQUIRED",
        )

    def _reconcile_isolated(
        self,
        record: WebullLiveOrderRecord,
    ) -> WebullOrderReconciliationResult:
        try:
            return self.reconcile_one(record.client_order_id)
        except WebullOrderReconciliationError:
            return self._result(
                record,
                record,
                "MANUAL_REVIEW_REQUIRED",
            )

    @staticmethod
    def _result(
        previous: WebullLiveOrderRecord,
        current: WebullLiveOrderRecord,
        outcome: str,
    ) -> WebullOrderReconciliationResult:
        return WebullOrderReconciliationResult(
            client_order_id=previous.client_order_id,
            symbol=previous.symbol,
            previous_state=previous.state,
            current_state=current.state,
            outcome=outcome,
        )
