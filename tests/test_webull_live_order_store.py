import json
import multiprocessing
import stat
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from trading_bot.webull_live_order_store import (
    WebullLiveOrderRecord,
    WebullLiveOrderStore,
    WebullLiveOrderStoreError,
    WebullOrderIntent,
    build_order_identity,
    validate_live_order_record,
)


NOW = datetime(2026, 8, 20, 14, 0, tzinfo=UTC)


def _raw_record(**overrides):
    values = {
        "idempotency_key": (
            "0513ef8a5718647898bebc8c6c57e7f1"
            "bf3a7dbae83929144edf03a52622456f"
        ),
        "client_order_id": "ctd0513ef8a5718647898bebc8c6c57e",
        "strategy_name": "MANIPULATION_OPENING_15M",
        "trading_date": "2026-08-20",
        "symbol": "OPEN",
        "side": "BUY",
        "quantity": 10,
        "limit_price": 4.25,
        "proposed_exposure": 42.5,
        "state": "RESERVED",
        "created_at": "2026-08-20T14:00:00Z",
        "updated_at": "2026-08-20T14:00:00Z",
        "broker_order_id": None,
        "filled_quantity": 0.0,
        "filled_price": None,
        "last_reconciled_at": None,
        "failure_reason": None,
    }
    values.update(overrides)
    return values


def _write_document(path, records, *, version=1):
    path.write_text(
        json.dumps({"version": version, "records": records}),
        encoding="utf-8",
    )


def _reserve_in_process(path, start, results):
    start.wait()
    try:
        reserved = WebullLiveOrderStore(Path(path)).reserve(
            intent(),
            now=NOW,
        )
    except WebullLiveOrderStoreError as error:
        results.put(str(error))
    else:
        results.put(reserved.state)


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


def test_live_order_store_rejects_new_quick_flip_intent(
    tmp_path,
):
    path = tmp_path / "live-orders.json"
    store = WebullLiveOrderStore(path)

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="RETIRED_STRATEGY",
    ):
        store.reserve(
            intent(strategy_name=" Quick_Flip "),
            now=NOW,
        )

    assert not path.exists()


def test_historical_quick_flip_live_order_remains_readable(
    tmp_path,
):
    path = tmp_path / "live-orders.json"
    retired_intent = intent(strategy_name="QUICK_FLIP")
    identity = build_order_identity(retired_intent)
    _write_document(
        path,
        [_raw_record(
            idempotency_key=identity.idempotency_key,
            client_order_id=identity.client_order_id,
            strategy_name="QUICK_FLIP",
        )],
    )

    records = WebullLiveOrderStore(path).load()

    assert records[identity.client_order_id].strategy_name == (
        "QUICK_FLIP"
    )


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


def test_reservation_is_durable_private_and_duplicate_blocking(tmp_path):
    path = tmp_path / "live-orders.json"
    store = WebullLiveOrderStore(path)
    reserved = store.reserve(intent(), now=NOW)

    assert store.get(reserved.client_order_id) == reserved
    assert WebullLiveOrderStore(path).load() == {
        reserved.client_order_id: reserved
    }
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.lock_path.stat().st_mode) == 0o600

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="DUPLICATE_ORDER_INTENT",
    ):
        WebullLiveOrderStore(path).reserve(intent(), now=NOW)


def test_manipulation_reservation_blocks_changed_quantity_for_symbol_date(
    tmp_path,
):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    store.reserve(
        intent(
            strategy_name=" manipulation_opening_15m ",
            symbol=" open ",
        ),
        now=NOW,
    )

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="DUPLICATE_ORDER_INTENT",
    ):
        store.reserve(intent(quantity=11), now=NOW)


def test_manipulation_reservation_blocks_changed_price_for_symbol_date(
    tmp_path,
):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    store.reserve(intent(), now=NOW)

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="DUPLICATE_ORDER_INTENT",
    ):
        store.reserve(intent(limit_price=4.3), now=NOW)


def test_terminal_manipulation_record_still_blocks_symbol_date(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    reserved = store.reserve(intent(), now=NOW)
    unknown = store.mark_submission_unknown(
        reserved.client_order_id,
        now=NOW + timedelta(seconds=1),
    )
    store.record_reconciliation(
        unknown.client_order_id,
        state="CANCELLED",
        broker_order_id="broker-1",
        filled_quantity=0.0,
        filled_price=None,
        checked_at=NOW + timedelta(seconds=2),
    )

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="DUPLICATE_ORDER_INTENT",
    ):
        store.reserve(intent(quantity=11), now=NOW + timedelta(seconds=3))


