from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from trading_bot.webull_protective_exit import (
    WebullProtectiveExitError,
    build_webull_protective_exit_intent,
    protective_exit_client_order_id,
    protective_exit_parent_key,
)
from trading_bot.webull_protective_exit_ownership import (
    WebullProtectiveExitOwnership,
)
from trading_bot.webull_protective_exit_trigger import (
    ProtectiveExitTrigger,
)


NOW = datetime(2026, 8, 31, 20, 0, tzinfo=UTC)


@pytest.fixture
def ownership():
    return WebullProtectiveExitOwnership(
        bot_position_id="buy-key-1",
        symbol="SOUN",
        bot_filled_quantity=5.0,
        verified_bot_sold_quantity=1.0,
        bot_remaining_quantity=4.0,
        protected_quantity=3.0,
        broker_position_quantity=7.0,
        safe_exit_quantity=4,
        observed_at=NOW - timedelta(seconds=5),
        pnl_generation=3,
    )


@pytest.fixture
def stop_trigger():
    return ProtectiveExitTrigger(
        reason="STOP",
        limit_price=6.4,
        stop_price=6.5,
        target_price=8.0,
        bar_started_at=NOW - timedelta(minutes=5),
        bar_ended_at=NOW,
    )


def build(ownership, stop_trigger, **changes):
    values = {
        "ownership": ownership,
        "trigger": stop_trigger,
        "attempt_index": 0,
        "cumulative_filled_quantity": 0.0,
        "created_at": NOW,
    }
    values.update(changes)
    return build_webull_protective_exit_intent(**values)


def test_intent_is_deterministic_reduce_only_sell(
    ownership,
    stop_trigger,
):
    first = build(ownership, stop_trigger)
    second = build(ownership, stop_trigger)

    assert first == second
    assert first.parent_key.startswith("wpx-")
    assert first.client_order_id.startswith("wpxa-")
    assert len(first.parent_key) == 28
    assert len(first.client_order_id) == 29
    assert first.side == "SELL"
    assert first.strategy_name == "PROTECTIVE_REDUCE_ONLY_EXIT"
    assert first.quantity == 4
    assert first.limit_price == 6.4
    assert first.trigger_reason == "STOP"
    assert first.stop_price == 6.5
    assert first.target_price == 8.0


def test_broker_payload_is_limit_day_sell(
    ownership,
    stop_trigger,
):
    intent = build(ownership, stop_trigger)

    assert intent.broker_payload() == {
        "combo_type": "NORMAL",
        "client_order_id": intent.client_order_id,
        "symbol": "SOUN",
        "instrument_type": "EQUITY",
        "market": "US",
        "order_type": "LIMIT",
        "limit_price": "6.4000",
        "quantity": "4",
        "support_trading_session": "CORE",
        "side": "SELL",
        "time_in_force": "DAY",
        "entrust_type": "QTY",
    }
    assert "SHORT" not in intent.broker_payload().values()


def test_parent_identity_uses_trigger_event_not_creation_time(
    ownership,
    stop_trigger,
):
    first = build(ownership, stop_trigger, created_at=NOW)
    later = build(
        ownership,
        stop_trigger,
        created_at=NOW + timedelta(seconds=30),
    )

    assert first.parent_key == later.parent_key
    assert first.client_order_id == later.client_order_id


def test_residual_attempt_has_new_deterministic_id(
    ownership,
    stop_trigger,
):
    first = build(ownership, stop_trigger)
    residual_ownership = replace(
        ownership,
        verified_bot_sold_quantity=3.0,
        bot_remaining_quantity=2.0,
        broker_position_quantity=5.0,
        safe_exit_quantity=2,
    )
    residual = build(
        residual_ownership,
        stop_trigger,
        attempt_index=1,
        cumulative_filled_quantity=2.0,
    )

    assert residual.parent_key == first.parent_key
    assert residual.client_order_id != first.client_order_id
    assert residual.quantity == 2


@pytest.mark.parametrize("quantity", [0, -1, 1.5, True, 5])
def test_invalid_or_excess_quantity_is_rejected(
    ownership,
    stop_trigger,
    quantity,
):
    expected = (
        "EXIT_QUANTITY_EXCEEDS_OWNERSHIP"
        if quantity == 5
        else "EXIT_INTENT_INVALID"
    )

    with pytest.raises(
        WebullProtectiveExitError,
        match=f"^{expected}$",
    ):
        build(
            ownership,
            stop_trigger,
            quantity=quantity,
        )


def test_no_exit_trigger_cannot_build_sell(ownership, stop_trigger):
    no_exit = replace(
        stop_trigger,
        reason="NO_EXIT",
        limit_price=None,
    )

    with pytest.raises(
        WebullProtectiveExitError,
        match="^EXIT_INTENT_INVALID$",
    ):
        build(ownership, no_exit)


def test_internally_inconsistent_ownership_cannot_build_intent(
    ownership,
    stop_trigger,
):
    inconsistent = replace(
        ownership,
        bot_filled_quantity=6.0,
    )

    with pytest.raises(
        WebullProtectiveExitError,
        match="^EXIT_INTENT_INVALID$",
    ):
        build(inconsistent, stop_trigger)


@pytest.mark.parametrize(
    "changes",
    [
        {"attempt_index": -1},
        {"attempt_index": True},
        {"cumulative_filled_quantity": -1},
        {"cumulative_filled_quantity": float("nan")},
        {"created_at": NOW.replace(tzinfo=None)},
    ],
)
def test_invalid_attempt_evidence_is_rejected(
    ownership,
    stop_trigger,
    changes,
):
    with pytest.raises(
        WebullProtectiveExitError,
        match="^EXIT_INTENT_INVALID$",
    ):
        build(ownership, stop_trigger, **changes)


def test_naive_trigger_timestamp_is_rejected(
    ownership,
    stop_trigger,
):
    naive = replace(
        stop_trigger,
        bar_ended_at=NOW.replace(tzinfo=None),
    )

    with pytest.raises(
        WebullProtectiveExitError,
        match="^EXIT_INTENT_INVALID$",
    ):
        build(ownership, naive)


def test_tampered_parent_identity_is_rejected(
    ownership,
    stop_trigger,
):
    intent = build(ownership, stop_trigger)

    with pytest.raises(
        WebullProtectiveExitError,
        match="^EXIT_IDENTITY_INVALID$",
    ):
        replace(intent, parent_key="wpx-tampered")


def test_tampered_client_order_identity_is_rejected(
    ownership,
    stop_trigger,
):
    intent = build(ownership, stop_trigger)

    with pytest.raises(
        WebullProtectiveExitError,
        match="^EXIT_IDENTITY_INVALID$",
    ):
        replace(intent, client_order_id="wpxa-tampered")


def test_identity_functions_reject_naive_or_invalid_inputs():
    with pytest.raises(
        WebullProtectiveExitError,
        match="^EXIT_IDENTITY_INVALID$",
    ):
        protective_exit_parent_key(
            bot_position_id="buy-key-1",
            symbol="SOUN",
            trigger_reason="STOP",
            trigger_bar_end=NOW.replace(tzinfo=None),
        )

    with pytest.raises(
        WebullProtectiveExitError,
        match="^EXIT_IDENTITY_INVALID$",
    ):
        protective_exit_client_order_id(
            parent_key="wpx-parent",
            attempt_index=-1,
            cumulative_filled_quantity=0,
            quantity=1,
        )
