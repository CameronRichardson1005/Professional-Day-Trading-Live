from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
import time

import pytest

from trading_bot.webull_broker_risk import (
    WebullBrokerDailyLossGate,
    configured_webull_max_daily_loss,
)
from trading_bot.webull_approval import WebullApprovalQueue
from trading_bot.webull_pnl_broker import (
    WebullPnlBrokerSnapshot,
    WebullPnlOrderSnapshot,
    WebullPnlPositionSnapshot,
)
from trading_bot.webull_pnl_reconciler import (
    WebullPnlReconciliationResult,
    build_webull_pnl_state,
)
from trading_bot.webull_safety import (
    WebullAccountState,
    WebullOrderProposal,
)


NOW = datetime(2026, 8, 30, 14, 30, tzinfo=UTC)


class RecordingReconciler:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def reconcile(self, *, target_date, final_mark):
        self.calls.append((target_date, final_mark))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def filled_order(key, side, quantity, price, filled_at, *, symbol="OPEN"):
    return WebullPnlOrderSnapshot(
        order_key=f"{key}:broker-{key}",
        client_order_id=key,
        broker_order_id=f"broker-{key}",
        symbol=symbol,
        side=side,
        broker_status="FILLED",
        total_quantity=float(quantity),
        limit_price=float(price),
        filled_quantity=float(quantity),
        filled_price=float(price),
        filled_at=filled_at,
    )


def position(symbol, quantity, market_price):
    return WebullPnlPositionSnapshot(
        symbol=symbol,
        quantity=float(quantity),
        market_price=float(market_price),
        market_value=round(float(quantity) * float(market_price), 2),
    )


def broker_state(*, orders, positions, observed_at=NOW, target_date="2026-08-30"):
    target = date.fromisoformat(target_date)
    return build_webull_pnl_state(
        previous=None,
        broker=WebullPnlBrokerSnapshot(
            orders=tuple(orders),
            positions=tuple(positions),
            observed_at=observed_at,
            history_start_date="2026-08-01",
            history_end_date=(target + timedelta(days=1)).isoformat(),
        ),
        history_start_date="2026-08-01",
        target_date=target_date,
        final_mark=False,
    )


def verified_state():
    return broker_state(
        orders=(filled_order("buy-1", "BUY", 1, 10, NOW - timedelta(days=1)),),
        positions=(position("OPEN", 1, 10),),
    )


def malformed_trade_state(**trade_changes):
    """Return a deliberately malformed copy for evaluator fail-closed tests only."""
    state = verified_state()
    return replace(state, trades=(replace(state.trades[0], **trade_changes),))


def malformed_realized_match_state(**match_changes):
    """Return a deliberately malformed copy for evaluator fail-closed tests only."""
    state = broker_state(
        orders=(
            filled_order("buy-1", "BUY", 1, 10, NOW - timedelta(days=1)),
            filled_order("sell-1", "SELL", 1, 11, NOW - timedelta(hours=1)),
        ),
        positions=(),
    )
    return replace(
        state,
        realized_matches=(replace(state.realized_matches[0], **match_changes),),
    )


def verified_result(state, *, observed_at=NOW):
    return WebullPnlReconciliationResult(
        True, "VERIFIED", state, None, observed_at=observed_at,
    )


def gate_for(state, *, observed_at=NOW, clock=lambda: NOW, max_daily_loss=None):
    reconciler = RecordingReconciler(verified_result(state, observed_at=observed_at))
    gate = WebullBrokerDailyLossGate(
        reconciler=reconciler,
        clock=clock,
        max_daily_loss=max_daily_loss,
    )
    return gate


def test_fresh_observation_authorizes_paper_claim_after_unchanged_ledger():
    """An old durable generation must not turn a fresh broker read stale."""
    unchanged_state = replace(
        verified_state(),
        verified_at=NOW - timedelta(seconds=61),
    )
    decision = gate_for(
        unchanged_state,
        observed_at=NOW,
    ).evaluate(target_date="2026-08-30")
    queue = WebullApprovalQueue(
        clock=lambda: NOW,
        ttl_seconds=300,
    )
    account = WebullAccountState(
        account_type="CASH",
        available_cash=1000.0,
        position_exposure=0.0,
        open_buy_order_exposure=0.0,
        data_is_current=True,
    )
    proposal = WebullOrderProposal(
        symbol="OPEN",
        side="BUY",
        quantity=1,
        limit_price=10.0,
        manually_approved=False,
    )
    ticket = queue.create(
        proposal=proposal,
        account=account,
    )
    queue.approve(
        approval_id=ticket.approval_id,
        approval_token=ticket.approval_token,
    )

    claim = queue.claim_for_paper_submission(
        approval_id=ticket.approval_id,
        approval_token=ticket.approval_token,
        proposal=proposal,
        current_account=account,
        broker_risk=decision,
    )

    assert decision.verified_at == NOW
    assert claim.allowed


