import json
import stat
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from trading_bot.webull_protective_exit import (
    WebullProtectiveExitError,
    WebullProtectiveExitLedger,
    WebullProtectiveExitLedgerConflictError,
    WebullProtectiveExitLedgerError,
    build_webull_protective_exit_intent,
)
from trading_bot.webull_protective_exit_ownership import (
    WebullProtectiveExitOwnership,
)
from trading_bot.webull_protective_exit_trigger import (
    ProtectiveExitTrigger,
)


NOW = datetime(2026, 8, 31, 20, 0, tzinfo=UTC)


def intent(
    *,
    symbol="SOUN",
    bot_position_id="buy-key-1",
    attempt_index=0,
    cumulative_filled_quantity=0.0,
    quantity=4,
):
    ownership = WebullProtectiveExitOwnership(
        bot_position_id=bot_position_id,
        symbol=symbol,
        bot_filled_quantity=5.0,
        verified_bot_sold_quantity=(
            1.0 + cumulative_filled_quantity
        ),
        bot_remaining_quantity=(
            4.0 - cumulative_filled_quantity
        ),
        protected_quantity=3.0,
        broker_position_quantity=(
            7.0 - cumulative_filled_quantity
        ),
        safe_exit_quantity=quantity,
        observed_at=NOW - timedelta(seconds=5),
        pnl_generation=3 + attempt_index,
    )
    trigger = ProtectiveExitTrigger(
        reason="STOP",
        limit_price=6.4,
        stop_price=6.5,
        target_price=8.0,
        bar_started_at=NOW - timedelta(minutes=5),
        bar_ended_at=NOW,
    )
    return build_webull_protective_exit_intent(
        ownership=ownership,
        trigger=trigger,
        attempt_index=attempt_index,
        cumulative_filled_quantity=(
            cumulative_filled_quantity
        ),
        quantity=quantity,
        created_at=NOW,
    )


def test_missing_ledger_loads_empty_versioned_state(tmp_path):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )

    state = ledger.load()

    assert state.version == 1
    assert state.generation == 0
    assert state.parents == ()
    assert state.watermarks == ()


def test_create_parent_and_attempt_is_atomic_and_mode_0600(tmp_path):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )

    parent, attempt = ledger.create_parent_and_attempt(
        intent(),
        expected_generation=0,
    )

    assert attempt.status == "PREPARED"
    assert attempt.intent.side == "SELL"
    assert parent.attempts == (attempt,)
    assert parent.current_attempt_index == 0
    assert parent.bot_remaining_quantity == 4.0
    assert ledger.load().generation == 1
    assert stat.S_IMODE(ledger.path.stat().st_mode) == 0o600


def test_duplicate_parent_is_rejected_without_changing_bytes(tmp_path):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )
    prepared = intent()
    ledger.create_parent_and_attempt(
        prepared,
        expected_generation=0,
    )
    before = ledger.path.read_bytes()

    with pytest.raises(
        WebullProtectiveExitLedgerError,
        match="^DUPLICATE_EXIT_PARENT$",
    ):
        ledger.create_parent_and_attempt(
            prepared,
            expected_generation=1,
        )

    assert ledger.path.read_bytes() == before


def test_another_active_parent_for_symbol_is_rejected(tmp_path):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )
    ledger.create_parent_and_attempt(
        intent(),
        expected_generation=0,
    )
    other = intent(bot_position_id="buy-key-2")

    with pytest.raises(
        WebullProtectiveExitLedgerError,
        match="^ACTIVE_SELL_ALREADY_EXISTS$",
    ):
        ledger.create_parent_and_attempt(
            other,
            expected_generation=1,
        )


def test_stale_generation_is_rejected(tmp_path):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )
    ledger.create_parent_and_attempt(
        intent(),
        expected_generation=0,
    )

    with pytest.raises(
        WebullProtectiveExitLedgerConflictError,
        match="^EXIT_LEDGER_CONFLICT$",
    ):
        ledger.compare_and_swap(
            expected_generation=0,
            state=ledger.load(),
        )


def test_no_exit_watermark_advances_once(tmp_path):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )
    first_end = NOW - timedelta(minutes=5)
    second_end = NOW

    first = ledger.record_no_exit_bar(
        bot_position_id="buy-key-1",
        symbol="SOUN",
        bar_ended_at=first_end,
        expected_generation=0,
    )
    second = ledger.record_no_exit_bar(
        bot_position_id="buy-key-1",
        symbol="SOUN",
        bar_ended_at=second_end,
        expected_generation=1,
    )

    assert first.last_evaluated_bar_end == first_end
    assert second.last_evaluated_bar_end == second_end
    assert ledger.load().generation == 2

    with pytest.raises(
        WebullProtectiveExitLedgerError,
        match="^EXIT_BAR_ALREADY_APPLIED$",
    ):
        ledger.record_no_exit_bar(
            bot_position_id="buy-key-1",
            symbol="SOUN",
            bar_ended_at=second_end,
            expected_generation=2,
        )


