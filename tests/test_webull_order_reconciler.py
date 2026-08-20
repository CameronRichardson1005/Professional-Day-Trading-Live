from datetime import UTC, date, datetime, timedelta

import pytest

from trading_bot.webull_live_order_store import (
    WebullLiveOrderStore,
    WebullOrderIntent,
)
from trading_bot.webull_order_reconciler import (
    WebullOrderReconciler,
    WebullOrderReconciliationError,
)
from trading_bot.webull_order_status_client import (
    WebullBrokerOrderStatus,
    WebullOrderStatusError,
)


CREATED_AT = datetime(2026, 8, 20, 14, 0, tzinfo=UTC)
ATTEMPTED_AT = datetime(2026, 8, 20, 14, 1, tzinfo=UTC)
EXISTING_CHECKED_AT = datetime(2026, 8, 20, 14, 2, tzinfo=UTC)
CHECKED_AT = datetime(2026, 8, 20, 14, 3, tzinfo=UTC)


class FakeStatusClient:
    def __init__(self, result=None, error=None, results=None):
        self.result = result
        self.error = error
        self.results = results
        self.calls = []

    def get_order_status(self, client_order_id):
        self.calls.append(client_order_id)
        if self.results is not None:
            result = self.results[client_order_id]
            if isinstance(result, Exception):
                raise result
            return result
        if self.error is not None:
            raise self.error
        return self.result


def intent(**overrides):
    values = {
        "strategy_name": "MANIPULATION_OPENING_15M",
        "trading_date": date(2026, 8, 20),
        "symbol": "OPEN",
        "side": "BUY",
        "quantity": 10,
        "limit_price": 4.25,
    }
    values.update(overrides)
    return WebullOrderIntent(**values)


def status(**overrides):
    values = {
        "client_order_id": "ctd0513ef8a5718647898bebc8c6c57e",
        "broker_order_id": "broker-1",
        "symbol": "OPEN",
        "side": "BUY",
        "local_state": "SUBMITTED",
        "instrument_type": "EQUITY",
        "order_type": "LIMIT",
        "total_quantity": 10.0,
        "filled_quantity": 0.0,
        "filled_price": None,
        "limit_price": 4.25,
    }
    values.update(overrides)
    return WebullBrokerOrderStatus(**values)


def tracked_store(tmp_path, *, state):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    record = store.reserve(intent(), now=CREATED_AT)
    if state == "RESERVED":
        return store, record

    record = store.mark_submission_unknown(
        record.client_order_id,
        now=ATTEMPTED_AT,
    )
    if state == "SUBMISSION_UNKNOWN":
        return store, record

    filled_quantity = {
        "SUBMITTED": 0.0,
        "PARTIAL_FILLED": 4.0,
        "FILLED": 10.0,
        "CANCELLED": 0.0,
        "FAILED": 0.0,
    }[state]
    record = store.record_reconciliation(
        record.client_order_id,
        state=state,
        broker_order_id="broker-1",
        filled_quantity=filled_quantity,
        filled_price=4.24 if filled_quantity else None,
        checked_at=EXISTING_CHECKED_AT,
    )
    return store, record


def result_for(record, **overrides):
    values = {
        "client_order_id": record.client_order_id,
        "broker_order_id": record.broker_order_id or "broker-1",
        "symbol": record.symbol,
        "side": record.side,
        "local_state": "SUBMITTED",
        "instrument_type": "EQUITY",
        "order_type": "LIMIT",
        "total_quantity": float(record.quantity),
        "filled_quantity": 0.0,
        "filled_price": None,
        "limit_price": record.limit_price,
    }
    values.update(overrides)
    return WebullBrokerOrderStatus(**values)


def reconcile(tmp_path, *, state, broker_status):
    store, record = tracked_store(tmp_path, state=state)
    client = FakeStatusClient(broker_status(record))
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=client,
        clock=lambda: CHECKED_AT,
    )
    return store, record, reconciler.reconcile_one(record.client_order_id)


