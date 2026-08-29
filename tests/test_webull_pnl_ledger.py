import json
import os
import stat
from dataclasses import replace
from datetime import UTC, datetime

import pytest

import trading_bot.webull_pnl_ledger as ledger_module
from trading_bot.webull_pnl_broker import WebullPnlOrderSnapshot
from trading_bot.webull_pnl_ledger import (
    WebullDailyPnlSnapshot,
    WebullPnlLedgerState,
    WebullPnlLedgerStore,
    WebullPnlOpenLot,
    WebullPnlRealizedMatch,
    WebullPnlTrade,
)


def test_ledger_round_trip_preserves_verified_state(tmp_path):
    now = datetime(2026, 8, 27, 20, 5, tzinfo=UTC)
    order = WebullPnlOrderSnapshot(
        order_key="client-1:broker-1",
        client_order_id="client-1",
        broker_order_id="broker-1",
        symbol="OPEN",
        side="BUY",
        broker_status="FILLED",
        total_quantity=10,
        limit_price=10,
        filled_quantity=10,
        filled_price=10,
        filled_at=now,
    )
    lot = WebullPnlOpenLot(
        buy_order_key=order.order_key,
        symbol="OPEN",
        opened_at=now,
        initial_quantity=10,
        remaining_quantity=10,
        buy_price=10,
    )
    trade = WebullPnlTrade(
        trade_key=order.order_key,
        symbol="OPEN",
        status="OPEN",
        opened_at=now,
        closed_at=None,
        initial_quantity=10,
        remaining_quantity=10,
        buy_price=10,
        last_sell_price=None,
        market_price=10.25,
        gross_realized_pnl=0,
        gross_unrealized_pnl=2.5,
        strategy_name=None,
        fibonacci_target=None,
        stop_price=None,
        preview_match_status="UNMATCHED",
    )
    state = WebullPnlLedgerState(
        generation=1,
        verified_at=now,
        history_start_date="2026-08-01",
        history_end_date="2026-08-28",
        orders=(order,),
        open_lots=(lot,),
        realized_matches=(),
        trades=(trade,),
        daily_snapshots=(),
    )
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")

    committed = store.commit(state, expected_generation=None)
    reloaded = WebullPnlLedgerStore(store.path).load()

    assert committed == state
    assert reloaded == state
    assert json.loads(store.path.read_text())["version"] == 1


def verified_state(*, generation=1):
    now = datetime(2026, 8, 27, 20, 5, tzinfo=UTC)
    order = WebullPnlOrderSnapshot(
        order_key="client-1:broker-1",
        client_order_id="client-1",
        broker_order_id="broker-1",
        symbol="OPEN",
        side="BUY",
        broker_status="FILLED",
        total_quantity=10,
        limit_price=10,
        filled_quantity=10,
        filled_price=10,
        filled_at=now,
    )
    return WebullPnlLedgerState(
        generation=generation,
        verified_at=now,
        history_start_date="2026-08-01",
        history_end_date="2026-08-28",
        orders=(order,),
        open_lots=(
            WebullPnlOpenLot(
                buy_order_key=order.order_key,
                symbol="OPEN",
                opened_at=now,
                initial_quantity=10,
                remaining_quantity=10,
                buy_price=10,
            ),
        ),
        realized_matches=(),
        trades=(
            WebullPnlTrade(
                trade_key=order.order_key,
                symbol="OPEN",
                status="OPEN",
                opened_at=now,
                closed_at=None,
                initial_quantity=10,
                remaining_quantity=10,
                buy_price=10,
                last_sell_price=None,
                market_price=10.25,
                gross_realized_pnl=0,
                gross_unrealized_pnl=2.5,
                strategy_name=None,
                fibonacci_target=None,
                stop_price=None,
                preview_match_status="UNMATCHED",
            ),
        ),
        daily_snapshots=(),
    )