def test_attempt_transitions_persist_monotonic_broker_truth(tmp_path):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )
    prepared = intent()
    ledger.create_parent_and_attempt(
        prepared,
        expected_generation=0,
    )

    submitting = ledger.transition_attempt(
        client_order_id=prepared.client_order_id,
        expected_status="PREPARED",
        resulting_status="SUBMITTING",
    )
    submitted = ledger.transition_attempt(
        client_order_id=prepared.client_order_id,
        expected_status="SUBMITTING",
        resulting_status="SUBMITTED",
        broker_order_id="sandbox-order-1",
        broker_status="SUBMITTED",
        filled_quantity=0,
        last_reconciled_at=NOW,
    )
    partial = ledger.transition_attempt(
        client_order_id=prepared.client_order_id,
        expected_status="SUBMITTED",
        resulting_status="PARTIALLY_FILLED",
        broker_order_id="sandbox-order-1",
        broker_status="PARTIALLY_FILLED",
        filled_quantity=2,
        average_fill_price=6.4,
        last_reconciled_at=NOW,
    )

    assert submitting.status == "SUBMITTING"
    assert submitted.broker_order_id == "sandbox-order-1"
    assert partial.filled_quantity == 2
    assert partial.average_fill_price == 6.4
    parent = ledger.load().parents[0]
    assert parent.cumulative_filled_quantity == 2
    assert parent.bot_remaining_quantity == 2


@pytest.mark.parametrize("filled_quantity", [1, 5, float("nan")])
def test_fill_regression_overflow_or_nonfinite_is_rejected(
    tmp_path,
    filled_quantity,
):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )
    prepared = intent()
    ledger.create_parent_and_attempt(
        prepared,
        expected_generation=0,
    )
    ledger.transition_attempt(
        client_order_id=prepared.client_order_id,
        expected_status="PREPARED",
        resulting_status="SUBMITTING",
    )
    ledger.transition_attempt(
        client_order_id=prepared.client_order_id,
        expected_status="SUBMITTING",
        resulting_status="PARTIALLY_FILLED",
        broker_order_id="sandbox-order-1",
        filled_quantity=2,
    )
    before = ledger.path.read_bytes()

    with pytest.raises(
        WebullProtectiveExitLedgerError,
        match="^EXIT_FILLED_QUANTITY_INVALID$",
    ):
        ledger.transition_attempt(
            client_order_id=prepared.client_order_id,
            expected_status="PARTIALLY_FILLED",
            resulting_status="PARTIALLY_FILLED",
            broker_order_id="sandbox-order-1",
            filled_quantity=filled_quantity,
        )

    assert ledger.path.read_bytes() == before


def test_broker_order_identity_cannot_change(tmp_path):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )
    prepared = intent()
    ledger.create_parent_and_attempt(
        prepared,
        expected_generation=0,
    )
    ledger.transition_attempt(
        client_order_id=prepared.client_order_id,
        expected_status="PREPARED",
        resulting_status="SUBMITTING",
    )
    ledger.transition_attempt(
        client_order_id=prepared.client_order_id,
        expected_status="SUBMITTING",
        resulting_status="SUBMITTED",
        broker_order_id="sandbox-order-1",
    )

    with pytest.raises(
        WebullProtectiveExitLedgerError,
        match="^EXIT_BROKER_IDENTITY_CHANGED$",
    ):
        ledger.transition_attempt(
            client_order_id=prepared.client_order_id,
            expected_status="SUBMITTED",
            resulting_status="SUBMITTED",
            broker_order_id="sandbox-order-2",
        )


def test_naive_reconciliation_timestamp_is_rejected_without_write(
    tmp_path,
):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )
    prepared = intent()
    ledger.create_parent_and_attempt(
        prepared,
        expected_generation=0,
    )
    ledger.transition_attempt(
        client_order_id=prepared.client_order_id,
        expected_status="PREPARED",
        resulting_status="SUBMITTING",
    )
    before = ledger.path.read_bytes()

    with pytest.raises(
        WebullProtectiveExitLedgerError,
        match="^EXIT_LEDGER_CORRUPT$",
    ):
        ledger.transition_attempt(
            client_order_id=prepared.client_order_id,
            expected_status="SUBMITTING",
            resulting_status="SUBMITTED",
            broker_order_id="sandbox-order-1",
            last_reconciled_at=NOW.replace(tzinfo=None),
        )

    assert ledger.path.read_bytes() == before


def test_full_fill_closes_parent(tmp_path):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )
    prepared = intent()
    ledger.create_parent_and_attempt(
        prepared,
        expected_generation=0,
    )
    ledger.transition_attempt(
        client_order_id=prepared.client_order_id,
        expected_status="PREPARED",
        resulting_status="SUBMITTING",
    )
    filled = ledger.transition_attempt(
        client_order_id=prepared.client_order_id,
        expected_status="SUBMITTING",
        resulting_status="FILLED",
        broker_order_id="sandbox-order-1",
        broker_status="FILLED",
        filled_quantity=4,
        average_fill_price=6.4,
        last_reconciled_at=NOW,
    )

    parent = ledger.load().parents[0]
    assert filled.status == "FILLED"
    assert parent.status == "CLOSED"
    assert parent.bot_remaining_quantity == 0


@pytest.mark.parametrize(
    "mutation",
    [
        lambda data: data.update({"unexpected": True}),
        lambda data: data.update({"version": 99}),
        lambda data: data["parents"][0].update(
            {"parent_key": "wpx-tampered"}
        ),
        lambda data: data["parents"][0]["attempts"][0].update(
            {"status": "NOT_A_STATE"}
        ),
    ],
)
def test_corrupt_schema_or_identity_fails_closed(tmp_path, mutation):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )
    ledger.create_parent_and_attempt(
        intent(),
        expected_generation=0,
    )
    data = json.loads(ledger.path.read_text(encoding="utf-8"))
    mutation(data)
    ledger.path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(
        (WebullProtectiveExitLedgerError, WebullProtectiveExitError),
    ):
        ledger.load()
