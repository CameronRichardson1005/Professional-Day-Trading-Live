import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from trading_bot.webull_paper_order_store import (
    WebullPaperOrderRecord,
    WebullPaperOrderStore,
    WebullPaperOrderStoreError,
)


def closed_lifecycle_record() -> WebullPaperOrderRecord:
    submitted_at = datetime(2026, 8, 21, 14, 0, tzinfo=UTC)
    filled_at = datetime(2026, 8, 21, 14, 5, tzinfo=UTC)
    closed_at = datetime(2026, 8, 21, 14, 10, tzinfo=UTC)

    return WebullPaperOrderRecord(
        paper_order_id="paper-1",
        approval_reference="approval-1",
        idempotency_key="idem-1",
        symbol="OPEN",
        side="BUY",
        quantity=10,
        limit_price=7.00,
        proposed_exposure=70.00,
        status="PAPER SUBMITTED",
        created_at=submitted_at,
        submitted_at=submitted_at,
        safety_reason="APPROVED",
        target_price=7.50,
        stop_price=6.75,
        lifecycle_status="CLOSED",
        filled_at=filled_at,
        fill_price=7.00,
        highest_price=7.50,
        lowest_price=6.95,
        mfe_pct=7.142857,
        mae_pct=-0.714286,
        closed_at=closed_at,
        exit_price=7.50,
        exit_reason="TARGET",
        realized_pnl=5.00,
        return_pct=7.142857,
        last_observed_bar_end=closed_at,
    )


def legacy_v1_payload() -> dict:
    return {
        "version": 1,
        "records": [{
            "paper_order_id": "legacy-1",
            "approval_reference": "approval-1",
            "idempotency_key": "idem-1",
            "symbol": "OPEN",
            "side": "BUY",
            "quantity": 10,
            "limit_price": 4.25,
            "proposed_exposure": 42.50,
            "status": "PAPER SUBMITTED",
            "created_at": "2026-08-06T20:00:00Z",
            "submitted_at": "2026-08-06T20:00:01Z",
            "safety_reason": "APPROVED",
        }],
    }


def test_lifecycle_prices_survive_restart(tmp_path):
    path = tmp_path / "paper-orders.json"
    store = WebullPaperOrderStore(path)

    now = datetime(
        2026,
        8,
        7,
        15,
        0,
        tzinfo=UTC,
    )

    store.add(
        WebullPaperOrderRecord(
            paper_order_id="paper-1",
            approval_reference="approval-1",
            idempotency_key="idem-1",
            symbol="OPEN",
            side="BUY",
            quantity=10,
            limit_price=4.25,
            proposed_exposure=42.50,
            status="PAPER SUBMITTED",
            created_at=now,
            submitted_at=now,
            safety_reason="APPROVED",
            target_price=4.60,
            stop_price=4.10,
            lifecycle_status="ENTRY PENDING",
        )
    )

    restarted = WebullPaperOrderStore(path)
    record = restarted.load()["paper-1"]

    assert record.target_price == 4.60
    assert record.stop_price == 4.10
    assert record.lifecycle_status == "ENTRY PENDING"


def test_observation_watermark_survives_restart(tmp_path):
    path = tmp_path / "paper-orders.json"
    store = WebullPaperOrderStore(path)
    filled_at = datetime(2026, 8, 21, 14, 5, tzinfo=UTC)
    watermark = datetime(2026, 8, 21, 14, 10, tzinfo=UTC)

    store.add(
        WebullPaperOrderRecord(
            paper_order_id="paper-1",
            approval_reference="approval-1",
            idempotency_key="idem-1",
            symbol="OPEN",
            side="BUY",
            quantity=10,
            limit_price=7.00,
            proposed_exposure=70.00,
            status="PAPER SUBMITTED",
            created_at=filled_at,
            submitted_at=filled_at,
            safety_reason="APPROVED",
            target_price=7.50,
            stop_price=6.75,
            lifecycle_status="OPEN",
            filled_at=filled_at,
            fill_price=7.00,
            highest_price=7.20,
            lowest_price=6.95,
            last_observed_bar_end=watermark,
        )
    )

    record = WebullPaperOrderStore(path).load()["paper-1"]

    assert record.last_observed_bar_end == watermark


def test_legacy_paper_order_loads_as_entry_pending(
    tmp_path,
):
    path = tmp_path / "paper-orders.json"

    path.write_text(
        json.dumps(legacy_v1_payload()),
        encoding="utf-8",
    )

    record = WebullPaperOrderStore(
        path
    ).load()["legacy-1"]

    assert record.target_price is None
    assert record.stop_price is None
    assert record.lifecycle_status == "ENTRY PENDING"
    assert record.last_observed_bar_end is None


def test_new_lifecycle_ledger_uses_version_two_envelope(
    tmp_path,
):
    path = tmp_path / "paper-orders.json"

    WebullPaperOrderStore(path).add(
        closed_lifecycle_record()
    )

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == 2
    assert (
        payload["records"][0]["last_observed_bar_end"]
        == "2026-08-21T14:10:00Z"
    )


