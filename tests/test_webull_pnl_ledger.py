import json
import os
import stat
from dataclasses import replace
from datetime import UTC, datetime

import pytest

import trading_bot.webull_pnl_ledger as ledger_module
from trading_bot.webull_pnl_broker import WebullPnlOrderSnapshot
from trading_bot.webull_pnl_ledger import (
    WebullPnlLedgerState,
    WebullPnlLedgerStore,
    WebullPnlOpenLot,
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
        trade_key="trade-1",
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
                trade_key="trade-1",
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
                market_price=10.1234567,
                gross_realized_pnl=1.234,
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
    assert committed.trades[0].gross_realized_pnl == 1.23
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
