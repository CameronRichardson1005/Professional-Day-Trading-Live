from datetime import UTC, datetime, timedelta

import pytest

from trading_bot.webull_paper_lifecycle import CompletedBar
from trading_bot.webull_pnl_ledger import (
    WebullPnlLedgerState,
    WebullPnlRealizedMatch,
    WebullPnlTrade,
)
from trading_bot.webull_pnl_reconciler import (
    WebullPnlReconciliationResult,
)
from trading_bot.webull_protective_exit import (
    WebullProtectiveExitLedger,
    WebullProtectiveExitLedgerConflictError,
    WebullProtectiveExitLedgerError,
    build_webull_protective_exit_intent,
    build_webull_protective_exit_residual_intent,
)
from trading_bot.webull_protective_exit_broker import (
    InMemoryWebullProtectiveExitSandboxBroker,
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
TRIGGER_BAR = CompletedBar(
    symbol="SOUN",
    started_at=NOW - timedelta(minutes=15),
    ended_at=NOW - timedelta(minutes=10),
    open_price=7.0,
    high_price=7.4,
    low_price=6.4,
    close_price=6.7,
)
LATER_GAP_BAR = CompletedBar(
    symbol="SOUN",
    started_at=NOW - timedelta(minutes=10),
    ended_at=NOW - timedelta(minutes=5),
    open_price=6.0,
    high_price=6.4,
    low_price=5.8,
    close_price=6.1,
)
LATER_TARGET_BAR = CompletedBar(
    symbol="SOUN",
    started_at=NOW - timedelta(minutes=10),
    ended_at=NOW - timedelta(minutes=5),
    open_price=7.8,
    high_price=8.1,
    low_price=7.7,
    close_price=8.0,
)


def realized(quantity):
    return WebullPnlRealizedMatch(
        match_key="match-1",
        buy_order_key="buy-key-1",
        sell_order_key="protective-sell-1",
        symbol="SOUN",
        buy_time=NOW - timedelta(days=1),
        sell_time=NOW - timedelta(minutes=1),
        quantity=quantity,
        buy_price=7.0,
        sell_price=6.5,
        gross_cost=round(quantity * 7.0, 2),
        gross_proceeds=round(quantity * 6.5, 2),
        gross_realized_pnl=round(quantity * -0.5, 2),
        return_pct=round(-0.5 / 7.0 * 100, 2),
    )


def reconciliation(*, remaining=4.0):
    sold = round(4.0 - remaining, 6)
    selected = WebullPnlTrade(
        trade_key="buy-key-1",
        symbol="SOUN",
        status=("OPEN" if sold == 0 else "PARTIALLY CLOSED"),
        opened_at=NOW - timedelta(days=1),
        closed_at=None,
        initial_quantity=4.0,
        remaining_quantity=remaining,
        buy_price=7.0,
        last_sell_price=None if sold == 0 else 6.5,
        market_price=6.2,
        gross_realized_pnl=round(sold * -0.5, 2),
        gross_unrealized_pnl=round(remaining * -0.8, 2),
        strategy_name="QUICK_FLIP",
        fibonacci_target=8.0,
        stop_price=6.5,
        preview_match_status="MATCHED",
    )
    state = WebullPnlLedgerState(
        generation=1 if sold == 0 else 2,
        verified_at=NOW,
        history_start_date="2026-08-01",
        history_end_date="2026-08-31",
        orders=(),
        open_lots=(),
        realized_matches=() if sold == 0 else (realized(sold),),
        trades=(selected,),
        daily_snapshots=(),
    )
    return WebullPnlReconciliationResult(
        verified=True,
        outcome="VERIFIED",
        state=state,
        daily_snapshot=None,
        observed_at=NOW,
    )


def make_broker():
    broker = InMemoryWebullProtectiveExitSandboxBroker(
        execution_mode="SANDBOX",
        management_enabled=True,
        clock=lambda: NOW,
    )
    broker.seed_position(symbol="SOUN", quantity=4)
    return broker


def make_manager(tmp_path, broker, *, protected=None):
    return WebullSandboxProtectiveExitManager(
        broker=broker,
        ledger=WebullProtectiveExitLedger(
            tmp_path / "exits.json",
            clock=lambda: NOW,
        ),
        clock=lambda: NOW,
        whole_symbol_protection=frozenset(),
        protected_quantities=(
            {} if protected is None else protected
        ),
    )


def submit_stop(manager):
    return manager.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=TRIGGER_BAR,
    )


