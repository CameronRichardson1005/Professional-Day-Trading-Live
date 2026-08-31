from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from trading_bot.webull_account_parser import ParsedWebullPosition
from trading_bot.webull_pnl_ledger import (
    WebullPnlLedgerState,
    WebullPnlRealizedMatch,
    WebullPnlTrade,
)
from trading_bot.webull_pnl_reconciler import (
    WebullPnlReconciliationResult,
)
from trading_bot.webull_protective_exit_ownership import (
    WebullProtectiveExitOwnershipError,
    resolve_webull_protective_exit_ownership,
)


NOW = datetime(2026, 8, 31, 20, 0, tzinfo=UTC)


def position(symbol="SOUN", quantity=5.0):
    return ParsedWebullPosition(
        symbol=symbol,
        quantity=quantity,
        market_price=7.0,
        market_value=round(quantity * 7.0, 2),
    )


def trade(
    *,
    trade_key="buy-key-1",
    symbol="SOUN",
    status="PARTIALLY CLOSED",
    initial_quantity=5.0,
    remaining_quantity=4.0,
    preview_match_status="MATCHED",
):
    return WebullPnlTrade(
        trade_key=trade_key,
        symbol=symbol,
        status=status,
        opened_at=NOW - timedelta(days=1),
        closed_at=None,
        initial_quantity=initial_quantity,
        remaining_quantity=remaining_quantity,
        buy_price=7.0,
        last_sell_price=7.5,
        market_price=7.25,
        gross_realized_pnl=0.5,
        gross_unrealized_pnl=1.0,
        strategy_name="QUICK_FLIP",
        fibonacci_target=8.0,
        stop_price=6.5,
        preview_match_status=preview_match_status,
    )


def realized_match(*, quantity=1.0, buy_order_key="buy-key-1"):
    return WebullPnlRealizedMatch(
        match_key="match-1",
        buy_order_key=buy_order_key,
        sell_order_key="sell-key-1",
        symbol="SOUN",
        buy_time=NOW - timedelta(days=1),
        sell_time=NOW - timedelta(minutes=10),
        quantity=quantity,
        buy_price=7.0,
        sell_price=7.5,
        gross_cost=round(quantity * 7.0, 2),
        gross_proceeds=round(quantity * 7.5, 2),
        gross_realized_pnl=round(quantity * 0.5, 2),
        return_pct=round(0.5 / 7.0 * 100, 2),
    )


def reconciliation(
    *,
    trades=None,
    matches=None,
    verified=True,
    outcome="VERIFIED",
    generation=1,
    observed_at=NOW,
):
    state = WebullPnlLedgerState(
        generation=generation,
        verified_at=NOW,
        history_start_date="2026-08-01",
        history_end_date="2026-08-31",
        orders=(),
        open_lots=(),
        realized_matches=(
            (realized_match(),)
            if matches is None
            else tuple(matches)
        ),
        trades=(trade(),) if trades is None else tuple(trades),
        daily_snapshots=(),
    )
    return WebullPnlReconciliationResult(
        verified=verified,
        outcome=outcome,
        state=state,
        daily_snapshot=None,
        observed_at=observed_at,
    )


def resolve(
    result=None,
    *,
    positions=None,
    whole=frozenset(),
    protected=None,
    now=NOW,
):
    return resolve_webull_protective_exit_ownership(
        reconciliation=(
            reconciliation() if result is None else result
        ),
        bot_position_id="buy-key-1",
        broker_positions=(
            (position(),) if positions is None else tuple(positions)
        ),
        whole_symbol_protection=whole,
        protected_quantities=(
            {} if protected is None else protected
        ),
        now=now,
        max_snapshot_age_seconds=60,
    )


def test_matched_trade_resolves_verified_bot_owned_quantity():
    ownership = resolve()

    assert ownership.bot_position_id == "buy-key-1"
    assert ownership.symbol == "SOUN"
    assert ownership.bot_filled_quantity == 5.0
    assert ownership.verified_bot_sold_quantity == 1.0
    assert ownership.bot_remaining_quantity == 4.0
    assert ownership.protected_quantity == 0.0
    assert ownership.broker_position_quantity == 5.0
    assert ownership.safe_exit_quantity == 4
    assert ownership.pnl_generation == 1
    assert ownership.observed_at == NOW


def test_mixed_personal_and_bot_shares_preserve_personal_quantity():
    ownership = resolve(
        positions=(position(quantity=7),),
        protected={"soun": 3},
    )

    assert ownership.protected_quantity == 3.0
    assert ownership.safe_exit_quantity == 4