def closed_verified_state():
    opened_at = datetime(2026, 8, 27, 14, 0, tzinfo=UTC)
    closed_at = datetime(2026, 8, 27, 15, 0, tzinfo=UTC)
    verified_at = datetime(2026, 8, 27, 20, 5, tzinfo=UTC)
    buy = WebullPnlOrderSnapshot(
        order_key="buy-1:broker-buy-1",
        client_order_id="buy-1",
        broker_order_id="broker-buy-1",
        symbol="OPEN",
        side="BUY",
        broker_status="FILLED",
        total_quantity=10,
        limit_price=10,
        filled_quantity=10,
        filled_price=10,
        filled_at=opened_at,
    )
    sell = WebullPnlOrderSnapshot(
        order_key="sell-1:broker-sell-1",
        client_order_id="sell-1",
        broker_order_id="broker-sell-1",
        symbol="OPEN",
        side="SELL",
        broker_status="FILLED",
        total_quantity=10,
        limit_price=11,
        filled_quantity=10,
        filled_price=11,
        filled_at=closed_at,
    )
    match = WebullPnlRealizedMatch(
        match_key="match-1",
        buy_order_key=buy.order_key,
        sell_order_key=sell.order_key,
        symbol="OPEN",
        buy_time=opened_at,
        sell_time=closed_at,
        quantity=10,
        buy_price=10,
        sell_price=11,
        gross_cost=100,
        gross_proceeds=110,
        gross_realized_pnl=10,
        return_pct=10,
    )
    trade = WebullPnlTrade(
        trade_key=buy.order_key,
        symbol="OPEN",
        status="CLOSED",
        opened_at=opened_at,
        closed_at=closed_at,
        initial_quantity=10,
        remaining_quantity=0,
        buy_price=10,
        last_sell_price=11,
        market_price=None,
        gross_realized_pnl=10,
        gross_unrealized_pnl=0,
        strategy_name=None,
        fibonacci_target=None,
        stop_price=None,
        preview_match_status="UNMATCHED",
    )
    snapshot = WebullDailyPnlSnapshot(
        date="2026-08-27",
        version=1,
        generation=1,
        supersedes_generation=None,
        audit_reason="BROKER_HISTORY_VERIFIED",
        verified_at=verified_at,
        closed_trades=1,
        open_trades=0,
        partial_trades=0,
        review_trades=0,
        gross_profit=10,
        gross_loss=0,
        gross_realized_pnl=10,
        gross_unrealized_pnl=0,
        gross_marked_pnl=10,
    )
    return WebullPnlLedgerState(
        generation=1,
        verified_at=verified_at,
        history_start_date="2026-08-01",
        history_end_date="2026-08-28",
        orders=(buy, sell),
        open_lots=(),
        realized_matches=(match,),
        trades=(trade,),
        daily_snapshots=(snapshot,),
    )