def test_other_strategy_can_reserve_changed_quantity_for_symbol_date(
    tmp_path,
):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    first = store.reserve(
        intent(strategy_name="RESEARCH_ALPHA"),
        now=NOW,
    )
    second = store.reserve(
        intent(strategy_name="RESEARCH_ALPHA", quantity=11),
        now=NOW + timedelta(seconds=1),
    )

    assert first.client_order_id != second.client_order_id
    assert len(store.load()) == 2


def test_atomic_replace_has_no_fallible_post_replace_permission_step(
    monkeypatch,
    tmp_path,
):
    path = tmp_path / "live-orders.json"

    def fail_chmod(*_args, **_kwargs):
        raise OSError("post-replace chmod must not run")

    monkeypatch.setattr(
        "trading_bot.webull_live_order_store.os.chmod",
        fail_chmod,
    )

    reserved = WebullLiveOrderStore(path).reserve(intent(), now=NOW)

    assert reserved.state == "RESERVED"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_corrupt_store_is_not_overwritten(tmp_path):
    path = tmp_path / "live-orders.json"
    path.write_text("not-json", encoding="utf-8")

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="LIVE_ORDER_STORE_UNAVAILABLE",
    ):
        WebullLiveOrderStore(path).reserve(intent(), now=NOW)

    assert path.read_text(encoding="utf-8") == "not-json"


def test_invalid_utf8_store_is_not_overwritten(tmp_path):
    path = tmp_path / "live-orders.json"
    path.write_bytes(b'{"version": 1, "records": [\xff]}')
    original = path.read_bytes()

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="LIVE_ORDER_STORE_UNAVAILABLE",
    ):
        WebullLiveOrderStore(path).reserve(intent(), now=NOW)

    assert path.read_bytes() == original


def test_reserved_record_can_only_mark_submission_unknown(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    reserved = store.reserve(intent(), now=NOW)
    unknown = store.mark_submission_unknown(
        reserved.client_order_id,
        now=NOW + timedelta(seconds=1),
    )

    assert unknown.state == "SUBMISSION_UNKNOWN"
    assert unknown.updated_at > reserved.updated_at


def test_concurrent_reservations_have_exactly_one_winner(tmp_path):
    context = multiprocessing.get_context("spawn")
    start = context.Event()
    results = context.Queue()
    path = tmp_path / "live-orders.json"
    processes = [
        context.Process(
            target=_reserve_in_process,
            args=(str(path), start, results),
        )
        for _ in range(2)
    ]

    try:
        for process in processes:
            process.start()
        start.set()
        outcomes = sorted(results.get(timeout=10) for _ in processes)
        for process in processes:
            process.join(timeout=10)
        assert outcomes == ["DUPLICATE_ORDER_INTENT", "RESERVED"]
        assert [process.exitcode for process in processes] == [0, 0]
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)


def test_unsupported_document_version_fails_closed(tmp_path):
    path = tmp_path / "live-orders.json"
    _write_document(path, [_raw_record()], version=2)

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="LIVE_ORDER_STORE_UNAVAILABLE",
    ):
        WebullLiveOrderStore(path).load()


def test_duplicate_client_order_ids_fail_closed(tmp_path):
    path = tmp_path / "live-orders.json"
    raw = _raw_record()
    _write_document(path, [raw, deepcopy(raw)])

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="LIVE_ORDER_STORE_UNAVAILABLE",
    ):
        WebullLiveOrderStore(path).load()


def test_duplicate_idempotency_keys_fail_closed(tmp_path):
    path = tmp_path / "live-orders.json"
    second = _raw_record(
        client_order_id="ctd22222222222222222222222222222"
    )
    _write_document(path, [_raw_record(), second])

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="LIVE_ORDER_STORE_UNAVAILABLE",
    ):
        WebullLiveOrderStore(path).load()