def test_restart_reconciles_partial_fill_without_duplicate(tmp_path):
    broker = make_broker()
    first_manager = make_manager(tmp_path, broker)
    submitted = submit_stop(first_manager)
    broker.simulate_fill(
        client_order_id=submitted.client_order_id,
        cumulative_filled_quantity=2,
        average_fill_price=6.4,
    )

    restarted = make_manager(tmp_path, broker)
    outcomes = restarted.reconcile_all()

    assert outcomes[0].code == "EXIT_RECONCILED"
    assert outcomes[0].attempt_status == "PARTIALLY_FILLED"
    assert len(broker.place_calls) == 1


def test_cancelled_partial_creates_one_gap_priced_residual(tmp_path):
    broker = make_broker()
    first_manager = make_manager(tmp_path, broker)
    submitted = submit_stop(first_manager)
    first_parent_key = submitted.parent_key
    broker.simulate_fill(
        client_order_id=submitted.client_order_id,
        cumulative_filled_quantity=2,
        average_fill_price=6.4,
    )
    first_manager.reconcile_all()
    broker.simulate_cancel(
        client_order_id=submitted.client_order_id
    )
    first_manager.reconcile_all()

    restarted = make_manager(tmp_path, broker)
    residual = restarted.process(
        reconciliation=reconciliation(remaining=2),
        bot_position_id="buy-key-1",
        completed_bar=LATER_GAP_BAR,
    )
    state = restarted.ledger.load()
    parent = state.parents[0]
    second_attempt = parent.attempts[1]

    assert residual.code == "EXIT_RESIDUAL_SUBMITTED"
    assert parent.parent_key == first_parent_key
    assert parent.current_attempt_index == 1
    assert second_attempt.intent.attempt_index == 1
    assert second_attempt.intent.quantity == 2
    assert second_attempt.intent.limit_price == 6.0
    assert second_attempt.intent.trigger_bar_ended_at == (
        TRIGGER_BAR.ended_at
    )
    assert second_attempt.intent.pricing_bar_ended_at == (
        LATER_GAP_BAR.ended_at
    )
    assert len(broker.place_calls) == 2

    repeated = restarted.process(
        reconciliation=reconciliation(remaining=2),
        bot_position_id="buy-key-1",
        completed_bar=LATER_GAP_BAR,
    )
    assert repeated.code == "ACTIVE_SELL_ALREADY_EXISTS"
    assert len(broker.place_calls) == 2


def test_target_residual_keeps_original_target_price(tmp_path):
    ownership = WebullProtectiveExitOwnership(
        bot_position_id="buy-key-1",
        symbol="SOUN",
        bot_filled_quantity=4,
        verified_bot_sold_quantity=2,
        bot_remaining_quantity=2,
        protected_quantity=0,
        broker_position_quantity=2,
        safe_exit_quantity=2,
        observed_at=NOW,
        pnl_generation=2,
    )
    target_trigger = ProtectiveExitTrigger(
        reason="TARGET",
        limit_price=8.0,
        stop_price=6.5,
        target_price=8.0,
        bar_started_at=TRIGGER_BAR.started_at,
        bar_ended_at=TRIGGER_BAR.ended_at,
    )
    first = build_webull_protective_exit_intent(
        ownership=WebullProtectiveExitOwnership(
            bot_position_id="buy-key-1",
            symbol="SOUN",
            bot_filled_quantity=4,
            verified_bot_sold_quantity=0,
            bot_remaining_quantity=4,
            protected_quantity=0,
            broker_position_quantity=4,
            safe_exit_quantity=4,
            observed_at=NOW,
            pnl_generation=1,
        ),
        trigger=target_trigger,
        attempt_index=0,
        cumulative_filled_quantity=0,
        created_at=NOW,
    )

    residual = build_webull_protective_exit_residual_intent(
        original_intent=first,
        ownership=ownership,
        pricing_bar=LATER_TARGET_BAR,
        attempt_index=1,
        cumulative_filled_quantity=2,
        created_at=NOW,
    )

    assert residual.parent_key == first.parent_key
    assert residual.limit_price == 8.0
    assert residual.pricing_bar_ended_at == LATER_TARGET_BAR.ended_at


