from dataclasses import replace
from datetime import UTC, datetime, time

import pytest
from zoneinfo import ZoneInfo

from trading_bot.webull_pnl_broker import (
    WebullPnlBrokerError,
    WebullPnlBrokerSnapshot,
    WebullPnlOrderSnapshot,
    WebullPnlPositionSnapshot,
)
from trading_bot.webull_pnl_ledger import WebullPnlLedgerStore
from trading_bot.webull_pnl_reconciler import (
    WebullPnlReconciler,
    WebullPnlReconciliationError,
    build_webull_pnl_state,
)


def filled_order(key, side, quantity, price, filled_at, symbol="OPEN"):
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
        filled_at=datetime.fromisoformat(
            str(filled_at).replace("Z", "+00:00")
        ),
    )


def position(symbol, quantity, market_price):
    return WebullPnlPositionSnapshot(
        symbol=symbol,
        quantity=float(quantity),
        market_price=float(market_price),
        market_value=round(float(quantity) * float(market_price), 2),
    )


def broker_snapshot(*, orders, positions, observed_at):
    return WebullPnlBrokerSnapshot(
        orders=tuple(orders),
        positions=tuple(positions),
        observed_at=datetime.fromisoformat(
            str(observed_at).replace("Z", "+00:00")
        ),
        history_start_date="2026-08-01",
        history_end_date="2026-08-29",
    )


def build_state_for_orders(*orders, position_snapshot):
    eastern = ZoneInfo("America/New_York")
    target = max(order.filled_at for order in orders).astimezone(eastern).date()
    observed_at = datetime.combine(
        target,
        time(16, 5),
        tzinfo=eastern,
    ).astimezone(UTC)
    return build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=orders,
            positions=(
                () if position_snapshot is None else (position_snapshot,)
            ),
            observed_at=observed_at.isoformat(),
        ),
        history_start_date="2026-08-01",
        target_date=target.isoformat(),
        final_mark=True,
    )


def test_buy_one_day_and_sell_later_realizes_on_sell_date():
    """Fails if matching resets inventory at a New York date boundary."""
    broker = broker_snapshot(
        orders=(
            filled_order("buy-1", "BUY", 10, 10.00, "2026-08-26T14:00:00Z"),
            filled_order("sell-1", "SELL", 10, 10.50, "2026-08-27T15:00:00Z"),
        ),
        positions=(),
        observed_at="2026-08-27T20:05:00Z",
    )

    state = build_webull_pnl_state(
        previous=None,
        broker=broker,
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )

    assert state.trades[0].status == "CLOSED"
    assert state.trades[0].gross_realized_pnl == 5.00
    assert state.daily_snapshots[-1].gross_realized_pnl == 5.00
    assert state.daily_snapshots[-1].gross_unrealized_pnl == 0.00


def test_daily_snapshot_separates_gross_profit_and_loss_before_netting():
    """A mixed day must retain both winning and losing gross components."""
    state = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(
                filled_order(
                    "buy-open", "BUY", 10, 10,
                    "2026-08-27T14:00:00Z", symbol="OPEN",
                ),
                filled_order(
                    "sell-open", "SELL", 10, 11,
                    "2026-08-27T15:00:00Z", symbol="OPEN",
                ),
                filled_order(
                    "buy-rivn", "BUY", 4, 20,
                    "2026-08-27T16:00:00Z", symbol="RIVN",
                ),
                filled_order(
                    "sell-rivn", "SELL", 4, 19,
                    "2026-08-27T17:00:00Z", symbol="RIVN",
                ),
            ),
            positions=(),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )

    snapshot = state.daily_snapshots[-1]
    assert snapshot.gross_profit == 10.00
    assert snapshot.gross_loss == -4.00
    assert snapshot.gross_realized_pnl == 6.00


def test_tiny_fractional_match_uses_unrounded_cost_for_return_percentage():
    """A positive sub-cent lot must not divide by its rounded stored cost."""
    state = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(
                filled_order(
                    "buy-1", "BUY", 0.000002, 1,
                    "2026-08-27T14:00:00Z",
                ),
                filled_order(
                    "sell-1", "SELL", 0.000002, 1.5,
                    "2026-08-27T15:00:00Z",
                ),
            ),
            positions=(),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )

    match = state.realized_matches[0]
    assert match.gross_cost == 0.00
    assert match.gross_proceeds == 0.00
    assert match.gross_realized_pnl == 0.00
    assert match.return_pct == 50.00


def test_fibonacci_not_hit_stays_open_with_unrealized_mark():
    """Fails if a preview target, rather than a filled sell, closes a trade."""
    state = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(filled_order("buy-1", "BUY", 10, 10.0, "2026-08-26T14:00:00Z"),),
            positions=(position("OPEN", 10, 10.25),),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    trade = state.trades[0]
    assert trade.status == "OPEN"
    assert trade.remaining_quantity == 10
    assert trade.gross_realized_pnl == 0
    assert trade.gross_unrealized_pnl == 2.50