def test_normalized_duplicate_client_ids_block_mutation_without_overwrite(
    tmp_path,
):
    path = tmp_path / "live-orders.json"
    duplicate = _raw_record(
        client_order_id=" ctd0513ef8a5718647898bebc8c6c57e",
        idempotency_key=(
            "0513ef8a5718647898bebc8c6c57e7f1"
            "bf3a7dbae83929144edf03a52622456f "
        ),
    )
    _write_document(path, [_raw_record(), duplicate])
    original = path.read_bytes()

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="LIVE_ORDER_STORE_UNAVAILABLE",
    ):
        WebullLiveOrderStore(path).reserve(
            intent(symbol="SOFI"),
            now=NOW,
        )

    assert path.read_bytes() == original


def test_normalized_duplicate_idempotency_keys_block_without_overwrite(
    tmp_path,
):
    path = tmp_path / "live-orders.json"
    duplicate = _raw_record(
        client_order_id="ctd0513ef8a5718647898bebc8c6c57e ",
        idempotency_key=(
            " 0513ef8a5718647898bebc8c6c57e7f1"
            "bf3a7dbae83929144edf03a52622456f"
        ),
    )
    _write_document(path, [_raw_record(), duplicate])
    original = path.read_bytes()

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="LIVE_ORDER_STORE_UNAVAILABLE",
    ):
        WebullLiveOrderStore(path).record_failure(
            "ctd0513ef8a5718647898bebc8c6c57e",
            reason="BROKER_TIMEOUT",
            checked_at=NOW + timedelta(seconds=1),
        )

    assert path.read_bytes() == original


def test_incomplete_record_fails_closed(tmp_path):
    path = tmp_path / "live-orders.json"
    raw = _raw_record()
    del raw["state"]
    _write_document(path, [raw])

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="LIVE_ORDER_STORE_UNAVAILABLE",
    ):
        WebullLiveOrderStore(path).load()


def test_changed_immutable_identity_field_fails_closed(tmp_path):
    path = tmp_path / "live-orders.json"
    _write_document(path, [_raw_record(symbol="RIVN")])

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="LIVE_ORDER_STORE_UNAVAILABLE",
    ):
        WebullLiveOrderStore(path).load()


def test_reserved_record_rejects_direct_broker_reconciliation(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    reserved = store.reserve(intent(), now=NOW)

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="ORDER_STATE_TRANSITION_INVALID",
    ):
        store.record_reconciliation(
            reserved.client_order_id,
            state="SUBMITTED",
            broker_order_id="broker-1",
            filled_quantity=0.0,
            filled_price=None,
            checked_at=NOW + timedelta(seconds=1),
        )


def test_reconciliation_rejects_state_rollback(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    reserved = store.reserve(intent(), now=NOW)
    unknown = store.mark_submission_unknown(
        reserved.client_order_id,
        now=NOW + timedelta(seconds=1),
    )
    submitted = store.record_reconciliation(
        unknown.client_order_id,
        state="SUBMITTED",
        broker_order_id="broker-1",
        filled_quantity=0.0,
        filled_price=None,
        checked_at=NOW + timedelta(seconds=2),
    )
    partial = store.record_reconciliation(
        submitted.client_order_id,
        state="PARTIAL_FILLED",
        broker_order_id="broker-1",
        filled_quantity=4.0,
        filled_price=4.24,
        checked_at=NOW + timedelta(seconds=3),
    )

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="ORDER_STATE_TRANSITION_INVALID",
    ):
        store.record_reconciliation(
            partial.client_order_id,
            state="SUBMITTED",
            broker_order_id="broker-1",
            filled_quantity=4.0,
            filled_price=4.24,
            checked_at=NOW + timedelta(seconds=4),
        )

    assert store.get(partial.client_order_id) == partial


def test_reconciliation_rejects_decreasing_fills(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    reserved = store.reserve(intent(), now=NOW)
    unknown = store.mark_submission_unknown(
        reserved.client_order_id,
        now=NOW + timedelta(seconds=1),
    )
    partial = store.record_reconciliation(
        unknown.client_order_id,
        state="PARTIAL_FILLED",
        broker_order_id="broker-1",
        filled_quantity=4.0,
        filled_price=4.24,
        checked_at=NOW + timedelta(seconds=2),
    )

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="ORDER_FILL_QUANTITY_DECREASED",
    ):
        store.record_reconciliation(
            partial.client_order_id,
            state="PARTIAL_FILLED",
            broker_order_id="broker-1",
            filled_quantity=3.0,
            filled_price=4.24,
            checked_at=NOW + timedelta(seconds=3),
        )

    assert store.get(partial.client_order_id) == partial


