from datetime import UTC, datetime, timedelta
import time

import pytest

from trading_bot.webull_broker_risk import (
    WebullBrokerDailyLossGate,
    configured_webull_max_daily_loss,
)
from trading_bot.webull_pnl_ledger import (
    WebullPnlLedgerState,
    WebullPnlRealizedMatch,
    WebullPnlTrade,
)
from trading_bot.webull_pnl_reconciler import WebullPnlReconciliationResult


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


def realized_match(*, sell_time=NOW, pnl=0.0):
    return WebullPnlRealizedMatch(
        match_key="match-1",
        buy_order_key="buy-1",
        sell_order_key="sell-1",
        symbol="OPEN",
        buy_time=NOW - timedelta(days=1),
        sell_time=sell_time,
        quantity=1.0,
        buy_price=10.0,
        sell_price=10.0 + pnl,
        gross_cost=10.0,
        gross_proceeds=10.0 + pnl,
        gross_realized_pnl=pnl,
        return_pct=pnl * 10,
    )


def open_trade(unrealized, *, status="OPEN", market_price=10.0):
    return WebullPnlTrade(
        trade_key=f"trade-{status}",
        symbol="OPEN",
        status=status,
        opened_at=NOW - timedelta(days=1),
        closed_at=None,
        initial_quantity=1.0,
        remaining_quantity=1.0,
        buy_price=10.0,
        last_sell_price=None,
        market_price=market_price,
        gross_realized_pnl=0.0,
        gross_unrealized_pnl=unrealized,
        strategy_name=None,
        fibonacci_target=None,
        stop_price=None,
        preview_match_status="UNMATCHED",
    )


def verified_state(*, matches=(), trades=(), generation=1):
    return WebullPnlLedgerState(
        generation=generation,
        verified_at=NOW - timedelta(minutes=5),
        history_start_date="2026-08-01",
        history_end_date="2026-08-30",
        orders=(),
        open_lots=(),
        realized_matches=tuple(matches),
        trades=tuple(trades),
        daily_snapshots=(),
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
    decision = gate_for(
        verified_state(trades=(open_trade(unrealized),)),
        max_daily_loss=50,
    ).evaluate(target_date="2026-08-30")
    assert decision.allowed is allowed
    assert decision.reason == reason


def test_realized_pnl_uses_new_york_sell_date_for_prior_day_buy(monkeypatch):
    """A sell after the New York date boundary must count on its sell date."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        decision = gate_for(
            verified_state(matches=(realized_match(
                sell_time=datetime(2026, 8, 30, 1, 0, tzinfo=UTC), pnl=-12.5,
            ),)),
            max_daily_loss=50,
            observed_at=datetime(2026, 8, 30, 1, 9, 30, tzinfo=UTC),
            clock=lambda: datetime(2026, 8, 30, 1, 10, tzinfo=UTC),
        ).evaluate(target_date="2026-08-29")
    finally:
        monkeypatch.undo()
        time.tzset()
    assert decision.daily_realized_pnl == -12.5
    assert decision.marked_pnl == -12.5


def test_open_and_partial_trades_both_contribute_unrealized_pnl():
    """Dropping partial positions would understate the whole-account loss."""
    decision = gate_for(verified_state(trades=(
        open_trade(-10), open_trade(-7.5, status="PARTIALLY CLOSED"),
    ))).evaluate(target_date="2026-08-30")
    assert decision.current_unrealized_pnl == -17.5
    assert decision.marked_pnl == -17.5


def test_gains_offset_losses_in_marked_pnl():
    """Netting gains against losses must preserve the account's marked total."""
    decision = gate_for(verified_state(
        matches=(realized_match(pnl=-40), realized_match(pnl=15)),
        trades=(open_trade(-10), open_trade(5, status="PARTIALLY CLOSED")),
    )).evaluate(target_date="2026-08-30")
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
        verified_state(matches=(realized_match(pnl=float("nan")),)),
        verified_state(trades=(open_trade(float("inf")),)),
    ],
)
def test_non_finite_pnl_blocks(state):
    """NaN or infinity in verified-looking P&L must fail closed."""
    decision = gate_for(state).evaluate(target_date="2026-08-30")
    assert decision.reason == "BROKER_RISK_NUMERIC_INVALID"


@pytest.mark.parametrize(
    "trade",
    [open_trade(None), open_trade(-1, market_price=None)],
)
def test_open_trade_without_complete_mark_blocks(trade):
    """An open position without price or P&L cannot be treated as flat."""
    decision = gate_for(verified_state(trades=(trade,))).evaluate(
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