def non_fifo_self_consistent_state():
    first_time = datetime(2026, 8, 27, 14, 0, tzinfo=UTC)
    second_time = datetime(2026, 8, 27, 14, 30, tzinfo=UTC)
    sell_time = datetime(2026, 8, 27, 15, 0, tzinfo=UTC)
    verified_at = datetime(2026, 8, 27, 20, 5, tzinfo=UTC)
    buy_one = WebullPnlOrderSnapshot(
        "buy-1:broker-buy-1", "buy-1", "broker-buy-1", "OPEN",
        "BUY", "FILLED", 5, 10, 5, 10, first_time,
    )
    buy_two = WebullPnlOrderSnapshot(
        "buy-2:broker-buy-2", "buy-2", "broker-buy-2", "OPEN",
        "BUY", "FILLED", 5, 20, 5, 20, second_time,
    )
    sell = WebullPnlOrderSnapshot(
        "sell-1:broker-sell-1", "sell-1", "broker-sell-1", "OPEN",
        "SELL", "FILLED", 5, 30, 5, 30, sell_time,
    )
    match = WebullPnlRealizedMatch(
        "tampered-match", buy_two.order_key, sell.order_key, "OPEN",
        second_time, sell_time, 5, 20, 30, 100, 150, 50, 50,
    )
    open_trade = WebullPnlTrade(
        buy_one.order_key, "OPEN", "OPEN", first_time, None,
        5, 5, 10, None, 25, 0, 75, None, None, None, "UNMATCHED",
    )
    closed_trade = WebullPnlTrade(
        buy_two.order_key, "OPEN", "CLOSED", second_time, sell_time,
        5, 0, 20, 30, None, 50, 0, None, None, None, "UNMATCHED",
    )
    lot = WebullPnlOpenLot(
        buy_one.order_key, "OPEN", first_time, 5, 5, 10,
    )
    snapshot = WebullDailyPnlSnapshot(
        "2026-08-27", 1, 1, None, "BROKER_HISTORY_VERIFIED",
        verified_at, 1, 1, 0, 0, 50, 0, 50, 75, 125,
    )
    return WebullPnlLedgerState(
        1, verified_at, "2026-08-01", "2026-08-28",
        (buy_one, buy_two, sell), (lot,), (match,),
        (open_trade, closed_trade), (snapshot,),
    )


def test_commit_rejects_self_consistent_non_fifo_allocation(tmp_path):
    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        WebullPnlLedgerStore(tmp_path / "pnl.json").commit(
            non_fifo_self_consistent_state(),
            expected_generation=None,
        )


_RELATIONAL_CASES = (
    "order_key_composition",
    "lot_reference",
    "match_buy_reference",
    "match_sell_reference",
    "lot_trade_quantity",
    "realized_arithmetic",
    "snapshot_arithmetic",
    "snapshot_counts",
    "duplicate_open_lot",
)


def relationally_invalid_state(case):
    if case in {
        "order_key_composition",
        "lot_reference",
        "lot_trade_quantity",
        "duplicate_open_lot",
    }:
        state = verified_state()
        order = state.orders[0]
        lot = state.open_lots[0]
        trade = state.trades[0]
        if case == "order_key_composition":
            invalid_key = "not-composed"
            return replace(
                state,
                orders=(replace(order, order_key=invalid_key),),
                open_lots=(replace(lot, buy_order_key=invalid_key),),
                trades=(replace(trade, trade_key=invalid_key),),
            )
        if case == "lot_reference":
            return replace(
                state,
                open_lots=(replace(lot, buy_order_key="missing-buy"),),
            )
        if case == "lot_trade_quantity":
            return replace(
                state,
                open_lots=(replace(lot, remaining_quantity=9),),
            )
        return replace(state, open_lots=(lot, lot))

    state = closed_verified_state()
    match = state.realized_matches[0]
    snapshot = state.daily_snapshots[0]
    if case == "match_buy_reference":
        return replace(
            state,
            realized_matches=(replace(match, buy_order_key="missing-buy"),),
        )
    if case == "match_sell_reference":
        return replace(
            state,
            realized_matches=(replace(match, sell_order_key="missing-sell"),),
        )
    if case == "realized_arithmetic":
        return replace(
            state,
            realized_matches=(replace(match, gross_cost=99),),
        )
    if case == "snapshot_arithmetic":
        return replace(
            state,
            daily_snapshots=(replace(snapshot, gross_marked_pnl=9),),
        )
    return replace(
        state,
        daily_snapshots=(replace(
            snapshot,
            closed_trades=0,
            open_trades=1,
        ),),
    )


@pytest.mark.parametrize("case", _RELATIONAL_CASES)
def test_commit_rejects_relationally_inconsistent_candidate(case, tmp_path):
    """Record-local validity cannot make a contradictory ledger authoritative."""
    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        WebullPnlLedgerStore(tmp_path / "pnl.json").commit(
            relationally_invalid_state(case),
            expected_generation=None,
        )


