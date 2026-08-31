from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from trading_bot.webull_paper_lifecycle import CompletedBar
from trading_bot.webull_account_parser import ParsedWebullPosition
from trading_bot.webull_pnl_ledger import (
    WebullPnlLedgerState,
    WebullPnlTrade,
)
from trading_bot.webull_pnl_reconciler import (
    WebullPnlReconciliationResult,
)
from trading_bot.webull_protective_exit import (
    WebullProtectiveExitLedger,
    build_webull_protective_exit_intent,
)
from trading_bot.webull_protective_exit_broker import (
    InMemoryWebullProtectiveExitSandboxBroker,
    WebullProtectiveExitBrokerError,
)
from trading_bot.webull_protective_exit_manager import (
    WebullProtectiveExitManagerError,
    WebullSandboxProtectiveExitManager,
)
from trading_bot.webull_protective_exit_ownership import (
    WebullProtectiveExitOwnership,
)
from trading_bot.webull_protective_exit_trigger import (
    ProtectiveExitTrigger,
)


NOW = datetime(2026, 8, 31, 20, 10, tzinfo=UTC)


def completed_bar(*, high=7.9, low=6.6, open_price=7.0, minute=0):
    ended_at = NOW - timedelta(minutes=10 - minute)
    return CompletedBar(
        symbol="SOUN",
        started_at=ended_at - timedelta(minutes=5),
        ended_at=ended_at,
        open_price=open_price,
        high_price=high,
        low_price=low,
        close_price=7.2,
    )


NO_EXIT_BAR = completed_bar()
TARGET_BAR = completed_bar(high=8.0)
STOP_BAR = completed_bar(low=6.4)
NEW_TARGET_BAR = completed_bar(high=8.1, minute=5)


def reconciliation(*, observed_at=NOW, remaining=4.0):
    selected = WebullPnlTrade(
        trade_key="buy-key-1",
        symbol="SOUN",
        status="OPEN",
        opened_at=NOW - timedelta(days=1),
        closed_at=None,
        initial_quantity=4.0,
        remaining_quantity=remaining,
        buy_price=7.0,
        last_sell_price=None,
        market_price=7.2,
        gross_realized_pnl=0.0,
        gross_unrealized_pnl=0.8,
        strategy_name="QUICK_FLIP",
        fibonacci_target=8.0,
        stop_price=6.5,
        preview_match_status="MATCHED",
    )
    state = WebullPnlLedgerState(
        generation=1,
        verified_at=observed_at,
        history_start_date="2026-08-01",
        history_end_date="2026-08-31",
        orders=(),
        open_lots=(),
        realized_matches=(),
        trades=(selected,),
        daily_snapshots=(),
    )
    return WebullPnlReconciliationResult(
        verified=True,
        outcome="VERIFIED",
        state=state,
        daily_snapshot=None,
        observed_at=observed_at,
    )


def sandbox(*, clock=lambda: NOW, enabled=True):
    value = InMemoryWebullProtectiveExitSandboxBroker(
        execution_mode="SANDBOX",
        management_enabled=enabled,
        clock=clock,
    )
    value.seed_position(symbol="SOUN", quantity=4)
    return value


def manager(tmp_path, broker=None):
    selected_broker = sandbox() if broker is None else broker
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )
    value = WebullSandboxProtectiveExitManager(
        broker=selected_broker,
        ledger=ledger,
        clock=lambda: NOW,
        whole_symbol_protection=frozenset(),
        protected_quantities={},
    )
    return value, selected_broker, ledger


def test_manager_rejects_non_sandbox_boundary(tmp_path):
    class LiveBoundary:
        execution_mode = "LIVE"
        management_enabled = True

    with pytest.raises(
        WebullProtectiveExitManagerError,
        match="^SANDBOX_MODE_REQUIRED$",
    ):
        manager(tmp_path, broker=LiveBoundary())


def test_process_requires_management_arm_before_ledger_write(tmp_path):
    selected = sandbox(enabled=False)
    value, _, ledger = manager(tmp_path, broker=selected)

    with pytest.raises(
        WebullProtectiveExitManagerError,
        match="^SANDBOX_EXIT_MANAGEMENT_DISABLED$",
    ):
        value.process(
            reconciliation=reconciliation(),
            bot_position_id="buy-key-1",
            completed_bar=TARGET_BAR,
        )

    assert ledger.load().generation == 0


