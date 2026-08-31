from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from trading_bot.webull_protective_exit import (
    build_webull_protective_exit_intent,
)
from trading_bot.webull_protective_exit_broker import (
    InMemoryWebullProtectiveExitSandboxBroker,
    WebullProtectiveExitBrokerError,
)
from trading_bot.webull_protective_exit_ownership import (
    WebullProtectiveExitOwnership,
)
from trading_bot.webull_protective_exit_trigger import (
    ProtectiveExitTrigger,
)


NOW = datetime(2026, 8, 31, 20, 0, tzinfo=UTC)


def intent(*, quantity=4, bot_position_id="buy-key-1"):
    ownership = WebullProtectiveExitOwnership(
        bot_position_id=bot_position_id,
        symbol="SOUN",
        bot_filled_quantity=4,
        verified_bot_sold_quantity=0,
        bot_remaining_quantity=4,
        protected_quantity=0,
        broker_position_quantity=4,
        safe_exit_quantity=4,
        observed_at=NOW - timedelta(seconds=1),
        pnl_generation=1,
    )
    trigger = ProtectiveExitTrigger(
        reason="TARGET",
        limit_price=8.0,
        stop_price=6.5,
        target_price=8.0,
        bar_started_at=NOW - timedelta(minutes=5),
        bar_ended_at=NOW,
    )
    return build_webull_protective_exit_intent(
        ownership=ownership,
        trigger=trigger,
        attempt_index=0,
        cumulative_filled_quantity=0,
        quantity=quantity,
        created_at=NOW,
    )


def broker(*, enabled=True):
    return InMemoryWebullProtectiveExitSandboxBroker(
        execution_mode="SANDBOX",
        management_enabled=enabled,
        clock=lambda: NOW,
    )


def test_broker_rejects_non_sandbox_mode():
    with pytest.raises(
        WebullProtectiveExitBrokerError,
        match="^SANDBOX_MODE_REQUIRED$",
    ):
        InMemoryWebullProtectiveExitSandboxBroker(
            execution_mode="LIVE",
            management_enabled=True,
            clock=lambda: NOW,
        )


def test_broker_requires_separate_management_arm():
    disabled = broker(enabled=False)
    disabled.seed_position(symbol="SOUN", quantity=4)

    with pytest.raises(
        WebullProtectiveExitBrokerError,
        match="^SANDBOX_EXIT_MANAGEMENT_DISABLED$",
    ):
        disabled.place(intent())

    assert disabled.snapshot().open_orders == ()


def test_place_creates_normalized_sell_order_without_credentials():
    sandbox = broker()
    sandbox.seed_position(symbol="soun", quantity=4)

    state = sandbox.place(intent())
    snapshot = sandbox.snapshot()

    assert state.client_order_id == intent().client_order_id
    assert state.broker_order_id.startswith("sandbox-")
    assert state.symbol == "SOUN"
    assert state.side == "SELL"
    assert state.quantity == 4
    assert state.limit_price == 8.0
    assert state.filled_quantity == 0
    assert state.status == "SUBMITTED"
    assert snapshot.observed_at == NOW
    assert snapshot.open_orders == (state,)
    assert snapshot.orders_by_client_id[state.client_order_id] == state
    assert not hasattr(sandbox, "account_id")
    assert not hasattr(sandbox, "trade_client")


def test_duplicate_client_order_id_is_rejected():
    sandbox = broker()
    sandbox.seed_position(symbol="SOUN", quantity=4)
    prepared = intent()
    sandbox.place(prepared)

    with pytest.raises(
        WebullProtectiveExitBrokerError,
        match="^DUPLICATE_SANDBOX_ORDER$",
    ):
        sandbox.place(prepared)


def test_second_active_sell_for_symbol_is_rejected():
    sandbox = broker()
    sandbox.seed_position(symbol="SOUN", quantity=4)
    sandbox.place(intent(quantity=1))

    with pytest.raises(
        WebullProtectiveExitBrokerError,
        match="^SANDBOX_ACTIVE_SELL_EXISTS$",
    ):
        sandbox.place(intent(
            quantity=1,
            bot_position_id="buy-key-2",
        ))

    assert len(sandbox.snapshot().open_orders) == 1