def test_two_sell_orders_create_partial_then_closed_trade():
    """Fails if a later partial sell replaces rather than extends FIFO history."""
    partial = build_state_for_orders(
        filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z"),
        filled_order("sell-1", "SELL", 4, 11, "2026-08-27T15:00:00Z"),
        position_snapshot=position("OPEN", 6, 10.5),
    )
    assert partial.trades[0].status == "PARTIALLY CLOSED"
    assert partial.trades[0].remaining_quantity == 6
    closed = build_state_for_orders(
        filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z"),
        filled_order("sell-1", "SELL", 4, 11, "2026-08-27T15:00:00Z"),
        filled_order("sell-2", "SELL", 6, 9.5, "2026-08-28T15:00:00Z"),
        position_snapshot=None,
    )
    assert closed.trades[0].status == "CLOSED"
    assert closed.trades[0].gross_realized_pnl == 1.00


def test_calculated_inventory_must_match_broker_position():
    """Fails if unmatched broker shares can silently corrupt gross P&L."""
    with pytest.raises(
        WebullPnlReconciliationError,
        match="^BROKER_POSITION_MISMATCH$",
    ):
        build_webull_pnl_state(
            previous=None,
            broker=broker_snapshot(
                orders=(filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z"),),
                positions=(position("OPEN", 9, 10.25),),
                observed_at="2026-08-27T20:05:00Z",
            ),
            history_start_date="2026-08-01",
            target_date="2026-08-27",
            final_mark=True,
        )


def test_pre_close_observation_builds_trades_without_daily_final_mark():
    """Fails if an intraday quote is presented as a 4 PM final mark."""
    state = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z"),),
            positions=(position("OPEN", 10, 10.25),),
            observed_at="2026-08-27T19:59:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )

    assert state.trades[0].gross_unrealized_pnl == 2.50
    assert state.daily_snapshots == ()


def test_missed_historical_final_mark_never_uses_current_quote_as_prior_mark():
    """Fails if a later broker quote is fabricated into yesterday's P&L."""
    state = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z"),),
            positions=(position("OPEN", 10, 10.25),),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-26",
        final_mark=True,
    )

    assert state.trades[0].gross_unrealized_pnl is None
    assert state.daily_snapshots[-1].gross_unrealized_pnl is None
    assert state.daily_snapshots[-1].gross_marked_pnl is None