def test_version_one_ledger_upgrades_only_on_next_write(
    tmp_path,
):
    path = tmp_path / "paper-orders.json"
    path.write_text(
        json.dumps(legacy_v1_payload()),
        encoding="utf-8",
    )
    store = WebullPaperOrderStore(path)

    records = store.load()

    assert json.loads(
        path.read_text(encoding="utf-8")
    )["version"] == 1

    store.save(records)

    migrated = json.loads(
        path.read_text(encoding="utf-8")
    )
    assert migrated["version"] == 2
    assert (
        WebullPaperOrderStore(path)
        .load()["legacy-1"]
        .last_observed_bar_end
        is None
    )


def test_transitional_version_one_watermark_ledger_loads(
    tmp_path,
):
    path = tmp_path / "paper-orders.json"
    store = WebullPaperOrderStore(path)
    store.add(closed_lifecycle_record())
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["version"] = 1
    path.write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    record = store.load()["paper-1"]

    assert record.last_observed_bar_end == datetime(
        2026,
        8,
        21,
        14,
        10,
        tzinfo=UTC,
    )


@pytest.mark.parametrize("version", [0, 3])
def test_reader_rejects_versions_outside_migration_boundary(
    tmp_path,
    version,
):
    path = tmp_path / "paper-orders.json"
    payload = legacy_v1_payload()
    payload["version"] = version
    path.write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    with pytest.raises(
        WebullPaperOrderStoreError,
        match="Unsupported paper-order store version",
    ):
        WebullPaperOrderStore(path).load()


@pytest.mark.parametrize(
    ("watermark", "message"),
    [
        (
            datetime(2026, 8, 21, 14, 4, tzinfo=UTC),
            "last_observed_bar_end cannot precede filled_at",
        ),
        (
            datetime(2026, 8, 21, 14, 10),
            "timezone-aware",
        ),
    ],
)
def test_store_rejects_invalid_observation_watermark(
    tmp_path,
    watermark,
    message,
):
    path = tmp_path / "paper-orders.json"
    store = WebullPaperOrderStore(path)
    filled_at = datetime(2026, 8, 21, 14, 5, tzinfo=UTC)

    with pytest.raises(
        WebullPaperOrderStoreError,
        match=message,
    ):
        store.add(
            WebullPaperOrderRecord(
                paper_order_id="paper-1",
                approval_reference="approval-1",
                idempotency_key="idem-1",
                symbol="OPEN",
                side="BUY",
                quantity=10,
                limit_price=7.00,
                proposed_exposure=70.00,
                status="PAPER SUBMITTED",
                created_at=filled_at,
                submitted_at=filled_at,
                safety_reason="APPROVED",
                target_price=7.50,
                stop_price=6.75,
                lifecycle_status="OPEN",
                filled_at=filled_at,
                fill_price=7.00,
                highest_price=7.00,
                lowest_price=7.00,
                last_observed_bar_end=watermark,
            )
        )


def test_serialized_lifecycle_contains_no_secrets(
    tmp_path,
):
    path = tmp_path / "paper-orders.json"
    store = WebullPaperOrderStore(path)

    now = datetime(
        2026,
        8,
        7,
        15,
        0,
        tzinfo=UTC,
    )

    store.add(
        WebullPaperOrderRecord(
            paper_order_id="paper-1",
            approval_reference="approval-1",
            idempotency_key="idem-1",
            symbol="OPEN",
            side="BUY",
            quantity=10,
            limit_price=4.25,
            proposed_exposure=42.50,
            status="PAPER SUBMITTED",
            created_at=now,
            submitted_at=now,
            safety_reason="APPROVED",
            target_price=4.60,
            stop_price=4.10,
        )
    )

    serialized = path.read_text(
        encoding="utf-8"
    ).lower()

    assert "target_price" in serialized
    assert "stop_price" in serialized
    assert "lifecycle_status" in serialized

    assert "approval_token" not in serialized
    assert "token_hash" not in serialized
    assert "app_secret" not in serialized
    assert "account_id" not in serialized


@pytest.mark.parametrize(
    ("field_name", "non_finite_value"),
    [
        ("target_price", float("nan")),
        ("stop_price", float("inf")),
        ("fill_price", float("nan")),
        ("highest_price", float("inf")),
        ("lowest_price", float("-inf")),
        ("mfe_pct", float("nan")),
        ("mae_pct", float("inf")),
        ("exit_price", float("nan")),
        ("realized_pnl", float("inf")),
        ("return_pct", float("-inf")),
    ],
)
def test_store_rejects_non_finite_lifecycle_numbers(
    tmp_path,
    field_name,
    non_finite_value,
):
    store = WebullPaperOrderStore(
        tmp_path / "paper-orders.json"
    )

    with pytest.raises(
        WebullPaperOrderStoreError,
        match=rf"{field_name} must be finite",
    ):
        store.add(
            replace(
                closed_lifecycle_record(),
                **{field_name: non_finite_value},
            )
        )


@pytest.mark.parametrize(
    ("field_name", "non_finite_value"),
    [
        ("fill_price", float("nan")),
        ("exit_price", float("inf")),
    ],
)
def test_store_rejects_non_standard_json_numbers(
    tmp_path,
    field_name,
    non_finite_value,
):
    path = tmp_path / "paper-orders.json"
    store = WebullPaperOrderStore(path)
    store.add(closed_lifecycle_record())
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["records"][0][field_name] = non_finite_value
    path.write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    with pytest.raises(
        WebullPaperOrderStoreError,
        match="Paper-order store could not be read",
    ):
        store.load()