def test_submitting_restart_looks_up_order_instead_of_resubmitting(
    tmp_path,
):
    broker = make_broker()
    manager = make_manager(tmp_path, broker)
    ownership = WebullProtectiveExitOwnership(
        bot_position_id="buy-key-1",
        symbol="SOUN",
        bot_filled_quantity=4,
        verified_bot_sold_quantity=0,
        bot_remaining_quantity=4,
        protected_quantity=0,
        broker_position_quantity=4,
        safe_exit_quantity=4,
        observed_at=NOW,
        pnl_generation=1,
    )
    trigger = ProtectiveExitTrigger(
        reason="STOP",
        limit_price=6.4,
        stop_price=6.5,
        target_price=8.0,
        bar_started_at=TRIGGER_BAR.started_at,
        bar_ended_at=TRIGGER_BAR.ended_at,
    )
    prepared = build_webull_protective_exit_intent(
        ownership=ownership,
        trigger=trigger,
        attempt_index=0,
        cumulative_filled_quantity=0,
        created_at=NOW,
    )
    manager.ledger.create_parent_and_attempt(
        prepared,
        expected_generation=0,
    )
    manager.ledger.transition_attempt(
        client_order_id=prepared.client_order_id,
        expected_status="PREPARED",
        resulting_status="SUBMITTING",
    )
    broker.place(prepared)

    restarted = make_manager(tmp_path, broker)
    outcome = restarted.reconcile_all()[0]

    assert outcome.attempt_status == "SUBMITTED"
    assert len(broker.place_calls) == 1


def test_submitting_restart_without_broker_identity_becomes_unknown(
    tmp_path,
):
    broker = make_broker()
    manager = make_manager(tmp_path, broker)
    ownership = WebullProtectiveExitOwnership(
        bot_position_id="buy-key-1",
        symbol="SOUN",
        bot_filled_quantity=4,
        verified_bot_sold_quantity=0,
        bot_remaining_quantity=4,
        protected_quantity=0,
        broker_position_quantity=4,
        safe_exit_quantity=4,
        observed_at=NOW,
        pnl_generation=1,
    )
    trigger = ProtectiveExitTrigger(
        reason="STOP",
        limit_price=6.4,
        stop_price=6.5,
        target_price=8.0,
        bar_started_at=TRIGGER_BAR.started_at,
        bar_ended_at=TRIGGER_BAR.ended_at,
    )
    prepared = build_webull_protective_exit_intent(
        ownership=ownership,
        trigger=trigger,
        attempt_index=0,
        cumulative_filled_quantity=0,
        created_at=NOW,
    )
    manager.ledger.create_parent_and_attempt(
        prepared,
        expected_generation=0,
    )
    manager.ledger.transition_attempt(
        client_order_id=prepared.client_order_id,
        expected_status="PREPARED",
        resulting_status="SUBMITTING",
    )

    restarted = make_manager(tmp_path, broker)
    outcome = restarted.reconcile_all()[0]

    assert outcome.code == "EXIT_SUBMISSION_UNKNOWN"
    assert outcome.attempt_status == "SUBMISSION_UNKNOWN"
    assert broker.place_calls == ()


def test_prepared_restart_submits_the_durable_intent_once(tmp_path):
    broker = make_broker()
    manager = make_manager(tmp_path, broker)
    ownership = WebullProtectiveExitOwnership(
        bot_position_id="buy-key-1",
        symbol="SOUN",
        bot_filled_quantity=4,
        verified_bot_sold_quantity=0,
        bot_remaining_quantity=4,
        protected_quantity=0,
        broker_position_quantity=4,
        safe_exit_quantity=4,
        observed_at=NOW,
        pnl_generation=1,
    )
    trigger = ProtectiveExitTrigger(
        reason="STOP",
        limit_price=6.4,
        stop_price=6.5,
        target_price=8.0,
        bar_started_at=TRIGGER_BAR.started_at,
        bar_ended_at=TRIGGER_BAR.ended_at,
    )
    prepared = build_webull_protective_exit_intent(
        ownership=ownership,
        trigger=trigger,
        attempt_index=0,
        cumulative_filled_quantity=0,
        created_at=NOW,
    )
    manager.ledger.create_parent_and_attempt(
        prepared,
        expected_generation=0,
    )

    restarted = make_manager(tmp_path, broker)
    outcome = restarted.process(
        reconciliation=reconciliation(),
        bot_position_id="buy-key-1",
        completed_bar=LATER_GAP_BAR,
    )

    assert outcome.code == "EXIT_SUBMITTED"
    assert outcome.client_order_id == prepared.client_order_id
    assert len(broker.place_calls) == 1