def test_broker_unprotected_quantity_caps_exit():
    ownership = resolve(
        positions=(position(quantity=3),),
    )

    assert ownership.bot_remaining_quantity == 4.0
    assert ownership.safe_exit_quantity == 3


def test_fractional_broker_availability_rounds_down():
    ownership = resolve(
        positions=(position(quantity=4.75),),
        protected={"SOUN": 1.25},
    )

    assert ownership.safe_exit_quantity == 3


def test_whole_symbol_protection_selects_no_shares():
    with pytest.raises(
        WebullProtectiveExitOwnershipError,
        match="^NO_BOT_OWNED_SHARES_AVAILABLE$",
    ):
        resolve(
            positions=(position(quantity=7),),
            whole=frozenset({"soun"}),
            protected={"SOUN": 1},
        )


@pytest.mark.parametrize(
    "result",
    [
        reconciliation(verified=False),
        reconciliation(outcome="FAILED"),
        replace(reconciliation(), state=None),
        reconciliation(generation=0),
    ],
)
def test_unverified_pnl_truth_blocks_ownership(result):
    with pytest.raises(
        WebullProtectiveExitOwnershipError,
        match="^EXIT_OWNERSHIP_UNVERIFIED$",
    ):
        resolve(result)


@pytest.mark.parametrize(
    "observed_at",
    [
        NOW - timedelta(seconds=61),
        NOW + timedelta(microseconds=1),
        NOW.replace(tzinfo=None),
        None,
    ],
)
def test_stale_missing_or_future_pnl_observation_blocks(observed_at):
    with pytest.raises(
        WebullProtectiveExitOwnershipError,
        match="^EXIT_SNAPSHOT_STALE$",
    ):
        resolve(reconciliation(observed_at=observed_at))


def test_exactly_sixty_seconds_old_is_fresh():
    ownership = resolve(
        reconciliation(
            observed_at=NOW - timedelta(seconds=60)
        )
    )

    assert ownership.safe_exit_quantity == 4


@pytest.mark.parametrize(
    "selected_trade",
    [
        trade(preview_match_status="UNMATCHED"),
        trade(status="REVIEW REQUIRED"),
        trade(status="CLOSED", remaining_quantity=0),
    ],
)
def test_unmatched_or_non_open_trade_blocks(selected_trade):
    with pytest.raises(
        WebullProtectiveExitOwnershipError,
        match="^EXIT_OWNERSHIP_UNVERIFIED$",
    ):
        resolve(reconciliation(trades=(selected_trade,)))


def test_duplicate_bot_position_identity_blocks():
    selected = trade()

    with pytest.raises(
        WebullProtectiveExitOwnershipError,
        match="^EXIT_OWNERSHIP_UNVERIFIED$",
    ):
        resolve(reconciliation(trades=(selected, selected)))


def test_another_matched_open_trade_in_symbol_is_ambiguous():
    with pytest.raises(
        WebullProtectiveExitOwnershipError,
        match="^EXIT_OWNERSHIP_UNVERIFIED$",
    ):
        resolve(reconciliation(trades=(
            trade(),
            trade(
                trade_key="buy-key-2",
                status="OPEN",
                initial_quantity=1,
                remaining_quantity=1,
            ),
        )))


@pytest.mark.parametrize("positions", [(), (position(), position())])
def test_missing_or_duplicate_broker_position_blocks(positions):
    with pytest.raises(
        WebullProtectiveExitOwnershipError,
        match="^EXIT_POSITION_MISMATCH$",
    ):
        resolve(positions=positions)


def test_realized_matches_must_equal_trade_quantity_sold():
    with pytest.raises(
        WebullProtectiveExitOwnershipError,
        match="^EXIT_OWNERSHIP_UNVERIFIED$",
    ):
        resolve(reconciliation(matches=(
            realized_match(quantity=0.5),
        )))


@pytest.mark.parametrize("quantity", [float("nan"), -1, 8])
def test_invalid_protected_quantity_blocks(quantity):
    with pytest.raises(
        WebullProtectiveExitOwnershipError,
        match="^PROTECTED_QUANTITY_UNVERIFIED$",
    ):
        resolve(
            positions=(position(quantity=7),),
            protected={"SOUN": quantity},
        )


def test_naive_clock_blocks_ownership():
    with pytest.raises(
        WebullProtectiveExitOwnershipError,
        match="^EXIT_OWNERSHIP_UNVERIFIED$",
    ):
        resolve(now=NOW.replace(tzinfo=None))
