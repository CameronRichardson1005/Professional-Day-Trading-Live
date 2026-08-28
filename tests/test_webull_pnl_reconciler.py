from dataclasses import replace
from datetime import UTC, datetime, time

import pytest
from zoneinfo import ZoneInfo

from trading_bot.webull_pnl_broker import (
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
    assert [snapshot.version for snapshot in prior_day] == [1, 2]
    assert prior_day[-1].gross_unrealized_pnl == 7.50
    assert prior_day[-1].gross_marked_pnl == 22.50


def test_later_observed_at_with_identical_economics_preserves_ledger_bytes(tmp_path):
    """Fails if acquisition time alone creates a new verified ledger generation."""
    first = broker_snapshot(
        orders=(filled_order("buy-1", "BUY", 10, 10, "2026-08-27T14:00:00Z"),),
        positions=(position("OPEN", 10, 10.25),),
        observed_at="2026-08-27T20:05:00Z",
    )
    verified = build_webull_pnl_state(
        previous=None,
        broker=first,
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified, expected_generation=None)
    before = store.path.read_bytes()
    later_observation = replace(
        first,
        observed_at=datetime(2026, 8, 27, 20, 10, tzinfo=UTC),
    )

    result = WebullPnlReconciler(
        store=store,
        broker_reader=FakeBrokerReader(later_observation),
        history_start_date="2026-08-01",
    ).reconcile(target_date="2026-08-27", final_mark=True)

    assert result.verified is True
    assert result.state == verified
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