def tamper_relational_payload(payload, case):
    state = payload["state"]
    if case == "order_key_composition":
        state["orders"][0]["order_key"] = "not-composed"
        state["open_lots"][0]["buy_order_key"] = "not-composed"
        state["trades"][0]["trade_key"] = "not-composed"
    elif case == "lot_reference":
        state["open_lots"][0]["buy_order_key"] = "missing-buy"
    elif case == "match_buy_reference":
        state["realized_matches"][0]["buy_order_key"] = "missing-buy"
    elif case == "match_sell_reference":
        state["realized_matches"][0]["sell_order_key"] = "missing-sell"
    elif case == "lot_trade_quantity":
        state["open_lots"][0]["remaining_quantity"] = 9
    elif case == "realized_arithmetic":
        state["realized_matches"][0]["gross_cost"] = 99
    elif case == "snapshot_arithmetic":
        state["daily_snapshots"][0]["gross_marked_pnl"] = 9
    elif case == "snapshot_counts":
        state["daily_snapshots"][0]["closed_trades"] = 0
        state["daily_snapshots"][0]["open_trades"] = 1
    else:
        state["open_lots"].append(dict(state["open_lots"][0]))


@pytest.mark.parametrize("case", _RELATIONAL_CASES)
def test_load_rejects_relationally_tampered_ledger(case, tmp_path):
    """Restart validation must reject the same contradictions from JSON."""
    base = (
        verified_state()
        if case in {
            "order_key_composition",
            "lot_reference",
            "lot_trade_quantity",
            "duplicate_open_lot",
        }
        else closed_verified_state()
    )
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(base, expected_generation=None)
    payload = json.loads(store.path.read_text(encoding="utf-8"))
    tamper_relational_payload(payload, case)
    store.path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        store.load()


@pytest.mark.parametrize("number", [float("nan"), float("inf")])
def test_commit_rejects_non_finite_numbers(number, tmp_path):
    state = verified_state()
    invalid = replace(
        state,
        trades=(replace(state.trades[0], market_price=number),),
    )

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        WebullPnlLedgerStore(tmp_path / "pnl.json").commit(
            invalid,
            expected_generation=None,
        )


@pytest.mark.parametrize(
    "contents",
    [
        '{"version": 1, "state": {"generation": NaN}}',
        '{"version": Infinity, "state": {}}',
    ],
)
def test_load_rejects_non_standard_json_number_constants(contents, tmp_path):
    path = tmp_path / "pnl.json"
    path.write_text(contents, encoding="utf-8")
    os.chmod(path, 0o600)

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        WebullPnlLedgerStore(path).load()


@pytest.mark.parametrize(
    ("field", "value"),
    [("unexpected", "value"), ("Account ID", "sensitive")],
)
def test_load_rejects_unknown_or_sensitive_persisted_fields(
    field,
    value,
    tmp_path,
):
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified_state(), expected_generation=None)
    payload = json.loads(store.path.read_text(encoding="utf-8"))
    payload["state"][field] = value
    store.path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        store.load()


def test_load_rejects_unsupported_version(tmp_path):
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified_state(), expected_generation=None)
    payload = json.loads(store.path.read_text(encoding="utf-8"))
    payload["version"] = 2
    store.path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        store.load()


def test_load_rejects_non_integer_schema_version(tmp_path):
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified_state(), expected_generation=None)
    payload = json.loads(store.path.read_text(encoding="utf-8"))
    payload["version"] = 1.0
    store.path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        store.load()


def test_commit_rejects_duplicate_order_keys(tmp_path):
    state = verified_state()
    invalid = replace(state, orders=(state.orders[0], state.orders[0]))

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        WebullPnlLedgerStore(tmp_path / "pnl.json").commit(
            invalid,
            expected_generation=None,
        )


def test_commit_rejects_stale_generation_without_changing_file(tmp_path):
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified_state(), expected_generation=None)
    before = store.path.read_bytes()

    with pytest.raises(
        ledger_module.WebullPnlLedgerConflictError,
        match="^PNL_LEDGER_GENERATION_CONFLICT$",
    ):
        store.commit(verified_state(generation=2), expected_generation=0)

    assert store.path.read_bytes() == before