def test_default_daily_loss_is_fifty(monkeypatch):
    monkeypatch.delenv("WEBULL_MAX_DAILY_LOSS", raising=False)
    assert configured_webull_max_daily_loss() == 50.0


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "bad"])
def test_invalid_limit_blocks(monkeypatch, value):
    """An invalid broker-loss configuration must never receive a numeric fallback."""
    monkeypatch.setenv("WEBULL_MAX_DAILY_LOSS", value)
    decision = gate_for(verified_state()).evaluate(target_date="2026-08-30")
    assert decision.allowed is False
    assert decision.reason == "INVALID_WEBULL_MAX_DAILY_LOSS"
    assert decision.max_daily_loss is None


@pytest.mark.parametrize(
    ("unrealized", "allowed", "reason"),
    [(-49.99, True, "BROKER_RISK_APPROVED"),
     (-50.00, False, "BROKER_DAILY_LOSS_LIMIT_REACHED")],
)
def test_loss_boundary(unrealized, allowed, reason):
    """Changing the inclusive loss threshold must change the entry decision."""
    state = broker_state(
        orders=(filled_order("loss-buy", "BUY", 1, 100, NOW - timedelta(days=1)),),
        positions=(position("OPEN", 1, 100 + unrealized),),
    )
    decision = gate_for(
        state,
        max_daily_loss=50,
    ).evaluate(target_date="2026-08-30")
    assert decision.allowed is allowed
    assert decision.reason == reason


def test_realized_pnl_uses_new_york_sell_date_for_prior_day_buy(monkeypatch):
    """A sell after the New York date boundary must count on its sell date."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        observed_at = datetime(2026, 8, 30, 1, 9, 30, tzinfo=UTC)
        decision = gate_for(
            broker_state(
                orders=(
                    filled_order(
                        "prior-buy", "BUY", 1, 100,
                        datetime(2026, 8, 29, 14, 0, tzinfo=UTC),
                    ),
                    filled_order(
                        "today-sell", "SELL", 1, 87.5,
                        datetime(2026, 8, 30, 1, 0, tzinfo=UTC),
                    ),
                ),
                positions=(),
                observed_at=observed_at,
                target_date="2026-08-29",
            ),
            max_daily_loss=50,
            observed_at=observed_at,
            clock=lambda: datetime(2026, 8, 30, 1, 10, tzinfo=UTC),
        ).evaluate(target_date="2026-08-29")
    finally:
        monkeypatch.undo()
        time.tzset()
    assert decision.daily_realized_pnl == -12.5
    assert decision.marked_pnl == -12.5


def test_open_and_partial_trades_both_contribute_unrealized_pnl():
    """Dropping partial positions would understate the whole-account loss."""
    state = broker_state(
        orders=(
            filled_order("open-buy", "BUY", 1, 20, NOW - timedelta(days=1), symbol="OPEN"),
            filled_order("partial-buy", "BUY", 2, 10, NOW - timedelta(days=1), symbol="PARTIAL"),
            filled_order("partial-sell", "SELL", 1, 12, NOW - timedelta(hours=2), symbol="PARTIAL"),
        ),
        positions=(position("OPEN", 1, 10), position("PARTIAL", 1, 5)),
    )
    decision = gate_for(state).evaluate(target_date="2026-08-30")
    assert {trade.status for trade in state.trades} == {"OPEN", "PARTIALLY CLOSED"}
    assert decision.daily_realized_pnl == 2.0
    assert decision.current_unrealized_pnl == -15.0
    assert decision.marked_pnl == -13.0


def test_gains_offset_losses_in_marked_pnl():
    """Netting gains against losses must preserve the account's marked total."""
    state = broker_state(
        orders=(
            filled_order("loss-buy", "BUY", 1, 100, NOW - timedelta(days=1), symbol="LOSS"),
            filled_order("loss-sell", "SELL", 1, 60, NOW - timedelta(hours=4), symbol="LOSS"),
            filled_order("gain-buy", "BUY", 1, 100, NOW - timedelta(days=1), symbol="GAIN"),
            filled_order("gain-sell", "SELL", 1, 115, NOW - timedelta(hours=3), symbol="GAIN"),
            filled_order("open-buy", "BUY", 1, 100, NOW - timedelta(days=1), symbol="OPEN"),
            filled_order("partial-buy", "BUY", 2, 100, NOW - timedelta(days=1), symbol="PARTIAL"),
            filled_order("partial-sell", "SELL", 1, 100, NOW - timedelta(hours=2), symbol="PARTIAL"),
        ),
        positions=(position("OPEN", 1, 90), position("PARTIAL", 1, 105)),
    )
    decision = gate_for(state).evaluate(target_date="2026-08-30")
    assert decision.marked_pnl == -30.0
    assert decision.remaining_daily_loss == 20.0
    assert decision.reason == "BROKER_RISK_APPROVED"


