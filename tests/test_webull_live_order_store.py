from datetime import UTC, date, datetime

import pytest

from trading_bot.webull_live_order_store import (
    WebullLiveOrderRecord,
    WebullLiveOrderStoreError,
    WebullOrderIntent,
    build_order_identity,
    validate_live_order_record,
)


NOW = datetime(2026, 8, 20, 14, 0, tzinfo=UTC)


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


def record(**overrides):
    identity = build_order_identity(intent())
    values = {
        "idempotency_key": identity.idempotency_key,
        "client_order_id": identity.client_order_id,
        "strategy_name": "MANIPULATION_OPENING_15M",
        "trading_date": date(2026, 8, 20),
        "symbol": "OPEN",
        "side": "BUY",
        "quantity": 10,
        "limit_price": 4.25,
        "proposed_exposure": 42.5,
        "state": "RESERVED",
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    return WebullLiveOrderRecord(**values)


def test_identity_is_deterministic_and_webull_safe():
    first = build_order_identity(intent())
    second = build_order_identity(intent(symbol="open"))

    assert first == second
    assert first.idempotency_key == (
        "0513ef8a5718647898bebc8c6c57e7f1"
        "bf3a7dbae83929144edf03a52622456f"
    )
    assert first.client_order_id == "ctd0513ef8a5718647898bebc8c6c57e"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("strategy_name", ""),
        ("symbol", ""),
        ("side", "SELL"),
        ("quantity", 0),
        ("quantity", True),
        ("limit_price", float("nan")),
        ("limit_price", float("inf")),
        ("limit_price", -1.0),
    ],
)
def test_invalid_intent_fails_closed(field, value):
    with pytest.raises(WebullLiveOrderStoreError):
        build_order_identity(intent(**{field: value}))


def test_record_rejects_inconsistent_exposure():
    with pytest.raises(
        WebullLiveOrderStoreError,
        match="ORDER_EXPOSURE_MISMATCH",
    ):
        validate_live_order_record(record(proposed_exposure=42.49))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (
            "idempotency_key",
            "0513EF8A5718647898BEBC8C6C57E7F1"
            "BF3A7DBAE83929144EDF03A52622456F",
        ),
        ("client_order_id", "CTD0513EF8A5718647898BEBC8C6C57E"),
    ],
)
def test_record_rejects_noncanonical_identity_values(field, value):
    with pytest.raises(
        WebullLiveOrderStoreError,
        match="ORDER_IDENTITY_MISMATCH",
    ):
        validate_live_order_record(record(**{field: value}))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("quantity", float("nan")),
        ("quantity", float("inf")),
        ("quantity", float("-inf")),
        ("limit_price", float("nan")),
        ("limit_price", float("inf")),
        ("limit_price", float("-inf")),
        ("proposed_exposure", float("nan")),
        ("proposed_exposure", float("inf")),
        ("proposed_exposure", float("-inf")),
        ("filled_quantity", float("nan")),
        ("filled_quantity", float("inf")),
        ("filled_quantity", float("-inf")),
        ("filled_price", float("nan")),
        ("filled_price", float("inf")),
        ("filled_price", float("-inf")),
    ],
)
def test_record_rejects_non_finite_numeric_fields(field, value):
    with pytest.raises(WebullLiveOrderStoreError):
        validate_live_order_record(record(**{field: value}))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("created_at", datetime(2026, 8, 20, 14, 0)),
        ("updated_at", datetime(2026, 8, 20, 14, 0)),
        ("last_reconciled_at", datetime(2026, 8, 20, 14, 0)),
    ],
)
def test_record_rejects_naive_timestamps(field, value):
    with pytest.raises(WebullLiveOrderStoreError):
        validate_live_order_record(record(**{field: value}))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("state", "NOT_A_STATE"),
        ("filled_quantity", -1.0),
        ("filled_quantity", 10.01),
        ("filled_price", 4.24),
        ("idempotency_key", ""),
        ("client_order_id", ""),
        ("broker_order_id", ""),
        ("failure_reason", "bad reason"),
    ],
)
def test_record_rejects_invalid_lifecycle_values(field, value):
    with pytest.raises(WebullLiveOrderStoreError):
        validate_live_order_record(record(**{field: value}))


def test_filled_record_requires_intended_quantity():
    with pytest.raises(WebullLiveOrderStoreError):
        validate_live_order_record(
            record(
                state="FILLED",
                filled_quantity=9.0,
                filled_price=4.24,
            )
        )


@pytest.mark.parametrize("state", ["RESERVED", "SUBMISSION_UNKNOWN"])
def test_pre_submission_states_cannot_claim_fills(state):
    with pytest.raises(
        WebullLiveOrderStoreError,
        match="ORDER_FILL_STATE_INVALID",
    ):
        validate_live_order_record(
            record(
                state=state,
                filled_quantity=1.0,
                filled_price=4.24,
            )
        )


def test_reserved_record_cannot_contain_a_broker_order_identifier():
    with pytest.raises(
        WebullLiveOrderStoreError,
        match="ORDER_BROKER_ID_STATE_INVALID",
    ):
        validate_live_order_record(
            record(broker_order_id="broker-1")
        )


def test_record_normalizes_identifiers_and_utc_timestamps():
    normalized = validate_live_order_record(
        record(
            strategy_name=" manipulation_opening_15m ",
            symbol=" open ",
            side=" buy ",
            state=" partial_filled ",
            broker_order_id=" broker-1 ",
            filled_quantity=1.0,
            filled_price=4.24,
            last_reconciled_at=datetime(2026, 8, 20, 14, 0, tzinfo=UTC),
            failure_reason=" BROKER_TIMEOUT ",
        )
    )

    assert normalized.strategy_name == "MANIPULATION_OPENING_15M"
    assert normalized.symbol == "OPEN"
    assert normalized.side == "BUY"
    assert normalized.state == "PARTIAL_FILLED"
    assert normalized.broker_order_id == "BROKER-1"
    assert normalized.failure_reason == "BROKER_TIMEOUT"