ALLOWED_TRANSITIONS = [
    ("SUBMISSION_UNKNOWN", "SUBMITTED", 0.0, None),
    ("SUBMISSION_UNKNOWN", "PARTIAL_FILLED", 4.0, 4.24),
    ("SUBMISSION_UNKNOWN", "FILLED", 10.0, 4.24),
    ("SUBMISSION_UNKNOWN", "CANCELLED", 0.0, None),
    ("SUBMISSION_UNKNOWN", "FAILED", 0.0, None),
    ("SUBMITTED", "SUBMITTED", 0.0, None),
    ("SUBMITTED", "PARTIAL_FILLED", 4.0, 4.24),
    ("SUBMITTED", "FILLED", 10.0, 4.24),
    ("SUBMITTED", "CANCELLED", 0.0, None),
    ("SUBMITTED", "FAILED", 0.0, None),
    ("PARTIAL_FILLED", "PARTIAL_FILLED", 4.0, 4.24),
    ("PARTIAL_FILLED", "FILLED", 10.0, 4.24),
    ("PARTIAL_FILLED", "CANCELLED", 4.0, 4.24),
    ("PARTIAL_FILLED", "FAILED", 4.0, 4.24),
    ("FILLED", "FILLED", 10.0, 4.24),
    ("CANCELLED", "CANCELLED", 0.0, None),
    ("FAILED", "FAILED", 0.0, None),
]


@pytest.mark.parametrize(
    ("previous_state", "current_state", "filled_quantity", "filled_price"),
    ALLOWED_TRANSITIONS,
)
def test_literal_allowed_transition_matrix(
    tmp_path,
    previous_state,
    current_state,
    filled_quantity,
    filled_price,
):
    store, record, result = reconcile(
        tmp_path,
        state=previous_state,
        broker_status=lambda tracked: result_for(
            tracked,
            local_state=current_state,
            filled_quantity=filled_quantity,
            filled_price=filled_price,
        ),
    )

    assert result.previous_state == previous_state
    assert result.current_state == current_state
    assert result.outcome == "RECONCILED"
    persisted = store.get(record.client_order_id)
    assert persisted.state == current_state
    assert persisted.filled_quantity == filled_quantity


FORBIDDEN_TRANSITIONS = [
    ("PARTIAL_FILLED", "SUBMITTED", 0.0, None),
    ("FILLED", "SUBMITTED", 0.0, None),
    ("FILLED", "PARTIAL_FILLED", 4.0, 4.24),
    ("FILLED", "CANCELLED", 10.0, 4.24),
    ("FILLED", "FAILED", 10.0, 4.24),
    ("CANCELLED", "SUBMITTED", 0.0, None),
    ("CANCELLED", "PARTIAL_FILLED", 4.0, 4.24),
    ("CANCELLED", "FILLED", 10.0, 4.24),
    ("CANCELLED", "FAILED", 0.0, None),
    ("FAILED", "SUBMITTED", 0.0, None),
    ("FAILED", "PARTIAL_FILLED", 4.0, 4.24),
    ("FAILED", "FILLED", 10.0, 4.24),
    ("FAILED", "CANCELLED", 0.0, None),
]


@pytest.mark.parametrize(
    ("previous_state", "broker_state", "filled_quantity", "filled_price"),
    FORBIDDEN_TRANSITIONS,
)
def test_literal_regression_and_terminal_mutation_matrix_fails_closed(
    tmp_path,
    previous_state,
    broker_state,
    filled_quantity,
    filled_price,
):
    store, record, result = reconcile(
        tmp_path,
        state=previous_state,
        broker_status=lambda tracked: result_for(
            tracked,
            local_state=broker_state,
            filled_quantity=filled_quantity,
            filled_price=filled_price,
        ),
    )

    assert result.previous_state == previous_state
    assert result.current_state == previous_state
    assert result.outcome == "MANUAL_REVIEW_REQUIRED"
    persisted = store.get(record.client_order_id)
    assert persisted.state == previous_state
    assert persisted.failure_reason == "ORDER_STATE_TRANSITION_INVALID"


def test_partial_fill_reconciles_tracked_unknown_order(tmp_path):
    store, record = tracked_store(tmp_path, state="SUBMISSION_UNKNOWN")
    client = FakeStatusClient(
        status(
            local_state="PARTIAL_FILLED",
            total_quantity=10.0,
            filled_quantity=4.0,
            filled_price=4.24,
        )
    )
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=client,
        clock=lambda: CHECKED_AT,
    )

    result = reconciler.reconcile_one(record.client_order_id)

    assert result.previous_state == "SUBMISSION_UNKNOWN"
    assert result.current_state == "PARTIAL_FILLED"
    assert result.outcome == "RECONCILED"
    assert store.get(record.client_order_id).filled_quantity == 4.0