def test_exactly_sixty_seconds_old_is_fresh():
    """The documented freshness boundary includes exactly sixty seconds."""
    decision = gate_for(
        verified_state(), observed_at=NOW - timedelta(seconds=60),
    ).evaluate(target_date="2026-08-30")
    assert decision.reason == "BROKER_RISK_APPROVED"


def test_snapshot_older_than_sixty_seconds_blocks():
    """A snapshot one millisecond past the limit cannot authorize entry."""
    decision = gate_for(
        verified_state(), observed_at=NOW - timedelta(seconds=60.001),
    ).evaluate(target_date="2026-08-30")
    assert decision.reason == "BROKER_RISK_STALE"


def test_snapshot_age_override_cannot_exceed_sixty_seconds():
    """A test override may tighten freshness, never authorize older broker truth."""
    reconciler = RecordingReconciler(verified_result(
        verified_state(), observed_at=NOW - timedelta(seconds=61),
    ))
    decision = WebullBrokerDailyLossGate(
        reconciler=reconciler,
        clock=lambda: NOW,
        max_snapshot_age_seconds=120,
    ).evaluate(target_date="2026-08-30")
    assert decision.reason == "BROKER_RISK_STALE"


def test_invalid_snapshot_age_limit_blocks():
    """A non-finite freshness limit cannot silently make every snapshot fresh."""
    reconciler = RecordingReconciler(verified_result(verified_state()))
    decision = WebullBrokerDailyLossGate(
        reconciler=reconciler,
        clock=lambda: NOW,
        max_snapshot_age_seconds=float("nan"),
    ).evaluate(target_date="2026-08-30")
    assert decision.reason == "BROKER_RISK_RESULT_INVALID"


@pytest.mark.parametrize(
    ("observed_at", "reason"),
    [
        (NOW + timedelta(microseconds=1), "BROKER_RISK_TIMESTAMP_FUTURE"),
        (datetime(2026, 8, 30, 14, 30), "BROKER_RISK_RESULT_INVALID"),
    ],
)
def test_invalid_snapshot_timestamps_block(observed_at, reason):
    """Future and timezone-naive broker observations are never fresh truth."""
    decision = gate_for(verified_state(), observed_at=observed_at).evaluate(
        target_date="2026-08-30",
    )
    assert decision.reason == reason


def test_clock_date_mismatch_blocks():
    """A caller must evaluate the target New York trading date, not another date."""
    decision = gate_for(
        verified_state(), clock=lambda: NOW + timedelta(days=1),
    ).evaluate(target_date="2026-08-30")
    assert decision.reason == "BROKER_RISK_DATE_MISMATCH"


@pytest.mark.parametrize("clock", [lambda: datetime(2026, 8, 30, 14, 30), lambda: "now"])
def test_invalid_clock_blocks(clock):
    """A naive or non-datetime clock cannot prove a broker snapshot is current."""
    decision = gate_for(verified_state(), clock=clock).evaluate(
        target_date="2026-08-30",
    )
    assert decision.reason == "BROKER_RISK_CLOCK_INVALID"


def test_missing_state_blocks_without_numeric_truth():
    """Missing verified ledger state must not be silently represented as zero P&L."""
    reconciler = RecordingReconciler(verified_result(None))
    decision = WebullBrokerDailyLossGate(reconciler=reconciler, clock=lambda: NOW).evaluate(
        target_date="2026-08-30",
    )
    assert decision.reason == "BROKER_RISK_STATE_MISSING"
    assert decision.marked_pnl is None