def test_no_exit_bar_advances_watermark_once(tmp_path):
    value, selected, ledger = manager(tmp_path)

    first = value.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=NO_EXIT_BAR,
    )

    assert first.code == "NO_EXIT"
    assert first.changed is True
    assert ledger.load().watermarks[0].last_evaluated_bar_end == (
        NO_EXIT_BAR.ended_at
    )
    assert selected.place_calls == ()

    with pytest.raises(
        WebullProtectiveExitManagerError,
        match="^EXIT_BAR_ALREADY_APPLIED$",
    ):
        value.process(
            reconciliation=reconciliation(),
            bot_position_id="buy-key-1",
            completed_bar=NO_EXIT_BAR,
        )


def test_intent_is_submitting_before_sandbox_place(tmp_path):
    ledger = WebullProtectiveExitLedger(
        tmp_path / "exits.json",
        clock=lambda: NOW,
    )

    class InspectingBroker(
        InMemoryWebullProtectiveExitSandboxBroker
    ):
        def place(self, prepared):
            state = ledger.load()
            assert state.parents[0].attempts[0].status == "SUBMITTING"
            return super().place(prepared)

    selected = InspectingBroker(
        execution_mode="SANDBOX",
        management_enabled=True,
        clock=lambda: NOW,
    )
    selected.seed_position(symbol="SOUN", quantity=4)
    value = WebullSandboxProtectiveExitManager(
        broker=selected,
        ledger=ledger,
        clock=lambda: NOW,
        whole_symbol_protection=frozenset(),
        protected_quantities={},
    )

    outcome = value.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=STOP_BAR,
    )

    assert outcome.code == "EXIT_SUBMITTED"
    assert ledger.load().parents[0].attempts[0].status == "SUBMITTED"


def test_successful_target_submits_exactly_once(tmp_path):
    value, selected, ledger = manager(tmp_path)

    outcome = value.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=TARGET_BAR,
    )

    assert outcome.code == "EXIT_SUBMITTED"
    assert outcome.changed is True
    assert outcome.attempt_status == "SUBMITTED"
    assert len(selected.place_calls) == 1
    stored = ledger.load().parents[0].attempts[0]
    assert stored.intent.trigger_reason == "TARGET"
    assert stored.intent.limit_price == 8.0


def test_working_order_is_not_duplicated_on_new_bar(tmp_path):
    value, selected, _ = manager(tmp_path)
    value.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=TARGET_BAR,
    )

    outcome = value.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=NEW_TARGET_BAR,
    )

    assert outcome.code == "ACTIVE_SELL_ALREADY_EXISTS"
    assert outcome.changed is False
    assert len(selected.place_calls) == 1


def test_partial_fill_is_reconciled_before_new_bar(tmp_path):
    value, selected, ledger = manager(tmp_path)
    first = value.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=TARGET_BAR,
    )
    selected.simulate_fill(
        client_order_id=first.client_order_id,
        cumulative_filled_quantity=2,
        average_fill_price=8.0,
    )

    outcome = value.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=NEW_TARGET_BAR,
    )

    assert outcome.code == "EXIT_RECONCILED"
    assert outcome.attempt_status == "PARTIALLY_FILLED"
    assert len(selected.place_calls) == 1
    assert ledger.load().parents[0].cumulative_filled_quantity == 2


def test_external_open_sell_blocks_new_attempt(tmp_path):
    selected = sandbox()
    external_ownership = WebullProtectiveExitOwnership(
        bot_position_id="external-buy",
        symbol="SOUN",
        bot_filled_quantity=4,
        verified_bot_sold_quantity=0,
        bot_remaining_quantity=4,
        protected_quantity=0,
        broker_position_quantity=4,
        safe_exit_quantity=1,
        observed_at=NOW,
        pnl_generation=1,
    )
    trigger = ProtectiveExitTrigger(
        reason="TARGET",
        limit_price=9.0,
        stop_price=6.0,
        target_price=9.0,
        bar_started_at=TARGET_BAR.started_at,
        bar_ended_at=TARGET_BAR.ended_at,
    )
    selected.place(build_webull_protective_exit_intent(
        ownership=external_ownership,
        trigger=trigger,
        attempt_index=0,
        cumulative_filled_quantity=0,
        quantity=1,
        created_at=NOW,
    ))
    value, _, ledger = manager(tmp_path, broker=selected)

    with pytest.raises(
        WebullProtectiveExitManagerError,
        match="^ACTIVE_SELL_ALREADY_EXISTS$",
    ):
        value.process(
            reconciliation=reconciliation(),
            bot_position_id="buy-key-1",
            completed_bar=TARGET_BAR,
        )

    assert ledger.load().generation == 0
    assert len(selected.place_calls) == 1