def test_reconciliation_rejects_changed_broker_order_identity(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    reserved = store.reserve(intent(), now=NOW)
    unknown = store.mark_submission_unknown(
        reserved.client_order_id,
        now=NOW + timedelta(seconds=1),
    )
    submitted = store.record_reconciliation(
        unknown.client_order_id,
        state="SUBMITTED",
        broker_order_id="broker-1",
        filled_quantity=0.0,
        filled_price=None,
        checked_at=NOW + timedelta(seconds=2),
    )

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="ORDER_BROKER_ID_MISMATCH",
    ):
        store.record_reconciliation(
            submitted.client_order_id,
            state="SUBMITTED",
            broker_order_id="broker-2",
            filled_quantity=0.0,
            filled_price=None,
            checked_at=NOW + timedelta(seconds=3),
        )


def test_terminal_state_can_repeat_but_cannot_change(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    reserved = store.reserve(intent(), now=NOW)
    unknown = store.mark_submission_unknown(
        reserved.client_order_id,
        now=NOW + timedelta(seconds=1),
    )
    cancelled = store.record_reconciliation(
        unknown.client_order_id,
        state="CANCELLED",
        broker_order_id="broker-1",
        filled_quantity=0.0,
        filled_price=None,
        checked_at=NOW + timedelta(seconds=2),
    )
    repeated = store.record_reconciliation(
        cancelled.client_order_id,
        state="CANCELLED",
        broker_order_id="broker-1",
        filled_quantity=0.0,
        filled_price=None,
        checked_at=NOW + timedelta(seconds=3),
    )

    assert repeated.state == "CANCELLED"
    assert repeated.last_reconciled_at == NOW + timedelta(seconds=3)

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="ORDER_STATE_TRANSITION_INVALID",
    ):
        store.record_reconciliation(
            repeated.client_order_id,
            state="FAILED",
            broker_order_id="broker-1",
            filled_quantity=0.0,
            filled_price=None,
            checked_at=NOW + timedelta(seconds=4),
        )

    assert store.get(repeated.client_order_id) == repeated


def test_record_failure_changes_only_failure_metadata(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    reserved = store.reserve(intent(), now=NOW)
    unknown = store.mark_submission_unknown(
        reserved.client_order_id,
        now=NOW + timedelta(seconds=1),
    )
    failed_check = NOW + timedelta(seconds=2)

    updated = store.record_failure(
        unknown.client_order_id,
        reason=" broker_timeout ",
        checked_at=failed_check,
    )

    assert updated == WebullLiveOrderRecord(
        **{
            **unknown.__dict__,
            "updated_at": failed_check,
            "last_reconciled_at": failed_check,
            "failure_reason": "BROKER_TIMEOUT",
        }
    )


def test_reconcilable_is_filtered_and_deterministically_sorted(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    later = store.reserve(
        intent(symbol="SOFI"),
        now=NOW + timedelta(seconds=2),
    )
    tie_b = store.reserve(
        intent(symbol="RIVN"),
        now=NOW,
    )
    tie_a = store.reserve(
        intent(symbol="BBAI"),
        now=NOW,
    )
    store.reserve(
        intent(symbol="PLTR"),
        now=NOW + timedelta(seconds=3),
    )

    for reserved in (later, tie_b, tie_a):
        store.mark_submission_unknown(
            reserved.client_order_id,
            now=NOW + timedelta(seconds=4),
        )

    expected = sorted(
        (tie_a, tie_b),
        key=lambda item: item.client_order_id,
    ) + [later]
    assert [item.client_order_id for item in store.reconcilable()] == [
        item.client_order_id for item in expected
    ]


def test_none_path_uses_configured_live_order_store(monkeypatch, tmp_path):
    configured = tmp_path / "configured-live-orders.json"
    monkeypatch.setattr(
        "trading_bot.config.WEBULL_LIVE_ORDER_STORE_FILE",
        configured,
    )

    store = WebullLiveOrderStore()
    store.reserve(intent(), now=NOW)

    assert store.path == configured
    assert configured.exists()