def test_identical_broker_history_rebuild_is_byte_equivalent():
    """Fails if replaying the same snapshot creates unstable FIFO records."""
    broker = broker_snapshot(
        orders=(filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z"),),
        positions=(position("OPEN", 10, 10.25),),
        observed_at="2026-08-27T20:05:00Z",
    )

    first = build_webull_pnl_state(
        previous=None,
        broker=broker,
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    second = build_webull_pnl_state(
        previous=None,
        broker=broker,
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )

    assert first == second


def test_forward_cumulative_buy_preserves_prior_fill_and_adds_new_inventory():
    """Fails if an increased cumulative fill double-counts or loses prior shares."""
    first_broker = broker_snapshot(
        orders=(filled_order("buy-1", "BUY", 4, 10, "2026-08-27T14:00:00Z"),),
        positions=(position("OPEN", 4, 10),),
        observed_at="2026-08-27T20:05:00Z",
    )
    previous = build_webull_pnl_state(
        previous=None,
        broker=first_broker,
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    current_broker = broker_snapshot(
        orders=(filled_order("buy-1", "BUY", 10, 10, "2026-08-27T15:00:00Z"),),
        positions=(position("OPEN", 10, 10.25),),
        observed_at="2026-08-27T20:05:00Z",
    )

    state = build_webull_pnl_state(
        previous=previous,
        broker=current_broker,
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )

    assert [trade.initial_quantity for trade in state.trades] == [4, 6]
    assert [trade.opened_at.date().isoformat() for trade in state.trades] == [
        "2026-08-27", "2026-08-27",
    ]
    assert sum(trade.remaining_quantity for trade in state.trades) == 10


@pytest.mark.parametrize(
    "replacement",
    [
        lambda order: replace(order, filled_quantity=9),
        lambda order: replace(order, broker_status="PARTIAL_FILLED"),
        lambda order: replace(order, filled_at=datetime(2026, 8, 26, 13, tzinfo=UTC)),
    ],
)
def test_regressed_cumulative_broker_evidence_fails_closed(replacement):
    """Fails if replay accepts decreasing quantity, status, or fill time evidence."""
    base = filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z")
    previous = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(base,),
            positions=(position("OPEN", 10, 10),),
            observed_at="2026-08-26T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-26",
        final_mark=True,
    )

    with pytest.raises(
        WebullPnlReconciliationError,
        match="^CONFLICTING_BROKER_EVIDENCE$",
    ):
        build_webull_pnl_state(
            previous=previous,
            broker=broker_snapshot(
                orders=(replacement(base),),
                positions=(position("OPEN", 10, 10),),
                observed_at="2026-08-27T20:05:00Z",
            ),
            history_start_date="2026-08-01",
            target_date="2026-08-27",
            final_mark=True,
        )


def test_corrected_prior_history_supersedes_daily_snapshot_generation():
    """Fails if a valid broker correction overwrites prior audited daily P&L."""
    original = broker_snapshot(
        orders=(
            filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z"),
            filled_order("sell-1", "SELL", 10, 11, "2026-08-27T15:00:00Z"),
        ),
        positions=(),
        observed_at="2026-08-27T20:05:00Z",
    )
    prior = build_webull_pnl_state(
        previous=None,
        broker=original,
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    corrected = replace(original, orders=(
        original.orders[0],
        replace(original.orders[1], filled_price=10.5),
    ))

    state = build_webull_pnl_state(
        previous=prior,
        broker=corrected,
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )

    assert [snapshot.version for snapshot in state.daily_snapshots] == [1, 2]
    assert state.daily_snapshots[-1].supersedes_generation == 1
    assert state.daily_snapshots[-1].audit_reason == "BROKER_HISTORY_CORRECTION"
    assert state.daily_snapshots[-1].gross_realized_pnl == 5.00


class FakeBrokerReader:
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def get_snapshot(self, *, start_date, end_date):
        return self.snapshot


@pytest.mark.parametrize(
    ("broker_code", "diagnostic_code"),
    [
        ("PNL_HISTORY_CURSOR_STALLED", "BROKER_HISTORY_INCOMPLETE"),
        ("PNL_HISTORY_REQUEST_FAILED", "BROKER_DATA_UNAVAILABLE"),
        ("PNL_HISTORY_IDENTITY_CONFLICT", "BROKER_HISTORY_CONFLICT"),
        ("PNL_HISTORY_NUMBER_INVALID", "BROKER_HISTORY_INVALID"),
    ],
)
def test_review_result_maps_broker_failures_to_allowlisted_diagnostic(
    broker_code,
    diagnostic_code,
    tmp_path,
):
    """Review classification must retain a safe operational failure code."""
    class FailingBrokerReader:
        def get_snapshot(self, **_kwargs):
            raise WebullPnlBrokerError(broker_code)

    result = WebullPnlReconciler(
        store=WebullPnlLedgerStore(tmp_path / "pnl.json"),
        broker_reader=FailingBrokerReader(),
        history_start_date="2026-08-01",
    ).reconcile(target_date="2026-08-27", final_mark=True)

    assert result.verified is False
    assert result.outcome == "REVIEW_REQUIRED"
    assert result.diagnostic_code == diagnostic_code


def test_service_failure_preserves_last_verified_ledger_bytes(tmp_path):
    """Fails if a failed reconcile commits any partial or replacement ledger."""
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    verified = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z"),),
            positions=(position("OPEN", 10, 10.25),),
            observed_at="2026-08-26T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-26",
        final_mark=True,
    )
    store.commit(verified, expected_generation=None)
    before = store.path.read_bytes()
    reconciler = WebullPnlReconciler(
        store=store,
        broker_reader=FakeBrokerReader(broker_snapshot(
            orders=(filled_order("sell-1", "SELL", 10, 11, "2026-08-27T15:00:00Z"),),
            positions=(),
            observed_at="2026-08-27T20:05:00Z",
        )),
        history_start_date="2026-08-01",
    )

    result = reconciler.reconcile(target_date="2026-08-27", final_mark=True)

    assert result.verified is False
    assert result.state == verified
    assert result.daily_snapshot is None
    assert store.path.read_bytes() == before


def test_service_exposes_every_snapshot_appended_by_committed_generation(
    tmp_path,
):
    """Callers must receive historical corrections as well as today's row."""
    buy = filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z")
    previous = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(buy,),
            positions=(position("OPEN", 10, 10.50),),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(previous, expected_generation=None)
    late_sell = filled_order(
        "sell-1", "SELL", 10, 11, "2026-08-27T15:00:00Z"
    )

    result = WebullPnlReconciler(
        store=store,
        broker_reader=FakeBrokerReader(broker_snapshot(
            orders=(buy, late_sell),
            positions=(),
            observed_at="2026-08-28T20:05:00Z",
        )),
        history_start_date="2026-08-01",
    ).reconcile(target_date="2026-08-28", final_mark=True)

    assert result.verified is True
    assert [
        (snapshot.date, snapshot.version)
        for snapshot in result.appended_daily_snapshots
    ] == [
        ("2026-08-27", 2),
        ("2026-08-28", 1),
    ]


def test_sell_without_long_inventory_fails_closed():
    """Fails if reconciliation invents a short or a realized sell without a buy."""
    with pytest.raises(
        WebullPnlReconciliationError,
        match="^UNMATCHED_SELL_INVENTORY$",
    ):
        build_webull_pnl_state(
            previous=None,
            broker=broker_snapshot(
                orders=(filled_order("sell-1", "SELL", 1, 11, "2026-08-27T15:00:00Z"),),
                positions=(),
                observed_at="2026-08-27T20:05:00Z",
            ),
            history_start_date="2026-08-01",
            target_date="2026-08-27",
            final_mark=True,
        )


def test_duplicate_conflicting_broker_order_evidence_fails_closed():
    """Fails if two records for one broker order select an arbitrary fill fact."""
    order = filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z")
    with pytest.raises(
        WebullPnlReconciliationError,
        match="^CONFLICTING_BROKER_EVIDENCE$",
    ):
        build_webull_pnl_state(
            previous=None,
            broker=broker_snapshot(
                orders=(order, replace(order, filled_price=10.5)),
                positions=(position("OPEN", 10, 10.25),),
                observed_at="2026-08-27T20:05:00Z",
            ),
            history_start_date="2026-08-01",
            target_date="2026-08-27",
            final_mark=True,
        )


def test_replayed_partial_sell_history_remains_closed_and_stable():
    """Fails if replaying cumulative partial sells reopens or double-counts a trade."""
    first = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(
                filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z"),
                filled_order("sell-1", "SELL", 4, 11, "2026-08-27T15:00:00Z"),
            ),
            positions=(position("OPEN", 6, 10.5),),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    full_history = broker_snapshot(
        orders=(
            filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z"),
            filled_order("sell-1", "SELL", 4, 11, "2026-08-27T15:00:00Z"),
            filled_order("sell-2", "SELL", 6, 9.5, "2026-08-28T15:00:00Z"),
        ),
        positions=(),
        observed_at="2026-08-28T20:05:00Z",
    )
    closed = build_webull_pnl_state(
        previous=first,
        broker=full_history,
        history_start_date="2026-08-01",
        target_date="2026-08-28",
        final_mark=True,
    )
    replayed = build_webull_pnl_state(
        previous=closed,
        broker=full_history,
        history_start_date="2026-08-01",
        target_date="2026-08-28",
        final_mark=True,
    )

    assert replayed.trades[0].status == "CLOSED"
    assert replayed.trades[0].gross_realized_pnl == 1.00
    assert replayed.realized_matches == closed.realized_matches


def test_service_replay_preserves_verified_ledger_bytes(tmp_path):
    """Fails if an identical restart/replay creates a new ledger generation."""
    broker = broker_snapshot(
        orders=(filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z"),),
        positions=(position("OPEN", 10, 10.25),),
        observed_at="2026-08-27T20:05:00Z",
    )
    verified = build_webull_pnl_state(
        previous=None,
        broker=broker,
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified, expected_generation=None)
    before = store.path.read_bytes()

    result = WebullPnlReconciler(
        store=store,
        broker_reader=FakeBrokerReader(broker),
        history_start_date="2026-08-01",
    ).reconcile(target_date="2026-08-27", final_mark=True)

    assert result.verified is True
    assert result.state == verified
    assert store.path.read_bytes() == before


def test_equivalent_limit_price_precision_does_not_create_replay_generation(
    tmp_path,
):
    """Broker precision beyond four decimals must not churn the ledger."""
    first_order = replace(
        filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z"),
        limit_price=10.123456,
    )
    first_broker = broker_snapshot(
        orders=(first_order,),
        positions=(position("OPEN", 10, 10.25),),
        observed_at="2026-08-27T20:05:00Z",
    )
    reader = FakeBrokerReader(first_broker)
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    service = WebullPnlReconciler(
        store=store,
        broker_reader=reader,
        history_start_date="2026-08-01",
    )
    first = service.reconcile(target_date="2026-08-27", final_mark=True)
    before = store.path.read_bytes()
    reader.snapshot = replace(
        first_broker,
        orders=(replace(first_order, limit_price=10.12349),),
        observed_at=datetime(2026, 8, 27, 20, 10, tzinfo=UTC),
    )

    replay = service.reconcile(target_date="2026-08-27", final_mark=True)

    assert first.verified is True
    assert replay.verified is True
    assert replay.state.generation == 1
    assert replay.state.orders[0].limit_price == 10.1235
    assert store.path.read_bytes() == before


def test_cross_day_cumulative_buy_advance_fails_closed():
    """Fails if an aggregate BUY fill is assigned an invented next-day price/time."""
    prior = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(filled_order("buy-1", "BUY", 4, 10, "2026-08-26T14:00:00Z"),),
            positions=(position("OPEN", 4, 10),),
            observed_at="2026-08-26T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-26",
        final_mark=True,
    )

    with pytest.raises(
        WebullPnlReconciliationError,
        match="^AMBIGUOUS_CUMULATIVE_FILL$",
    ):
        build_webull_pnl_state(
            previous=prior,
            broker=broker_snapshot(
                orders=(filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z"),),
                positions=(position("OPEN", 10, 10.25),),
                observed_at="2026-08-27T20:05:00Z",
            ),
            history_start_date="2026-08-01",
            target_date="2026-08-27",
            final_mark=True,
        )


def test_next_day_cumulative_advance_with_stale_fill_time_fails_closed():
    """Observation dates expose ambiguity even if Webull keeps the old fill time."""
    old_fill = filled_order("buy-1", "BUY", 4, 10, "2026-08-26T14:00:00Z")
    prior = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(old_fill,),
            positions=(position("OPEN", 4, 10),),
            observed_at="2026-08-26T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-26",
        final_mark=True,
    )

    with pytest.raises(
        WebullPnlReconciliationError,
        match="^AMBIGUOUS_CUMULATIVE_FILL$",
    ):
        build_webull_pnl_state(
            previous=prior,
            broker=broker_snapshot(
                orders=(replace(
                    old_fill,
                    total_quantity=10,
                    filled_quantity=10,
                ),),
                positions=(position("OPEN", 10, 10.25),),
                observed_at="2026-08-27T20:05:00Z",
            ),
            history_start_date="2026-08-01",
            target_date="2026-08-27",
            final_mark=True,
        )


def test_cross_day_cumulative_sell_advance_fails_closed():
    """Fails if an aggregate SELL fill fabricates a next-day realized result."""
    prior = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(
                filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z"),
                filled_order("sell-1", "SELL", 4, 11, "2026-08-26T15:00:00Z"),
            ),
            positions=(position("OPEN", 6, 10.5),),
            observed_at="2026-08-26T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-26",
        final_mark=True,
    )

    with pytest.raises(
        WebullPnlReconciliationError,
        match="^AMBIGUOUS_CUMULATIVE_FILL$",
    ):
        build_webull_pnl_state(
            previous=prior,
            broker=broker_snapshot(
                orders=(
                    filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z"),
                    filled_order("sell-1", "SELL", 10, 10.5, "2026-08-27T15:00:00Z"),
                ),
                positions=(),
                observed_at="2026-08-27T20:05:00Z",
            ),
            history_start_date="2026-08-01",
            target_date="2026-08-27",
            final_mark=True,
        )


def test_changed_aggregate_price_on_cumulative_buy_fails_closed():
    """Fails if a same-day cumulative average is treated as the new fill price."""
    prior = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(filled_order("buy-1", "BUY", 4, 10, "2026-08-27T14:00:00Z"),),
            positions=(position("OPEN", 4, 10),),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )

    with pytest.raises(
        WebullPnlReconciliationError,
        match="^AMBIGUOUS_CUMULATIVE_FILL$",
    ):
        build_webull_pnl_state(
            previous=prior,
            broker=broker_snapshot(
                orders=(filled_order("buy-1", "BUY", 10, 10.2, "2026-08-27T15:00:00Z"),),
                positions=(position("OPEN", 10, 10.25),),
                observed_at="2026-08-27T20:05:00Z",
            ),
            history_start_date="2026-08-01",
            target_date="2026-08-27",
            final_mark=True,
        )