@pytest.mark.parametrize(
    "result",
    [
        WebullPnlReconciliationResult(False, "VERIFIED", verified_state(), None, observed_at=NOW),
        WebullPnlReconciliationResult(True, "REVIEW_REQUIRED", verified_state(), None, observed_at=NOW),
        WebullPnlReconciliationResult(True, "VERIFIED", verified_state(), None),
    ],
)
def test_inconsistent_or_incomplete_reconciliation_results_block(result):
    """Only a complete, internally consistent verified result can authorize entry."""
    decision = WebullBrokerDailyLossGate(
        reconciler=RecordingReconciler(result), clock=lambda: NOW,
    ).evaluate(target_date="2026-08-30")
    assert decision.reason == "BROKER_RISK_RESULT_INVALID"


def test_reconciliation_exception_blocks():
    """An acquisition failure must not reuse a prior allowed decision."""
    decision = WebullBrokerDailyLossGate(
        reconciler=RecordingReconciler(RuntimeError("broker unavailable")), clock=lambda: NOW,
    ).evaluate(target_date="2026-08-30")
    assert decision.reason == "BROKER_RISK_RECONCILIATION_FAILED"


@pytest.mark.parametrize(
    "state",
    [
        malformed_realized_match_state(gross_realized_pnl=float("nan")),
        malformed_trade_state(gross_unrealized_pnl=float("inf")),
    ],
)
def test_non_finite_pnl_blocks(state):
    """NaN or infinity in verified-looking P&L must fail closed."""
    decision = gate_for(state).evaluate(target_date="2026-08-30")
    assert decision.reason == "BROKER_RISK_NUMERIC_INVALID"


def test_accumulated_and_derived_pnl_overflow_blocks():
    """Finite inputs must not overflow into an authorized risk decision."""
    realized_state = malformed_realized_match_state(
        gross_realized_pnl=1e308,
    )
    realized_match = realized_state.realized_matches[0]
    realized_overflow = replace(
        realized_state,
        realized_matches=(
            realized_match,
            replace(realized_match, match_key="overflow-realized-2"),
        ),
    )

    unrealized_state = malformed_trade_state(
        gross_unrealized_pnl=1e308,
    )
    unrealized_trade = unrealized_state.trades[0]
    unrealized_overflow = replace(
        unrealized_state,
        trades=(
            unrealized_trade,
            replace(
                unrealized_trade,
                trade_key="overflow-unrealized-2",
                symbol="OVERFLOW",
            ),
        ),
    )

    marked_overflow = replace(
        realized_state,
        trades=unrealized_state.trades,
    )

    decisions = (
        gate_for(realized_overflow).evaluate(target_date="2026-08-30"),
        gate_for(unrealized_overflow).evaluate(target_date="2026-08-30"),
        gate_for(marked_overflow).evaluate(target_date="2026-08-30"),
        gate_for(
            unrealized_state,
            max_daily_loss=1e308,
        ).evaluate(target_date="2026-08-30"),
    )

    assert [decision.reason for decision in decisions] == [
        "BROKER_RISK_NUMERIC_INVALID",
        "BROKER_RISK_NUMERIC_INVALID",
        "BROKER_RISK_NUMERIC_INVALID",
        "BROKER_RISK_NUMERIC_INVALID",
    ]


@pytest.mark.parametrize(
    "state",
    [
        malformed_trade_state(gross_unrealized_pnl=None),
        malformed_trade_state(market_price=None),
    ],
)
def test_open_trade_without_complete_mark_blocks(state):
    """An open position without price or P&L cannot be treated as flat."""
    decision = gate_for(state).evaluate(
        target_date="2026-08-30",
    )
    assert decision.reason == "BROKER_RISK_UNREALIZED_PNL_MISSING"


def test_every_evaluation_requests_a_fresh_broker_reconciliation():
    """Caching an allowed decision would let a later loss bypass broker truth."""
    reconciler = RecordingReconciler(verified_result(verified_state()))
    gate = WebullBrokerDailyLossGate(reconciler=reconciler, clock=lambda: NOW)
    gate.evaluate(target_date="2026-08-30")
    gate.evaluate(target_date="2026-08-30")
    assert reconciler.calls == [("2026-08-30", False), ("2026-08-30", False)]