def test_stale_broker_snapshot_blocks_before_intent(tmp_path):
    selected = sandbox(
        clock=lambda: NOW - timedelta(seconds=61)
    )
    value, _, ledger = manager(tmp_path, broker=selected)

    with pytest.raises(
        WebullProtectiveExitManagerError,
        match="^EXIT_SNAPSHOT_STALE$",
    ):
        value.process(
            reconciliation=reconciliation(),
            bot_position_id="buy-key-1",
            completed_bar=TARGET_BAR,
        )

    assert ledger.load().generation == 0


def test_ambiguous_submission_is_durable_and_never_retried(tmp_path):
    class TimeoutBroker(
        InMemoryWebullProtectiveExitSandboxBroker
    ):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.attempts = 0

        def place(self, prepared):
            self.attempts += 1
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_TIMEOUT",
                ambiguous=True,
            )

    selected = TimeoutBroker(
        execution_mode="SANDBOX",
        management_enabled=True,
        clock=lambda: NOW,
    )
    selected.seed_position(symbol="SOUN", quantity=4)
    value, _, ledger = manager(tmp_path, broker=selected)

    with pytest.raises(
        WebullProtectiveExitManagerError,
        match="^EXIT_SUBMISSION_UNKNOWN$",
    ):
        value.process(
            reconciliation=reconciliation(),
            bot_position_id="buy-key-1",
            completed_bar=TARGET_BAR,
        )

    assert selected.attempts == 1
    assert ledger.load().parents[0].attempts[0].status == (
        "SUBMISSION_UNKNOWN"
    )

    outcome = value.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=NEW_TARGET_BAR,
    )
    assert outcome.code == "EXIT_SUBMISSION_UNKNOWN"
    assert selected.attempts == 1


def test_explicit_broker_rejection_is_recorded(tmp_path):
    class RejectingBroker(
        InMemoryWebullProtectiveExitSandboxBroker
    ):
        def place(self, prepared):
            raise WebullProtectiveExitBrokerError(
                "SANDBOX_REJECTED",
                ambiguous=False,
            )

    selected = RejectingBroker(
        execution_mode="SANDBOX",
        management_enabled=True,
        clock=lambda: NOW,
    )
    selected.seed_position(symbol="SOUN", quantity=4)
    value, _, ledger = manager(tmp_path, broker=selected)

    with pytest.raises(
        WebullProtectiveExitManagerError,
        match="^EXIT_SUBMISSION_REJECTED$",
    ):
        value.process(
            reconciliation=reconciliation(),
            bot_position_id="buy-key-1",
            completed_bar=TARGET_BAR,
        )

    assert ledger.load().parents[0].attempts[0].status == "REJECTED"


@pytest.mark.parametrize(
    "field_change",
    [
        {"symbol": "AAPL"},
        {"side": "SHORT"},
        {"quantity": 3},
        {"limit_price": 7.99},
        {"filled_quantity": 5},
    ],
)
def test_broker_mismatch_requires_review(tmp_path, field_change):
    class MismatchBroker(
        InMemoryWebullProtectiveExitSandboxBroker
    ):
        def place(self, prepared):
            state = super().place(prepared)
            return replace(state, **field_change)

    selected = MismatchBroker(
        execution_mode="SANDBOX",
        management_enabled=True,
        clock=lambda: NOW,
    )
    selected.seed_position(symbol="SOUN", quantity=4)
    value, _, ledger = manager(tmp_path, broker=selected)

    with pytest.raises(
        WebullProtectiveExitManagerError,
        match="^EXIT_BROKER_MISMATCH$",
    ):
        value.process(
            reconciliation=reconciliation(),
            bot_position_id="buy-key-1",
            completed_bar=TARGET_BAR,
        )

    assert ledger.load().parents[0].attempts[0].status == (
        "BROKER_STATE_UNKNOWN"
    )


