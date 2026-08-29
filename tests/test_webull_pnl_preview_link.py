from dataclasses import replace
from datetime import UTC, datetime

import pytest

from trading_bot.webull_pnl_broker import (
    WebullPnlBrokerSnapshot,
    WebullPnlOrderSnapshot,
    WebullPnlPositionSnapshot,
)
from trading_bot.webull_pnl_reconciler import (
    build_webull_pnl_state,
    match_webull_buy_to_preview,
    WebullPnlReconciliationError,
)


def preview(
    symbol,
    *,
    quantity=10,
    limit_price=7.0,
    target=7.5,
    stop=6.75,
):
    return {
        "symbol": symbol,
        "quantity": quantity,
        "limitPrice": limit_price,
        "proposedExposure": round(quantity * limit_price, 2),
        "status": "PREVIEW READY",
        "createdAt": "2026-08-27T13:55:00Z",
        "strategyName": "MANIPULATION_OPENING_15M",
        "targetPrice": target,
        "tradingStopPrice": stop,
    }


def buy_order():
    return WebullPnlOrderSnapshot(
        order_key="client-1:broker-1",
        client_order_id="client-1",
        broker_order_id="broker-1",
        symbol="OPEN",
        side="BUY",
        broker_status="FILLED",
        total_quantity=10,
        limit_price=7.0,
        filled_quantity=10,
        filled_price=6.99,
        filled_at=datetime(2026, 8, 27, 14, 0, tzinfo=UTC),
    )


def broker_snapshot(*, market_price=7.25):
    order = buy_order()
    return WebullPnlBrokerSnapshot(
        orders=(order,),
        positions=(WebullPnlPositionSnapshot(
            symbol="OPEN",
            quantity=10,
            market_price=market_price,
            market_value=round(10 * market_price, 2),
        ),),
        observed_at=datetime(2026, 8, 27, 20, 5, tzinfo=UTC),
        history_start_date="2026-08-01",
        history_end_date="2026-08-29",
    )


def test_exact_preview_match_adds_fibonacci_metadata():
    assert match_webull_buy_to_preview(buy_order(), (preview("OPEN"),)) == (
        "MATCHED",
        "MANIPULATION_OPENING_15M",
        7.5,
        6.75,
    )


def test_ambiguous_and_missing_preview_matches_return_metadata_free_status():
    exact = preview("OPEN")
    assert match_webull_buy_to_preview(buy_order(), (exact, dict(exact))) == (
        "AMBIGUOUS", None, None, None,
    )


def test_near_but_not_exact_quantity_is_unmatched():
    order = replace(
        buy_order(),
        total_quantity=10.000001,
        filled_quantity=10.000001,
    )

    assert match_webull_buy_to_preview(order, (preview("OPEN"),)) == (
        "UNMATCHED", None, None, None,
    )


def test_boolean_preview_numeric_evidence_fails_safely():
    malformed = preview("OPEN")
    malformed["quantity"] = True
    with pytest.raises(
        WebullPnlReconciliationError,
        match="^MALFORMED_PREVIEW_EVIDENCE$",
    ):
        match_webull_buy_to_preview(buy_order(), (malformed,))
    assert match_webull_buy_to_preview(buy_order(), (preview("RIVN"),)) == (
        "UNMATCHED", None, None, None,
    )


def test_unmatched_preview_does_not_change_fifo_cost_or_trade_status():
    kwargs = dict(
        previous=None,
        broker=broker_snapshot(),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    without_preview = build_webull_pnl_state(**kwargs)
    unmatched = build_webull_pnl_state(**kwargs, previews=(preview("RIVN"),))

    assert unmatched.trades[0].status == without_preview.trades[0].status == "OPEN"
    assert unmatched.trades[0].buy_price == without_preview.trades[0].buy_price
    assert unmatched.trades[0].gross_realized_pnl == 0
    assert unmatched.trades[0].preview_match_status == "UNMATCHED"


def test_fibonacci_target_crossed_without_sell_remains_open():
    state = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(market_price=8.0),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
        previews=(preview("OPEN"),),
    )

    trade = state.trades[0]
    assert trade.preview_match_status == "MATCHED"
    assert trade.fibonacci_target == 7.5
    assert trade.market_price > trade.fibonacci_target
    assert trade.status == "OPEN"
    assert trade.closed_at is None
    assert trade.gross_realized_pnl == 0