def test_commit_preserves_verified_file_when_temp_fsync_fails(
    monkeypatch,
    tmp_path,
):
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified_state(), expected_generation=None)
    before = store.path.read_bytes()

    def fail_fsync(_descriptor):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(ledger_module.os, "fsync", fail_fsync)

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_PERSISTENCE_FAILED$",
    ):
        store.commit(verified_state(generation=2), expected_generation=1)

    assert store.path.read_bytes() == before


def test_commit_creates_owner_only_file_and_restarted_store_loads_it(tmp_path):
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    state = verified_state()

    store.commit(state, expected_generation=None)

    assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
    assert WebullPnlLedgerStore(store.path).load() == state


def test_load_rejects_existing_ledger_without_owner_only_mode(tmp_path):
    """A permissive private-ledger mode must fail closed under the lock."""
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified_state(), expected_generation=None)
    os.chmod(store.path, 0o644)

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_PERSISTENCE_FAILED$",
    ):
        store.load()


def test_commit_normalizes_ledger_values(tmp_path):
    state = verified_state()
    unnormalized = replace(
        state,
        orders=(
            replace(
                state.orders[0],
                symbol=" open ",
                side=" buy ",
                broker_status=" filled ",
                total_quantity=10.1234567,
                limit_price=10.1234567,
                filled_quantity=10.1234567,
                filled_price=10.1234567,
            ),
        ),
        open_lots=(
            replace(
                state.open_lots[0],
                symbol=" open ",
                initial_quantity=10.1234567,
                remaining_quantity=10.1234567,
                buy_price=10.1234567,
            ),
        ),
        trades=(
            replace(
                state.trades[0],
                symbol=" open ",
                status=" open ",
                initial_quantity=10.1234567,
                remaining_quantity=10.1234567,
                buy_price=10.1234567,
                market_price=10.3555001,
                gross_realized_pnl=0.004,
                gross_unrealized_pnl=2.345,
            ),
        ),
    )

    committed = WebullPnlLedgerStore(tmp_path / "pnl.json").commit(
        unnormalized,
        expected_generation=None,
    )

    assert committed.orders[0].symbol == "OPEN"
    assert committed.orders[0].total_quantity == 10.123457
    assert committed.orders[0].limit_price == 10.1235
    assert committed.trades[0].status == "OPEN"
    assert committed.trades[0].gross_realized_pnl == 0.0
    assert committed.trades[0].gross_unrealized_pnl == 2.35


def test_commit_rejects_positive_fill_without_price_and_timestamp(tmp_path):
    state = verified_state()
    invalid = replace(
        state,
        orders=(
            replace(
                state.orders[0],
                filled_price=None,
                filled_at=None,
            ),
        ),
    )

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        WebullPnlLedgerStore(tmp_path / "pnl.json").commit(
            invalid,
            expected_generation=None,
        )


def test_commit_rejects_closed_trade_before_it_opened(tmp_path):
    state = verified_state()
    invalid = replace(
        state,
        trades=(
            replace(
                state.trades[0],
                status="CLOSED",
                remaining_quantity=0,
                closed_at=datetime(2026, 8, 27, 20, 4, tzinfo=UTC),
            ),
        ),
    )

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        WebullPnlLedgerStore(tmp_path / "pnl.json").commit(
            invalid,
            expected_generation=None,
        )


def test_commit_returns_committed_state_when_parent_fsync_fails_after_replace(
    monkeypatch,
    tmp_path,
):
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified_state(), expected_generation=None)
    next_state = verified_state(generation=2)
    original_fsync = ledger_module.os.fsync
    calls = 0

    def fail_parent_fsync(descriptor):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated parent fsync failure")
        original_fsync(descriptor)

    monkeypatch.setattr(ledger_module.os, "fsync", fail_parent_fsync)

    assert store.commit(next_state, expected_generation=1) == next_state

    monkeypatch.setattr(ledger_module.os, "fsync", original_fsync)
    assert store.load() == next_state


