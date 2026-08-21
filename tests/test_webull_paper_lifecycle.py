from datetime import UTC, datetime, timedelta

import pytest

from trading_bot.webull_paper_lifecycle import (
    CompletedBar,
    PaperLifecycleError,
    WebullPaperLifecycleTracker,
)
from trading_bot.webull_paper_order_store import (
    WebullPaperOrderRecord,
    WebullPaperOrderStore,
)


def completed_bar(**changes):
    values = {
        "symbol": "OPEN",
        "started_at": datetime(2026, 8, 21, 14, 0, tzinfo=UTC),
        "ended_at": datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
        "open_price": 7.05,
        "high_price": 7.20,
        "low_price": 6.95,
        "close_price": 7.10,
    }
    values.update(changes)
    return CompletedBar(**values)


def store_with_pending_open_order(
    tmp_path,
    limit_price,
    submitted_at=datetime(2026, 8, 21, 13, 55, tzinfo=UTC),
    target_price=7.50,
    stop_price=6.75,
):
    store = WebullPaperOrderStore(tmp_path / "paper_orders.json")
    store.add(
        WebullPaperOrderRecord(
            paper_order_id="paper-1",
            approval_reference="approval-1",
            idempotency_key="key-1",
            symbol="OPEN",
            side="BUY",
            quantity=10,
            limit_price=limit_price,
            proposed_exposure=limit_price * 10,
            status="PAPER SUBMITTED",
            created_at=submitted_at - timedelta(minutes=1),
            submitted_at=submitted_at,
            safety_reason="TEST",
            target_price=target_price,
            stop_price=stop_price,
        )
    )
    return store


def test_completed_bar_normalizes_symbol_and_prices():
    bar = CompletedBar(
        symbol=" open ",
        started_at=datetime(2026, 8, 21, 14, 0, tzinfo=UTC),
        ended_at=datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
        open_price=7,
        high_price=7.2,
        low_price=6.9,
        close_price=7.1,
    )

    assert bar.symbol == "OPEN"
    assert bar.open_price == 7.0


def test_pending_order_stays_pending_when_limit_is_not_touched(tmp_path):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    tracker = WebullPaperLifecycleTracker(store=store)

    results = tracker.process_completed_bars([
        completed_bar(low_price=7.01, close_price=7.05)
    ])

    persisted = WebullPaperOrderStore(store.path).load()["paper-1"]
    assert persisted.lifecycle_status == "ENTRY PENDING"
    assert results[0].outcome == "LIMIT_NOT_REACHED"
    assert results[0].changed is False


def test_pending_order_opens_at_requested_limit(tmp_path):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    bar = completed_bar(low_price=6.95, high_price=7.20, close_price=7.10)

    result = (
        WebullPaperLifecycleTracker(store=store)
        .process_completed_bars([bar])[0]
    )
    persisted = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert result.previous_status == "ENTRY PENDING"
    assert result.resulting_status == "OPEN"
    assert result.outcome == "ENTRY_FILLED"
    assert persisted.fill_price == 7.00
    assert persisted.filled_at == bar.ended_at
    assert persisted.highest_price == 7.20
    assert persisted.lowest_price == 6.95
    assert persisted.closed_at is None


def test_pending_order_gap_down_fill_includes_requested_limit_in_extrema(
    tmp_path,
):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    bar = completed_bar(
        open_price=6.90,
        high_price=6.95,
        low_price=6.80,
        close_price=6.85,
    )

    result = (
        WebullPaperLifecycleTracker(store=store)
        .process_completed_bars([bar])[0]
    )
    persisted = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert result.outcome == "ENTRY_FILLED"
    assert persisted.fill_price == 7.00
    assert persisted.highest_price == 7.00
    assert persisted.lowest_price == 6.80


def test_pending_order_ignores_bar_before_submission(tmp_path):
    store = store_with_pending_open_order(
        tmp_path,
        limit_price=7.00,
        submitted_at=datetime(2026, 8, 21, 14, 10, tzinfo=UTC),
    )
    before = store.path.read_bytes()

    result = WebullPaperLifecycleTracker(store=store).process_completed_bars([
        completed_bar(low_price=6.95)
    ])[0]

    assert result.outcome == "BAR_BEFORE_SUBMISSION"
    assert result.changed is False
    assert store.path.read_bytes() == before


def test_pending_order_without_lifecycle_prices_is_unchanged(tmp_path):
    store = store_with_pending_open_order(
        tmp_path,
        limit_price=7.00,
        target_price=None,
        stop_price=None,
    )
    before = store.path.read_bytes()

    result = WebullPaperLifecycleTracker(store=store).process_completed_bars([
        completed_bar(low_price=6.95)
    ])[0]

    assert result.outcome == "LIFECYCLE_PRICES_MISSING"
    assert result.changed is False
    assert store.path.read_bytes() == before


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"symbol": " "}, "BAR_SYMBOL_REQUIRED"),
        ({"started_at": datetime(2026, 8, 21, 14, 0)}, "BAR_TIMEZONE_REQUIRED"),
        ({"ended_at": datetime(2026, 8, 21, 14, 0, tzinfo=UTC)}, "BAR_TIME_RANGE_INVALID"),
        ({"open_price": float("nan")}, "BAR_PRICE_INVALID"),
        ({"low_price": 7.1}, "BAR_OHLC_INVALID"),
        ({"high_price": 6.9}, "BAR_OHLC_INVALID"),
    ],
)
def test_completed_bar_rejects_invalid_values(changes, code):
    values = {
        "symbol": "OPEN",
        "started_at": datetime(2026, 8, 21, 14, 0, tzinfo=UTC),
        "ended_at": datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
        "open_price": 7.0,
        "high_price": 7.2,
        "low_price": 6.9,
        "close_price": 7.1,
    }
    values.update(changes)

    with pytest.raises(PaperLifecycleError, match=code):
        CompletedBar(**values)