def test_untracked_id_makes_no_webull_call(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    client = FakeStatusClient(status())
    reconciler = WebullOrderReconciler(store=store, status_client=client)

    with pytest.raises(
        WebullOrderReconciliationError,
        match="ORDER_INTENT_NOT_TRACKED",
    ):
        reconciler.reconcile_one("ctd22222222222222222222222222222")

    assert client.calls == []


def test_reserved_id_makes_no_webull_call(tmp_path):
    store, record = tracked_store(tmp_path, state="RESERVED")
    client = FakeStatusClient(status())
    reconciler = WebullOrderReconciler(store=store, status_client=client)

    with pytest.raises(
        WebullOrderReconciliationError,
        match="ORDER_INTENT_NOT_BROKER_ELIGIBLE",
    ):
        reconciler.reconcile_one(record.client_order_id)

    assert client.calls == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("client_order_id", "ctd22222222222222222222222222222"),
        ("symbol", "RIVN"),
        ("side", "SELL"),
        ("total_quantity", 11.0),
        ("instrument_type", "OPTION"),
        ("order_type", "MARKET"),
        ("limit_price", 4.2501),
    ],
)
def test_identity_mismatch_preserves_state(tmp_path, field, value):
    store, record = tracked_store(tmp_path, state="SUBMITTED")
    client = FakeStatusClient(status(**{field: value}))
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=client,
        clock=lambda: CHECKED_AT,
    )

    result = reconciler.reconcile_one(record.client_order_id)

    assert result.current_state == "SUBMITTED"
    assert result.outcome == "MANUAL_REVIEW_REQUIRED"
    persisted = store.get(record.client_order_id)
    assert persisted.state == "SUBMITTED"
    assert persisted.failure_reason == "BROKER_ORDER_IDENTITY_MISMATCH"


def test_missing_optional_broker_limit_price_is_accepted(tmp_path):
    store, record = tracked_store(tmp_path, state="SUBMISSION_UNKNOWN")
    client = FakeStatusClient(status(limit_price=None))
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=client,
        clock=lambda: CHECKED_AT,
    )

    result = reconciler.reconcile_one(record.client_order_id)

    assert result.outcome == "RECONCILED"
    assert result.current_state == "SUBMITTED"


@pytest.mark.parametrize(
    ("overrides", "failure_reason"),
    [
        (
            {
                "local_state": "PARTIAL_FILLED",
                "filled_quantity": 3.0,
                "filled_price": 4.24,
            },
            "ORDER_FILL_QUANTITY_DECREASED",
        ),
        (
            {
                "local_state": "PARTIAL_FILLED",
                "filled_quantity": 11.0,
                "filled_price": 4.24,
            },
            "ORDER_FILL_QUANTITY_INVALID",
        ),
        (
            {
                "local_state": "FILLED",
                "filled_quantity": 9.0,
                "filled_price": 4.24,
            },
            "ORDER_FILL_STATE_INVALID",
        ),
    ],
)
def test_fill_violations_preserve_state(
    tmp_path,
    overrides,
    failure_reason,
):
    store, record = tracked_store(tmp_path, state="PARTIAL_FILLED")
    client = FakeStatusClient(result_for(record, **overrides))
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=client,
        clock=lambda: CHECKED_AT,
    )

    result = reconciler.reconcile_one(record.client_order_id)

    assert result.current_state == "PARTIAL_FILLED"
    assert result.outcome == "MANUAL_REVIEW_REQUIRED"
    persisted = store.get(record.client_order_id)
    assert persisted.state == "PARTIAL_FILLED"
    assert persisted.filled_quantity == 4.0
    assert persisted.failure_reason == failure_reason


@pytest.mark.parametrize(
    ("error", "failure_reason"),
    [
        (
            WebullOrderStatusError("ORDER_DETAIL_REQUEST_FAILED"),
            "ORDER_DETAIL_REQUEST_FAILED",
        ),
        (
            WebullOrderStatusError("ORDER_DETAIL_UNSUPPORTED_STATUS"),
            "ORDER_DETAIL_UNSUPPORTED_STATUS",
        ),
        (
            RuntimeError("secret broker response"),
            "ORDER_DETAIL_REQUEST_FAILED",
        ),
    ],
)
def test_status_client_failure_is_sanitized_and_preserves_state(
    tmp_path,
    error,
    failure_reason,
):
    store, record = tracked_store(tmp_path, state="SUBMISSION_UNKNOWN")
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=FakeStatusClient(error=error),
        clock=lambda: CHECKED_AT,
    )

    result = reconciler.reconcile_one(record.client_order_id)

    assert result.current_state == "SUBMISSION_UNKNOWN"
    assert result.outcome == "MANUAL_REVIEW_REQUIRED"
    assert store.get(record.client_order_id).failure_reason == failure_reason
    assert "secret" not in str(result)