def test_commit_returns_committed_state_when_unlock_fails_after_replace(
    monkeypatch,
    tmp_path,
):
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified_state(), expected_generation=None)
    next_state = verified_state(generation=2)
    original_flock = ledger_module.flock

    def fail_unlock(descriptor, operation):
        if operation == ledger_module.LOCK_UN:
            raise OSError("simulated unlock failure")
        original_flock(descriptor, operation)

    monkeypatch.setattr(ledger_module, "flock", fail_unlock)

    assert store.commit(next_state, expected_generation=1) == next_state

    monkeypatch.setattr(ledger_module, "flock", original_flock)
    assert store.load() == next_state


def test_commit_returns_committed_state_when_lock_close_fails_after_replace(
    monkeypatch,
    tmp_path,
):
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified_state(), expected_generation=None)
    next_state = verified_state(generation=2)
    original_fdopen = ledger_module.os.fdopen

    class CloseFailingLockFile:
        def __init__(self, file):
            self._file = file

        def __getattr__(self, name):
            return getattr(self._file, name)

        def close(self):
            self._file.close()
            raise OSError("simulated lock close failure")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    def fail_lock_close(descriptor, mode, *args, **kwargs):
        file = original_fdopen(descriptor, mode, *args, **kwargs)
        if mode == "a+b":
            return CloseFailingLockFile(file)
        return file

    monkeypatch.setattr(ledger_module.os, "fdopen", fail_lock_close)

    assert store.commit(next_state, expected_generation=1) == next_state

    monkeypatch.setattr(ledger_module.os, "fdopen", original_fdopen)
    assert store.load() == next_state


@pytest.mark.parametrize(
    "changes",
    [
        {"total_quantity": 0.0000004, "filled_quantity": 0.0000004},
        {"limit_price": 0.00004},
    ],
)
def test_commit_rejects_required_positive_values_that_round_to_zero(
    changes,
    tmp_path,
):
    state = verified_state()
    invalid = replace(
        state,
        orders=(replace(state.orders[0], **changes),),
    )

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        WebullPnlLedgerStore(tmp_path / "pnl.json").commit(
            invalid,
            expected_generation=None,
        )


@pytest.mark.parametrize("oversized", [10 ** 1000])
def test_commit_maps_oversized_numeric_conversion_to_stable_error(
    oversized,
    tmp_path,
):
    state = verified_state()
    invalid = replace(
        state,
        orders=(replace(state.orders[0], total_quantity=oversized),),
    )

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        WebullPnlLedgerStore(tmp_path / "pnl.json").commit(
            invalid,
            expected_generation=None,
        )


def test_load_maps_oversized_numeric_conversion_to_stable_error(tmp_path):
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified_state(), expected_generation=None)
    payload = json.loads(store.path.read_text(encoding="utf-8"))
    payload["state"]["orders"][0]["total_quantity"] = 10 ** 1000
    store.path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        store.load()


def test_load_rejects_duplicate_top_level_json_members(tmp_path):
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified_state(), expected_generation=None)
    payload = json.loads(store.path.read_text(encoding="utf-8"))
    store.path.write_text(
        '{"version": 1, "version": 1, "state": '
        + json.dumps(payload["state"])
        + "}",
        encoding="utf-8",
    )

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        store.load()


def test_load_rejects_duplicate_nested_json_members(tmp_path):
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")
    store.commit(verified_state(), expected_generation=None)
    encoded = store.path.read_text(encoding="utf-8")
    store.path.write_text(
        encoded.replace(
            '"generation": 1,',
            '"generation": 1, "generation": 1,',
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        ledger_module.WebullPnlLedgerError,
        match="^PNL_LEDGER_INVALID$",
    ):
        store.load()