def test_partial_fill_reduces_position_and_remains_open():
    sandbox = broker()
    sandbox.seed_position(symbol="SOUN", quantity=4)
    prepared = intent()
    sandbox.place(prepared)

    state = sandbox.simulate_fill(
        client_order_id=prepared.client_order_id,
        cumulative_filled_quantity=2,
        average_fill_price=8.01,
    )
    snapshot = sandbox.snapshot()

    assert state.status == "PARTIALLY_FILLED"
    assert state.filled_quantity == 2
    assert state.average_fill_price == 8.01
    assert snapshot.positions[0].quantity == 2
    assert snapshot.open_orders == (state,)


def test_full_fill_removes_order_and_never_shorts():
    sandbox = broker()
    sandbox.seed_position(symbol="SOUN", quantity=4)
    prepared = intent()
    sandbox.place(prepared)

    state = sandbox.simulate_fill(
        client_order_id=prepared.client_order_id,
        cumulative_filled_quantity=4,
        average_fill_price=8.0,
    )
    snapshot = sandbox.snapshot()

    assert state.status == "FILLED"
    assert snapshot.positions == ()
    assert snapshot.open_orders == ()


@pytest.mark.parametrize(
    ("method", "status"),
    [
        ("simulate_cancel", "CANCELLED"),
        ("simulate_expire", "EXPIRED"),
    ],
)
def test_terminal_cancel_or_expiration_preserves_verified_fill(
    method,
    status,
):
    sandbox = broker()
    sandbox.seed_position(symbol="SOUN", quantity=4)
    prepared = intent()
    sandbox.place(prepared)
    sandbox.simulate_fill(
        client_order_id=prepared.client_order_id,
        cumulative_filled_quantity=1,
        average_fill_price=8.0,
    )

    state = getattr(sandbox, method)(
        client_order_id=prepared.client_order_id
    )

    assert state.status == status
    assert state.filled_quantity == 1
    assert sandbox.snapshot().positions[0].quantity == 3
    assert sandbox.snapshot().open_orders == ()


@pytest.mark.parametrize("next_fill", [1, 5, float("nan")])
def test_fill_regression_overflow_or_nonfinite_is_rejected(next_fill):
    sandbox = broker()
    sandbox.seed_position(symbol="SOUN", quantity=4)
    prepared = intent()
    sandbox.place(prepared)
    sandbox.simulate_fill(
        client_order_id=prepared.client_order_id,
        cumulative_filled_quantity=2,
        average_fill_price=8.0,
    )

    with pytest.raises(
        WebullProtectiveExitBrokerError,
        match="^SANDBOX_FILL_INVALID$",
    ):
        sandbox.simulate_fill(
            client_order_id=prepared.client_order_id,
            cumulative_filled_quantity=next_fill,
            average_fill_price=8.0,
        )


def test_order_quantity_cannot_exceed_current_long_position():
    sandbox = broker()
    sandbox.seed_position(symbol="SOUN", quantity=3)

    with pytest.raises(
        WebullProtectiveExitBrokerError,
        match="^SANDBOX_REDUCE_ONLY_VIOLATION$",
    ):
        sandbox.place(intent())

    assert sandbox.snapshot().positions[0].quantity == 3


def test_unknown_order_controls_fail_closed():
    sandbox = broker()

    assert sandbox.lookup("missing") is None
    with pytest.raises(
        WebullProtectiveExitBrokerError,
        match="^SANDBOX_ORDER_NOT_FOUND$",
    ):
        sandbox.simulate_cancel(client_order_id="missing")


def test_error_records_ambiguity_without_raw_exception_text():
    error = WebullProtectiveExitBrokerError(
        "EXIT_SUBMISSION_UNKNOWN",
        ambiguous=True,
    )

    assert str(error) == "EXIT_SUBMISSION_UNKNOWN"
    assert error.ambiguous is True