def test_later_reconciliation_versions_every_affected_historical_date():
    """Fails if a prior-day correction is audited only under today's date."""
    original = broker_snapshot(
        orders=(
            filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z"),
            filled_order("sell-1", "SELL", 10, 11, "2026-08-27T15:00:00Z"),
        ),
        positions=(),
        observed_at="2026-08-27T20:05:00Z",
    )
    prior = build_webull_pnl_state(
        previous=None,
        broker=original,
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    corrected = replace(
        original,
        orders=(original.orders[0], replace(original.orders[1], filled_price=10.5)),
        observed_at=datetime(2026, 8, 28, 20, 5, tzinfo=UTC),
    )

    state = build_webull_pnl_state(
        previous=prior,
        broker=corrected,
        history_start_date="2026-08-01",
        target_date="2026-08-28",
        final_mark=True,
    )

    assert [(item.date, item.version) for item in state.daily_snapshots] == [
        ("2026-08-27", 1),
        ("2026-08-27", 2),
        ("2026-08-28", 1),
    ]
    corrected_snapshot = state.daily_snapshots[1]
    assert corrected_snapshot.supersedes_generation == 1
    assert corrected_snapshot.audit_reason == "BROKER_HISTORY_CORRECTION"
    assert state.daily_snapshots[-1].audit_reason == "BROKER_HISTORY_VERIFIED"


def test_new_prior_day_sell_versions_its_existing_daily_snapshot():
    """A late broker SELL must correct the actual SELL date, not only today."""
    buy = filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z")
    day_one = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(buy,),
            positions=(position("OPEN", 10, 10.25),),
            observed_at="2026-08-26T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-26",
        final_mark=True,
    )
    day_two = build_webull_pnl_state(
        previous=day_one,
        broker=broker_snapshot(
            orders=(buy,),
            positions=(position("OPEN", 10, 10.50),),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    late_sell = filled_order(
        "sell-1", "SELL", 10, 11, "2026-08-27T15:00:00Z"
    )

    corrected = build_webull_pnl_state(
        previous=day_two,
        broker=broker_snapshot(
            orders=(buy, late_sell),
            positions=(),
            observed_at="2026-08-28T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-28",
        final_mark=True,
    )

    sell_day = [
        snapshot for snapshot in corrected.daily_snapshots
        if snapshot.date == "2026-08-27"
    ]
    assert [snapshot.version for snapshot in sell_day] == [1, 2]
    assert sell_day[-1].audit_reason == "BROKER_HISTORY_CORRECTION"
    assert sell_day[-1].gross_profit == 10.00
    assert sell_day[-1].gross_loss == 0.00
    assert sell_day[-1].gross_realized_pnl == 10.00
    assert sell_day[-1].open_trades == 0
    assert sell_day[-1].closed_trades == 1


def test_new_prior_day_sell_backfills_missed_sell_date_without_market_mark():
    buy = filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z")
    startup_only = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(buy,),
            positions=(position("OPEN", 10, 10.25),),
            observed_at="2026-08-26T15:00:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-26",
        final_mark=False,
    )
    late_sell = filled_order(
        "sell-1", "SELL", 10, 11, "2026-08-27T15:00:00Z"
    )

    corrected = build_webull_pnl_state(
        previous=startup_only,
        broker=broker_snapshot(
            orders=(buy, late_sell),
            positions=(),
            observed_at="2026-08-28T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-28",
        final_mark=True,
    )

    backfill = next(
        snapshot for snapshot in corrected.daily_snapshots
        if snapshot.date == "2026-08-27"
    )
    assert backfill.version == 1
    assert backfill.audit_reason == "BROKER_HISTORY_CORRECTION"
    assert backfill.gross_realized_pnl == 10.00
    assert backfill.gross_unrealized_pnl is None
    assert backfill.gross_marked_pnl is None
    assert backfill.closed_trades == 1


def test_initial_bootstrap_backfills_each_prior_actual_sell_date():
    buy = filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z")
    sell = filled_order("sell-1", "SELL", 10, 11, "2026-08-27T15:00:00Z")

    state = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(buy, sell),
            positions=(),
            observed_at="2026-08-28T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-28",
        final_mark=True,
    )

    sell_day = next(
        snapshot for snapshot in state.daily_snapshots
        if snapshot.date == "2026-08-27"
    )
    assert sell_day.version == 1
    assert sell_day.gross_realized_pnl == 10.00
    assert sell_day.gross_unrealized_pnl is None


def test_unchanged_replay_repairs_prior_sell_date_missing_from_ledger():
    buy = filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z")
    sell = filled_order("sell-1", "SELL", 10, 11, "2026-08-27T15:00:00Z")
    broker = broker_snapshot(
        orders=(buy, sell),
        positions=(),
        observed_at="2026-08-28T15:00:00Z",
    )
    legacy = replace(build_webull_pnl_state(
        previous=None,
        broker=broker,
        history_start_date="2026-08-01",
        target_date="2026-08-28",
        final_mark=False,
    ), daily_snapshots=())
    assert legacy.daily_snapshots == ()

    repaired = build_webull_pnl_state(
        previous=legacy,
        broker=replace(
            broker,
            observed_at=datetime(2026, 8, 29, 20, 5, tzinfo=UTC),
            history_end_date="2026-08-30",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-29",
        final_mark=True,
    )

    sell_day = next(
        snapshot for snapshot in repaired.daily_snapshots
        if snapshot.date == "2026-08-27"
    )
    assert sell_day.version == 1
    assert sell_day.gross_realized_pnl == 10.00
    assert sell_day.gross_unrealized_pnl is None


def test_late_history_does_not_invent_an_unmarked_daily_snapshot():
    """Only dates with a durable prior snapshot can be superseded."""
    known_buy = filled_order(
        "buy-known", "BUY", 10, 10, "2026-08-27T14:00:00Z"
    )
    prior = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(known_buy,),
            positions=(position("OPEN", 10, 10.25),),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    late_buy = filled_order(
        "buy-late", "BUY", 10, 9, "2026-08-26T14:00:00Z"
    )

    corrected = build_webull_pnl_state(
        previous=prior,
        broker=broker_snapshot(
            orders=(late_buy, known_buy),
            positions=(position("OPEN", 20, 10.50),),
            observed_at="2026-08-28T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-28",
        final_mark=True,
    )

    assert [snapshot.date for snapshot in corrected.daily_snapshots] == [
        "2026-08-27",
        "2026-08-27",
        "2026-08-28",
    ]


def test_post_final_mark_cumulative_sell_advance_versions_same_day_snapshot():
    """Accepted same-day cumulative progress must supersede the final mark."""
    buy = filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z")
    partial_sell = replace(
        filled_order("sell-1", "SELL", 4, 11, "2026-08-27T19:00:00Z"),
        broker_status="PARTIAL_FILLED",
        total_quantity=10,
    )
    marked = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(buy, partial_sell),
            positions=(position("OPEN", 6, 10.50),),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    completed_sell = replace(
        partial_sell,
        broker_status="FILLED",
        filled_quantity=10,
        filled_at=datetime(2026, 8, 27, 20, 6, tzinfo=UTC),
    )

    corrected = build_webull_pnl_state(
        previous=marked,
        broker=broker_snapshot(
            orders=(buy, completed_sell),
            positions=(),
            observed_at="2026-08-27T20:10:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )

    assert [snapshot.version for snapshot in corrected.daily_snapshots] == [1, 2]
    latest = corrected.daily_snapshots[-1]
    assert latest.audit_reason == "BROKER_HISTORY_CORRECTION"
    assert latest.gross_realized_pnl == 10.00
    assert latest.gross_unrealized_pnl == 0.00
    assert latest.open_trades == 0
    assert latest.closed_trades == 1


def test_buy_price_correction_versions_each_affected_day_as_of_that_day():
    """A corrected BUY must update every open/realized day without future-state counts."""
    buy = filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z")
    day_one = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(buy,),
            positions=(position("OPEN", 10, 10.25),),
            observed_at="2026-08-26T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-26",
        final_mark=True,
    )
    day_two = build_webull_pnl_state(
        previous=day_one,
        broker=broker_snapshot(
            orders=(buy,),
            positions=(position("OPEN", 10, 10.50),),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    sell = filled_order("sell-1", "SELL", 10, 11, "2026-08-28T15:00:00Z")
    day_three = build_webull_pnl_state(
        previous=day_two,
        broker=broker_snapshot(
            orders=(buy, sell),
            positions=(),
            observed_at="2026-08-28T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-28",
        final_mark=True,
    )

    corrected = build_webull_pnl_state(
        previous=day_three,
        broker=replace(
            broker_snapshot(
                orders=(replace(buy, filled_price=9.5), sell),
                positions=(),
                observed_at="2026-08-29T20:05:00Z",
            ),
            history_end_date="2026-08-30",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-29",
        final_mark=True,
    )

    latest = {}
    for snapshot in corrected.daily_snapshots:
        latest[snapshot.date] = snapshot
    assert {day: snapshot.version for day, snapshot in latest.items()} == {
        "2026-08-26": 2,
        "2026-08-27": 2,
        "2026-08-28": 2,
        "2026-08-29": 1,
    }
    assert (latest["2026-08-26"].open_trades, latest["2026-08-26"].closed_trades) == (1, 0)
    assert (latest["2026-08-27"].open_trades, latest["2026-08-27"].closed_trades) == (1, 0)
    assert (latest["2026-08-28"].open_trades, latest["2026-08-28"].closed_trades) == (0, 1)
    assert latest["2026-08-26"].gross_unrealized_pnl == 7.50
    assert latest["2026-08-27"].gross_unrealized_pnl == 10.00
    assert latest["2026-08-28"].gross_realized_pnl == 15.00


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_same_day_fill_time_correction_crossing_mark_invalidates_unrealized(side):
    """A retained 16:05 mark cannot survive changed inventory at that instant."""
    buy = filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z")
    sell = filled_order("sell-1", "SELL", 10, 11, "2026-08-27T19:00:00Z")
    original_orders = (buy,) if side == "BUY" else (buy, sell)
    original_positions = (
        (position("OPEN", 10, 10.25),) if side == "BUY" else ()
    )
    prior = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=original_orders,
            positions=original_positions,
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    corrected_orders = (
        (replace(buy, filled_at=datetime(2026, 8, 27, 21, tzinfo=UTC)),)
        if side == "BUY"
        else (buy, replace(sell, filled_at=datetime(2026, 8, 27, 21, tzinfo=UTC)))
    )
    current_positions = (
        (position("OPEN", 10, 10.25),) if side == "BUY" else ()
    )

    corrected = build_webull_pnl_state(
        previous=prior,
        broker=broker_snapshot(
            orders=corrected_orders,
            positions=current_positions,
            observed_at="2026-08-28T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-28",
        final_mark=True,
    )

    prior_day = [
        snapshot for snapshot in corrected.daily_snapshots
        if snapshot.date == "2026-08-27"
    ]
    assert [snapshot.version for snapshot in prior_day] == [1, 2]
    assert prior_day[-1].gross_unrealized_pnl is None
    assert prior_day[-1].gross_marked_pnl is None


def test_service_rejects_fill_after_observation_and_preserves_bytes(tmp_path):
    """A broker snapshot cannot prove a fill that occurs after it was observed."""
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    buy = filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z")
    verified = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(buy,),
            positions=(position("OPEN", 10, 10.25),),
            observed_at="2026-08-26T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-26",
        final_mark=True,
    )
    store.commit(verified, expected_generation=None)
    before = store.path.read_bytes()
    impossible = broker_snapshot(
        orders=(
            buy,
            filled_order("sell-1", "SELL", 10, 11, "2026-08-27T21:00:00Z"),
        ),
        positions=(),
        observed_at="2026-08-27T20:05:00Z",
    )

    result = WebullPnlReconciler(
        store=store,
        broker_reader=FakeBrokerReader(impossible),
        history_start_date="2026-08-01",
    ).reconcile(target_date="2026-08-27", final_mark=True)

    assert result.verified is False
    assert result.outcome == "REVIEW_REQUIRED"
    assert result.state == verified
    assert store.path.read_bytes() == before


def test_buy_cost_correction_uses_inventory_at_mark_before_post_mark_sell():
    """A later same-day SELL must not erase shares held at the retained mark."""
    buy = filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z")
    marked = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(buy,),
            positions=(position("OPEN", 10, 10.25),),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    post_mark_sell = filled_order(
        "sell-1", "SELL", 10, 11, "2026-08-27T21:00:00Z"
    )
    closed = build_webull_pnl_state(
        previous=marked,
        broker=broker_snapshot(
            orders=(buy, post_mark_sell),
            positions=(),
            observed_at="2026-08-28T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-28",
        final_mark=True,
    )

    corrected = build_webull_pnl_state(
        previous=closed,
        broker=replace(
            broker_snapshot(
                orders=(replace(buy, filled_price=9.5), post_mark_sell),
                positions=(),
                observed_at="2026-08-29T20:05:00Z",
            ),
            history_end_date="2026-08-30",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-29",
        final_mark=True,
    )

    prior_day = [
        snapshot for snapshot in corrected.daily_snapshots
        if snapshot.date == "2026-08-27"
    ]
    assert [snapshot.version for snapshot in prior_day] == [1, 2, 3]
    assert prior_day[-1].gross_unrealized_pnl == 7.50
    assert prior_day[-1].gross_marked_pnl == 22.50


def test_later_observed_at_with_identical_economics_preserves_ledger_bytes(tmp_path):
    """Fails if acquisition time alone creates a new verified ledger generation."""
    first = broker_snapshot(
        orders=(filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z"),),
        positions=(position("OPEN", 10, 10.25),),
        observed_at="2026-08-27T20:05:00Z",
    )
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    reader = FakeBrokerReader(first)
    reconciler = WebullPnlReconciler(
        store=store,
        broker_reader=reader,
        history_start_date="2026-08-01",
    )
    first_result = reconciler.reconcile(target_date="2026-08-27", final_mark=True)
    before = store.path.read_bytes()
    later_observation = replace(
        first,
        observed_at=datetime(2026, 8, 27, 20, 10, tzinfo=UTC),
    )
    reader.snapshot = later_observation
    result = reconciler.reconcile(target_date="2026-08-27", final_mark=True)

    assert first_result.verified is True
    assert result.verified is True
    assert result.state.generation == first_result.state.generation
    assert result.state.verified_at == first_result.state.verified_at
    assert result.observed_at == later_observation.observed_at
    assert store.path.read_bytes() == before


@pytest.mark.parametrize(
    "preview",
    [
        {
            "symbol": "OPEN", "quantity": 10, "limitPrice": 10.0,
            "proposedExposure": 100.0, "status": "PREVIEW READY",
            "createdAt": "2026-08-26T14:00:00Z", "strategyName": "TEST",
            "targetPrice": 11.0, "tradingStopPrice": 9.0,
        },
        {
            "symbol": "OPEN", "quantity": 9, "limitPrice": 10.0,
            "proposedExposure": 90.0, "status": "PREVIEW READY",
            "createdAt": "2026-08-27T14:00:00Z", "strategyName": "TEST",
            "targetPrice": 11.0, "tradingStopPrice": 9.0,
        },
    ],
)
def test_preview_with_wrong_date_or_quantity_stays_unmatched(preview):
    """Fails if symbol and price alone attach strategy metadata to a broker BUY."""
    state = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z"),),
            positions=(position("OPEN", 10, 10.25),),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
        previews=(preview,),
    )

    assert state.trades[0].preview_match_status == "UNMATCHED"
    assert state.trades[0].strategy_name is None