def test_repeated_identical_status_is_idempotent(tmp_path):
    store, record = tracked_store(tmp_path, state="SUBMISSION_UNKNOWN")
    client = FakeStatusClient(status())
    times = iter([CHECKED_AT, CHECKED_AT + timedelta(seconds=1)])
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=client,
        clock=lambda: next(times),
    )

    first = reconciler.reconcile_one(record.client_order_id)
    second = reconciler.reconcile_one(record.client_order_id)

    assert first.current_state == "SUBMITTED"
    assert second.current_state == "SUBMITTED"
    assert second.previous_state == "SUBMITTED"
    assert second.outcome == "RECONCILED"
    assert list(store.load()) == [record.client_order_id]


def test_naive_clock_preserves_state_without_unsafe_failure_write(tmp_path):
    store, record = tracked_store(tmp_path, state="SUBMISSION_UNKNOWN")
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=FakeStatusClient(status()),
        clock=lambda: datetime(2026, 8, 20, 14, 3),
    )

    result = reconciler.reconcile_one(record.client_order_id)

    assert result.current_state == "SUBMISSION_UNKNOWN"
    assert result.outcome == "MANUAL_REVIEW_REQUIRED"
    persisted = store.get(record.client_order_id)
    assert persisted.state == "SUBMISSION_UNKNOWN"
    assert persisted.failure_reason is None


def test_clock_exception_preserves_state_without_unsafe_failure_write(tmp_path):
    store, record = tracked_store(tmp_path, state="SUBMISSION_UNKNOWN")

    def broken_clock():
        raise RuntimeError("secret clock details")

    reconciler = WebullOrderReconciler(
        store=store,
        status_client=FakeStatusClient(status()),
        clock=broken_clock,
    )

    result = reconciler.reconcile_one(record.client_order_id)

    assert result.current_state == "SUBMISSION_UNKNOWN"
    assert result.outcome == "MANUAL_REVIEW_REQUIRED"
    assert store.get(record.client_order_id).failure_reason is None
    assert "secret" not in str(result)


def add_unknown_record(store, *, order_intent, created_at):
    record = store.reserve(order_intent, now=created_at)
    return store.mark_submission_unknown(
        record.client_order_id,
        now=created_at + timedelta(minutes=1),
    )


def batch_status(record, *, local_state="SUBMITTED"):
    return result_for(
        record,
        local_state=local_state,
        filled_quantity=0.0,
        filled_price=None,
    )


def test_batch_reconciliation_uses_deterministic_store_order(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    later = add_unknown_record(
        store,
        order_intent=intent(symbol="RIVN", limit_price=15.57),
        created_at=CREATED_AT + timedelta(seconds=2),
    )
    first = add_unknown_record(
        store,
        order_intent=intent(symbol="OPEN", limit_price=4.25),
        created_at=CREATED_AT,
    )
    middle = add_unknown_record(
        store,
        order_intent=intent(symbol="SOFI", limit_price=18.315),
        created_at=CREATED_AT + timedelta(seconds=1),
    )
    expected = [
        first.client_order_id,
        middle.client_order_id,
        later.client_order_id,
    ]
    client = FakeStatusClient(
        results={
            first.client_order_id: batch_status(first),
            middle.client_order_id: batch_status(middle),
            later.client_order_id: batch_status(later),
        }
    )
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=client,
        clock=lambda: CHECKED_AT,
    )

    results = reconciler.reconcile_all()

    assert [item.client_order_id for item in results] == expected
    assert client.calls == expected
    assert [item.outcome for item in results] == [
        "RECONCILED",
        "RECONCILED",
        "RECONCILED",
    ]


def test_batch_isolates_one_failure_and_reconciles_later_record(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    failed = add_unknown_record(
        store,
        order_intent=intent(symbol="OPEN", limit_price=4.25),
        created_at=CREATED_AT,
    )
    succeeded = add_unknown_record(
        store,
        order_intent=intent(symbol="RIVN", limit_price=15.57),
        created_at=CREATED_AT + timedelta(seconds=1),
    )
    client = FakeStatusClient(
        results={
            failed.client_order_id: WebullOrderStatusError(
                "ORDER_DETAIL_REQUEST_FAILED"
            ),
            succeeded.client_order_id: batch_status(succeeded),
        }
    )
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=client,
        clock=lambda: CHECKED_AT,
    )

    results = reconciler.reconcile_all()

    assert [item.outcome for item in results] == [
        "MANUAL_REVIEW_REQUIRED",
        "RECONCILED",
    ]
    assert store.get(failed.client_order_id).state == "SUBMISSION_UNKNOWN"
    assert store.get(failed.client_order_id).failure_reason == (
        "ORDER_DETAIL_REQUEST_FAILED"
    )
    assert store.get(succeeded.client_order_id).state == "SUBMITTED"
    assert client.calls == [
        failed.client_order_id,
        succeeded.client_order_id,
    ]