def test_residual_blocks_when_fresh_ownership_disagrees(tmp_path):
    broker = make_broker()
    manager = make_manager(tmp_path, broker)
    submitted = submit_stop(manager)
    broker.simulate_fill(
        client_order_id=submitted.client_order_id,
        cumulative_filled_quantity=2,
        average_fill_price=6.4,
    )
    manager.reconcile_all()
    broker.simulate_cancel(
        client_order_id=submitted.client_order_id
    )
    manager.reconcile_all()

    with pytest.raises(
        WebullProtectiveExitManagerError,
        match="^EXIT_POSITION_MISMATCH$",
    ):
        manager.process(
            reconciliation=reconciliation(remaining=3),
            bot_position_id="buy-key-1",
            completed_bar=LATER_GAP_BAR,
        )

    assert len(broker.place_calls) == 1


def test_residual_generation_race_allows_one_writer(tmp_path):
    broker = make_broker()
    manager = make_manager(tmp_path, broker)
    submitted = submit_stop(manager)
    broker.simulate_fill(
        client_order_id=submitted.client_order_id,
        cumulative_filled_quantity=2,
        average_fill_price=6.4,
    )
    manager.reconcile_all()
    broker.simulate_cancel(
        client_order_id=submitted.client_order_id
    )
    manager.reconcile_all()
    parent = manager.ledger.load().parents[0]
    ownership = WebullProtectiveExitOwnership(
        bot_position_id="buy-key-1",
        symbol="SOUN",
        bot_filled_quantity=4,
        verified_bot_sold_quantity=2,
        bot_remaining_quantity=2,
        protected_quantity=0,
        broker_position_quantity=2,
        safe_exit_quantity=2,
        observed_at=NOW,
        pnl_generation=2,
    )
    residual = build_webull_protective_exit_residual_intent(
        original_intent=parent.attempts[0].intent,
        ownership=ownership,
        pricing_bar=LATER_GAP_BAR,
        attempt_index=1,
        cumulative_filled_quantity=2,
        created_at=NOW,
    )
    generation = manager.ledger.load().generation
    manager.ledger.add_residual_attempt(
        residual,
        expected_generation=generation,
    )

    with pytest.raises(
        WebullProtectiveExitLedgerConflictError,
        match="^EXIT_LEDGER_CONFLICT$",
    ):
        WebullProtectiveExitLedger(
            manager.ledger.path,
            clock=lambda: NOW,
        ).add_residual_attempt(
            residual,
            expected_generation=generation,
        )


def test_ledger_rejects_residual_ownership_disagreement(tmp_path):
    broker = make_broker()
    manager = make_manager(tmp_path, broker)
    submitted = submit_stop(manager)
    broker.simulate_fill(
        client_order_id=submitted.client_order_id,
        cumulative_filled_quantity=2,
        average_fill_price=6.4,
    )
    manager.reconcile_all()
    broker.simulate_cancel(
        client_order_id=submitted.client_order_id
    )
    manager.reconcile_all()
    parent = manager.ledger.load().parents[0]
    inconsistent = WebullProtectiveExitOwnership(
        bot_position_id="buy-key-1",
        symbol="SOUN",
        bot_filled_quantity=5,
        verified_bot_sold_quantity=2,
        bot_remaining_quantity=3,
        protected_quantity=0,
        broker_position_quantity=3,
        safe_exit_quantity=2,
        observed_at=NOW,
        pnl_generation=2,
    )
    residual = build_webull_protective_exit_residual_intent(
        original_intent=parent.attempts[0].intent,
        ownership=inconsistent,
        pricing_bar=LATER_GAP_BAR,
        attempt_index=1,
        cumulative_filled_quantity=2,
        quantity=2,
        created_at=NOW,
    )

    with pytest.raises(
        WebullProtectiveExitLedgerError,
        match="^EXIT_RESIDUAL_INVALID$",
    ):
        manager.ledger.add_residual_attempt(
            residual,
            expected_generation=manager.ledger.load().generation,
        )
