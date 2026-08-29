from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from trading_bot.webull_paper_lifecycle import (
    CompletedBar,
    PaperLifecycleError,
    WebullPaperLifecycleTracker,
)
from trading_bot.webull_paper_order_store import (
    WebullPaperOrderRecord,
    WebullPaperOrderStore,
    WebullPaperOrderStoreError,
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


def completed_bar_at(ended_at, **changes):
    ended = datetime.fromisoformat(
        f"2026-08-21T{ended_at}:00+00:00"
    )
    return completed_bar(
        started_at=ended - timedelta(minutes=5),
        ended_at=ended,
        **changes,
    )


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


def store_with_open_order(
    tmp_path,
    fill_price,
    filled_at=datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
):
    store = store_with_pending_open_order(
        tmp_path,
        limit_price=fill_price,
    )
    pending = store.load()["paper-1"]
    store.update(
        replace(
            pending,
            lifecycle_status="OPEN",
            filled_at=filled_at,
            fill_price=fill_price,
            highest_price=fill_price,
            lowest_price=fill_price,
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


def test_completed_bar_normalizes_aware_timestamps_to_utc():
    new_york = ZoneInfo("America/New_York")

    bar = completed_bar(
        started_at=datetime(2026, 8, 21, 10, 0, tzinfo=new_york),
        ended_at=datetime(2026, 8, 21, 10, 5, tzinfo=new_york),
    )

    assert bar.started_at == datetime(2026, 8, 21, 14, 0, tzinfo=UTC)
    assert bar.ended_at == datetime(2026, 8, 21, 14, 5, tzinfo=UTC)
    assert bar.started_at.tzinfo is UTC
    assert bar.ended_at.tzinfo is UTC


def test_pending_order_stays_pending_when_limit_is_not_touched(tmp_path):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    tracker = WebullPaperLifecycleTracker(store=store)
    bar = completed_bar(low_price=7.01, close_price=7.05)

    results = tracker.process_completed_bars([bar])

    persisted = WebullPaperOrderStore(store.path).load()["paper-1"]
    assert persisted.lifecycle_status == "ENTRY PENDING"
    assert persisted.last_observed_bar_end == bar.ended_at
    assert results[0].outcome == "LIMIT_NOT_REACHED"
    assert results[0].changed is True


def test_pending_watermark_survives_restart_and_rejects_old_bars(
    tmp_path,
):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    no_touch = completed_bar_at(
        "14:10",
        low_price=7.01,
        close_price=7.05,
    )

    first = WebullPaperLifecycleTracker(
        store=store
    ).process_completed_bars([no_touch])[0]
    restarted = WebullPaperLifecycleTracker(
        store=WebullPaperOrderStore(store.path)
    )
    results = restarted.process_completed_bars([
        completed_bar_at("14:05", low_price=6.95),
        completed_bar(
            started_at=datetime(2026, 8, 21, 14, 9, tzinfo=UTC),
            ended_at=datetime(2026, 8, 21, 14, 15, tzinfo=UTC),
            low_price=6.95,
        ),
    ])
    persisted = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert first.outcome == "LIMIT_NOT_REACHED"
    assert first.changed is True
    assert [result.outcome for result in results] == [
        "STALE_BAR",
        "STALE_BAR",
    ]
    assert persisted.lifecycle_status == "ENTRY PENDING"
    assert persisted.last_observed_bar_end == no_touch.ended_at


@pytest.mark.parametrize(
    "submitted_at",
    [
        datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
        datetime(2026, 8, 21, 14, 2, tzinfo=UTC),
    ],
    ids=["bar-ends-at-submission", "bar-straddles-submission"],
)
def test_pending_order_rejects_bar_started_before_submission(
    tmp_path,
    submitted_at,
):
    store = store_with_pending_open_order(
        tmp_path,
        limit_price=7.00,
        submitted_at=submitted_at,
    )
    before = store.path.read_bytes()

    result = WebullPaperLifecycleTracker(
        store=store
    ).process_completed_bars([
        completed_bar(low_price=6.95)
    ])[0]

    assert result.outcome == "BAR_BEFORE_SUBMISSION"
    assert result.changed is False
    assert store.load()["paper-1"].lifecycle_status == "ENTRY PENDING"
    assert store.path.read_bytes() == before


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


def test_entry_bar_touching_target_and_stop_only_opens_order(tmp_path):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    bar = completed_bar(
        high_price=7.55,
        low_price=6.70,
        close_price=7.10,
    )

    result = WebullPaperLifecycleTracker(store=store).process_completed_bars([
        bar
    ])[0]
    persisted = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert result.outcome == "ENTRY_FILLED"
    assert persisted.lifecycle_status == "OPEN"
    assert persisted.last_observed_bar_end == bar.ended_at
    assert persisted.closed_at is None
    assert persisted.exit_price is None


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
    ("high_price", "low_price", "expected_reason", "expected_exit"),
    [
        (7.55, 6.70, "STOP", 6.75),
        (7.55, 6.90, "TARGET", 7.50),
    ],
)
def test_open_order_closes_at_conservative_level(
    tmp_path, high_price, low_price, expected_reason, expected_exit
):
    store = store_with_open_order(tmp_path, fill_price=7.00)
    bar = completed_bar(
        started_at=datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
        ended_at=datetime(2026, 8, 21, 14, 10, tzinfo=UTC),
        high_price=high_price,
        low_price=low_price,
        close_price=7.20,
    )

    WebullPaperLifecycleTracker(store=store).process_completed_bars([bar])
    record = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert record.lifecycle_status == "CLOSED"
    assert record.exit_reason == expected_reason
    assert record.exit_price == expected_exit


def test_closed_order_persists_excursion_and_performance_metrics(tmp_path):
    store = store_with_open_order(tmp_path, fill_price=7.00)
    WebullPaperLifecycleTracker(store=store).process_completed_bars([
        completed_bar(
            started_at=datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
            ended_at=datetime(2026, 8, 21, 14, 10, tzinfo=UTC),
            high_price=7.55,
            low_price=6.70,
            close_price=7.20,
        )
    ])

    record = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert record.highest_price == 7.55
    assert record.lowest_price == 6.70
    assert record.mfe_pct == round((7.55 - 7.00) / 7.00 * 100, 6)
    assert record.mae_pct == round((6.70 - 7.00) / 7.00 * 100, 6)
    assert record.realized_pnl == -2.50
    assert record.return_pct == round((6.75 - 7.00) / 7.00 * 100, 6)


def test_open_order_time_exits_at_completed_bar_close(tmp_path):
    new_york = ZoneInfo("America/New_York")
    store = store_with_open_order(tmp_path, fill_price=7.00)
    bar = completed_bar(
        started_at=datetime(2026, 8, 21, 15, 50, tzinfo=new_york),
        ended_at=datetime(2026, 8, 21, 15, 55, tzinfo=new_york),
        high_price=7.40,
        low_price=6.90,
        close_price=7.20,
    )

    WebullPaperLifecycleTracker(store=store).process_completed_bars([bar])
    record = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert record.lifecycle_status == "CLOSED"
    assert record.exit_reason == "TIME EXIT"
    assert record.exit_price == 7.20
    assert record.closed_at == bar.ended_at


def test_restart_and_bar_replay_are_idempotent(tmp_path):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    bars = [
        completed_bar_at(
            "14:05",
            low_price=6.95,
            high_price=7.20,
            close_price=7.10,
        ),
        completed_bar_at(
            "14:10",
            low_price=6.90,
            high_price=7.55,
            close_price=7.45,
        ),
    ]

    WebullPaperLifecycleTracker(store=store).process_completed_bars(
        bars[:1]
    )
    restarted = WebullPaperLifecycleTracker(
        store=WebullPaperOrderStore(store.path)
    )
    continued = restarted.process_completed_bars(bars)
    first_bytes = store.path.read_bytes()
    results = restarted.process_completed_bars(bars)

    assert store.path.read_bytes() == first_bytes
    assert [result.outcome for result in continued] == [
        "STALE_BAR",
        "TARGET",
    ]
    assert all(result.changed is False for result in results)
    assert [result.outcome for result in results] == [
        "ALREADY_CLOSED",
        "ALREADY_CLOSED",
    ]
    assert (
        WebullPaperOrderStore(store.path).load()["paper-1"].exit_reason
        == "TARGET"
    )


def test_open_order_rejects_successor_overlapping_entry_bar(tmp_path):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    entry_bar = completed_bar_at("14:05", low_price=6.95)
    overlapping_target_bar = completed_bar(
        started_at=datetime(2026, 8, 21, 14, 4, tzinfo=UTC),
        ended_at=datetime(2026, 8, 21, 14, 10, tzinfo=UTC),
        high_price=7.55,
        low_price=6.90,
        close_price=7.45,
    )
    tracker = WebullPaperLifecycleTracker(store=store)
    tracker.process_completed_bars([entry_bar])
    before = store.path.read_bytes()

    result = tracker.process_completed_bars([overlapping_target_bar])[0]
    persisted = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert result.outcome == "STALE_BAR"
    assert result.changed is False
    assert persisted.lifecycle_status == "OPEN"
    assert persisted.last_observed_bar_end == entry_bar.ended_at
    assert store.path.read_bytes() == before


def test_restart_rejects_bar_older_than_persisted_watermark(tmp_path):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    tracker = WebullPaperLifecycleTracker(store=store)
    tracker.process_completed_bars([
        completed_bar_at("14:05", low_price=6.95),
        completed_bar_at(
            "14:15",
            high_price=7.30,
            low_price=6.90,
            close_price=7.10,
        ),
    ])
    before = store.path.read_bytes()

    result = WebullPaperLifecycleTracker(
        store=WebullPaperOrderStore(store.path)
    ).process_completed_bars([
        completed_bar_at(
            "14:10",
            high_price=7.55,
            low_price=6.70,
            close_price=7.20,
        )
    ])[0]
    persisted = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert result.outcome == "STALE_BAR"
    assert result.changed is False
    assert persisted.lifecycle_status == "OPEN"
    assert persisted.highest_price == 7.30
    assert persisted.lowest_price == 6.90
    assert persisted.last_observed_bar_end == datetime(
        2026, 8, 21, 14, 15, tzinfo=UTC
    )
    assert store.path.read_bytes() == before


def test_concurrent_tracker_cannot_regress_closed_order(tmp_path):
    real_store = store_with_open_order(tmp_path, fill_price=7.00)
    closer = WebullPaperLifecycleTracker(
        store=WebullPaperOrderStore(real_store.path)
    )
    close_bar = completed_bar(
        started_at=datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
        ended_at=datetime(2026, 8, 21, 14, 10, tzinfo=UTC),
        high_price=7.55,
        low_price=6.90,
        close_price=7.45,
    )

    class InterleavingStore:
        def __init__(self):
            self.interleaved = False

        def load(self):
            return real_store.load()

        def close_from_other_tracker(self):
            if not self.interleaved:
                self.interleaved = True
                closer.process_completed_bars([close_bar])

        def update(self, record):
            self.close_from_other_tracker()
            return real_store.update(record)

        def update_if_current(
            self,
            record,
            *,
            expected_lifecycle_status,
            expected_last_observed_bar_end,
        ):
            self.close_from_other_tracker()
            return real_store.update_if_current(
                record,
                expected_lifecycle_status=expected_lifecycle_status,
                expected_last_observed_bar_end=(
                    expected_last_observed_bar_end
                ),
            )

    stale_tracker = WebullPaperLifecycleTracker(
        store=InterleavingStore()
    )
    result = stale_tracker.process_completed_bars([
        completed_bar(
            started_at=datetime(2026, 8, 21, 14, 10, tzinfo=UTC),
            ended_at=datetime(2026, 8, 21, 14, 15, tzinfo=UTC),
            high_price=7.30,
            low_price=6.90,
            close_price=7.10,
        )
    ])[0]
    persisted = real_store.load()["paper-1"]

    assert result.outcome == "CONCURRENT_UPDATE"
    assert result.changed is False
    assert result.resulting_status == "CLOSED"
    assert persisted.lifecycle_status == "CLOSED"
    assert persisted.exit_reason == "TARGET"


def test_replaying_watermarked_open_bar_does_not_persist(tmp_path):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    entry_bar = completed_bar_at("14:05", low_price=6.95)
    observation = completed_bar_at(
        "14:10",
        high_price=7.30,
        low_price=6.90,
        close_price=7.10,
    )
    tracker = WebullPaperLifecycleTracker(store=store)
    tracker.process_completed_bars([entry_bar, observation])
    before = store.path.read_bytes()

    result = tracker.process_completed_bars([observation])[0]

    assert result.outcome == "STALE_BAR"
    assert result.changed is False
    assert store.path.read_bytes() == before


def test_persistence_failure_raises_sanitized_lifecycle_error(tmp_path):
    real_store = store_with_pending_open_order(
        tmp_path,
        limit_price=7.00,
    )

    class FailingUpdateStore:
        def load(self):
            return real_store.load()

        def update(self, record):
            raise WebullPaperOrderStoreError("write failed")

        def update_if_current(self, record, **expected):
            raise WebullPaperOrderStoreError("write failed")

    with pytest.raises(
        PaperLifecycleError,
        match="^LIFECYCLE_PERSISTENCE_FAILED$",
    ):
        WebullPaperLifecycleTracker(
            store=FailingUpdateStore()
        ).process_completed_bars([
            completed_bar(low_price=6.95)
        ])

    assert (
        WebullPaperOrderStore(real_store.path)
        .load()["paper-1"]
        .lifecycle_status
        == "ENTRY PENDING"
    )


def test_initial_store_failure_raises_sanitized_lifecycle_error(tmp_path):
    path = tmp_path / "private-account-id-paper-orders.json"
    path.write_text("{corrupt secret details", encoding="utf-8")

    with pytest.raises(
        PaperLifecycleError,
        match="^LIFECYCLE_STORE_UNAVAILABLE$",
    ) as error:
        WebullPaperLifecycleTracker(
            store=WebullPaperOrderStore(path)
        ).process_completed_bars([completed_bar()])

    assert str(path) not in str(error.value)
    assert "corrupt" not in str(error.value).lower()


def test_open_order_records_watermark_without_extrema_change(tmp_path):
    store = store_with_open_order(tmp_path, fill_price=7.00)
    tracker = WebullPaperLifecycleTracker(store=store)
    tracker.process_completed_bars([
        completed_bar(
            started_at=datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
            ended_at=datetime(2026, 8, 21, 14, 10, tzinfo=UTC),
            high_price=7.20,
            low_price=6.90,
        )
    ])
    result = tracker.process_completed_bars([
        completed_bar(
            started_at=datetime(2026, 8, 21, 14, 10, tzinfo=UTC),
            ended_at=datetime(2026, 8, 21, 14, 15, tzinfo=UTC),
            high_price=7.10,
            low_price=6.95,
        )
    ])[0]
    persisted = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert result.outcome == "OPEN_OBSERVATION_RECORDED"
    assert result.changed is True
    assert persisted.highest_price == 7.20
    assert persisted.lowest_price == 6.90
    assert persisted.last_observed_bar_end == datetime(
        2026, 8, 21, 14, 15, tzinfo=UTC
    )


def test_sub_four_decimal_extrema_replay_does_not_repeat_write(tmp_path):
    store = store_with_open_order(tmp_path, fill_price=7.00)
    observation = completed_bar(
        started_at=datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
        ended_at=datetime(2026, 8, 21, 14, 10, tzinfo=UTC),
        open_price=7.0,
        high_price=7.00004,
        low_price=7.0,
        close_price=7.0,
    )
    tracker = WebullPaperLifecycleTracker(store=store)

    tracker.process_completed_bars([observation])
    first_bytes = store.path.read_bytes()
    replay = tracker.process_completed_bars([observation])[0]
    persisted = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert persisted.highest_price == 7.0
    assert persisted.last_observed_bar_end == observation.ended_at
    assert replay.outcome == "STALE_BAR"
    assert replay.changed is False
    assert store.path.read_bytes() == first_bytes


def test_orders_with_missing_prices_do_not_block_other_orders(tmp_path):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    first = store.load()["paper-1"]
    store.update(
        replace(first, target_price=None, stop_price=None)
    )
    store.add(
        replace(
            first,
            paper_order_id="paper-2",
            approval_reference="approval-2",
            idempotency_key="key-2",
        )
    )

    results = WebullPaperLifecycleTracker(
        store=store
    ).process_completed_bars([
        completed_bar(low_price=6.95)
    ])

    assert [
        (result.paper_order_id, result.outcome)
        for result in results
    ] == [
        ("paper-1", "LIFECYCLE_PRICES_MISSING"),
        ("paper-2", "ENTRY_FILLED"),
    ]
    assert store.load()["paper-1"].lifecycle_status == "ENTRY PENDING"
    assert store.load()["paper-2"].lifecycle_status == "OPEN"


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