def test_restart_broker_mismatch_is_durably_marked_for_review(tmp_path):
    class ReconciliationMismatchBroker(
        InMemoryWebullProtectiveExitSandboxBroker
    ):
        mismatch = False

        def lookup(self, client_order_id):
            state = super().lookup(client_order_id)
            if state is not None and self.mismatch:
                return replace(state, side="SHORT")
            return state

    selected = ReconciliationMismatchBroker(
        execution_mode="SANDBOX",
        management_enabled=True,
        clock=lambda: NOW,
    )
    selected.seed_position(symbol="SOUN", quantity=4)
    value, _, ledger = manager(tmp_path, broker=selected)
    value.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=TARGET_BAR,
    )
    selected.mismatch = True

    with pytest.raises(
        WebullProtectiveExitManagerError,
        match="^EXIT_BROKER_MISMATCH$",
    ):
        value.reconcile_all()

    assert ledger.load().parents[0].attempts[0].status == (
        "BROKER_STATE_UNKNOWN"
    )


def test_restart_lookup_failure_is_sanitized_and_durably_unknown(
    tmp_path,
):
    class LookupFailureBroker(
        InMemoryWebullProtectiveExitSandboxBroker
    ):
        unavailable = False

        def lookup(self, client_order_id):
            if self.unavailable:
                raise WebullProtectiveExitBrokerError(
                    "sensitive broker response"
                )
            return super().lookup(client_order_id)

    selected = LookupFailureBroker(
        execution_mode="SANDBOX",
        management_enabled=True,
        clock=lambda: NOW,
    )
    selected.seed_position(symbol="SOUN", quantity=4)
    value, _, ledger = manager(tmp_path, broker=selected)
    value.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=TARGET_BAR,
    )
    selected.unavailable = True

    with pytest.raises(
        WebullProtectiveExitManagerError,
        match="^EXIT_BROKER_MISMATCH$",
    ):
        value.reconcile_all()

    attempt = ledger.load().parents[0].attempts[0]
    assert attempt.status == "BROKER_STATE_UNKNOWN"
    assert attempt.last_error == "EXIT_BROKER_MISMATCH"


def test_restart_position_mismatch_is_durably_marked_for_review(
    tmp_path,
):
    class PositionMismatchBroker(
        InMemoryWebullProtectiveExitSandboxBroker
    ):
        mismatch = False

        def snapshot(self):
            snapshot = super().snapshot()
            if not self.mismatch:
                return snapshot
            return replace(
                snapshot,
                positions=(ParsedWebullPosition(
                    symbol="SOUN",
                    quantity=4,
                    market_price=1,
                    market_value=4,
                ),),
            )

    selected = PositionMismatchBroker(
        execution_mode="SANDBOX",
        management_enabled=True,
        clock=lambda: NOW,
    )
    selected.seed_position(symbol="SOUN", quantity=4)
    value, _, ledger = manager(tmp_path, broker=selected)
    submitted = value.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=TARGET_BAR,
    )
    selected.simulate_fill(
        client_order_id=submitted.client_order_id,
        cumulative_filled_quantity=2,
        average_fill_price=8,
    )
    selected.mismatch = True

    with pytest.raises(
        WebullProtectiveExitManagerError,
        match="^EXIT_POSITION_MISMATCH$",
    ):
        value.reconcile_all()

    assert ledger.load().parents[0].attempts[0].status == (
        "POSITION_STATE_UNKNOWN"
    )


@pytest.mark.parametrize(
    ("filled", "expected_status"),
    [(2, "PARTIALLY_FILLED"), (4, "FILLED")],
)
def test_immediate_fill_state_is_persisted(
    tmp_path,
    filled,
    expected_status,
):
    class ImmediateFillBroker(
        InMemoryWebullProtectiveExitSandboxBroker
    ):
        def place(self, prepared):
            super().place(prepared)
            return self.simulate_fill(
                client_order_id=prepared.client_order_id,
                cumulative_filled_quantity=filled,
                average_fill_price=8.0,
            )

    selected = ImmediateFillBroker(
        execution_mode="SANDBOX",
        management_enabled=True,
        clock=lambda: NOW,
    )
    selected.seed_position(symbol="SOUN", quantity=4)
    value, _, ledger = manager(tmp_path, broker=selected)

    outcome = value.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=TARGET_BAR,
    )

    assert outcome.attempt_status == expected_status
    assert ledger.load().parents[0].attempts[0].status == (
        expected_status
    )
