from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from trading_bot.webull_paper_lifecycle import CompletedBar
from trading_bot.webull_protective_exit_trigger import (
    ProtectiveExitLevels,
    WebullProtectiveExitTriggerError,
    evaluate_protective_exit,
)


NOW = datetime(2026, 8, 31, 20, 0, tzinfo=UTC)
LEVELS = ProtectiveExitLevels(
    stop_price=6.5,
    target_price=8.0,
    entry_price=7.0,
)


@pytest.fixture
def bar():
    return CompletedBar(
        symbol="SOUN",
        started_at=NOW - timedelta(minutes=5),
        ended_at=NOW,
        open_price=7.0,
        high_price=7.9,
        low_price=6.6,
        close_price=7.5,
    )


def evaluate(bar, *, levels=LEVELS, watermark=None, now=NOW):
    return evaluate_protective_exit(
        symbol="SOUN",
        levels=levels,
        bar=bar,
        last_evaluated_bar_end=watermark,
        now=now,
    )


def test_target_touch_uses_fibonacci_limit(bar):
    result = evaluate(replace(bar, high_price=8.0))

    assert result.reason == "TARGET"
    assert result.limit_price == 8.0
    assert result.stop_price == 6.5
    assert result.target_price == 8.0
    assert result.bar_started_at == bar.started_at
    assert result.bar_ended_at == bar.ended_at


def test_stop_touch_uses_stop_limit(bar):
    result = evaluate(replace(bar, low_price=6.5))

    assert result.reason == "STOP"
    assert result.limit_price == 6.5


def test_same_bar_stop_and_target_touch_chooses_stop(bar):
    result = evaluate(
        replace(
            bar,
            high_price=8.1,
            low_price=6.4,
        )
    )

    assert result.reason == "STOP"
    assert result.limit_price == 6.5


def test_gap_below_stop_uses_completed_bar_open():
    gap_bar = CompletedBar(
        symbol="SOUN",
        started_at=NOW - timedelta(minutes=5),
        ended_at=NOW,
        open_price=6.0,
        high_price=6.4,
        low_price=5.8,
        close_price=6.1,
    )

    result = evaluate(gap_bar)

    assert result.reason == "STOP"
    assert result.limit_price == 6.0


def test_bar_without_level_touch_returns_no_exit(bar):
    result = evaluate(bar)

    assert result.reason == "NO_EXIT"
    assert result.limit_price is None


@pytest.mark.parametrize(
    "levels",
    [
        ProtectiveExitLevels(
            stop_price=7.0,
            target_price=8.0,
            entry_price=7.0,
        ),
        ProtectiveExitLevels(
            stop_price=6.5,
            target_price=7.0,
            entry_price=7.0,
        ),
        ProtectiveExitLevels(
            stop_price=float("nan"),
            target_price=8.0,
            entry_price=7.0,
        ),
    ],
)
def test_unusable_exit_levels_fail_closed(bar, levels):
    with pytest.raises(
        WebullProtectiveExitTriggerError,
        match="^EXIT_LEVELS_UNAVAILABLE$",
    ):
        evaluate(bar, levels=levels)


def test_symbol_mismatch_is_rejected(bar):
    with pytest.raises(
        WebullProtectiveExitTriggerError,
        match="^EXIT_BAR_INVALID$",
    ):
        evaluate_protective_exit(
            symbol="AAPL",
            levels=LEVELS,
            bar=bar,
            last_evaluated_bar_end=None,
            now=NOW,
        )


def test_naive_clock_is_rejected(bar):
    with pytest.raises(
        WebullProtectiveExitTriggerError,
        match="^EXIT_BAR_INVALID$",
    ):
        evaluate(
            bar,
            now=NOW.replace(tzinfo=None),
        )


def test_future_bar_is_not_complete(bar):
    future_bar = replace(
        bar,
        started_at=NOW,
        ended_at=NOW + timedelta(minutes=5),
    )

    with pytest.raises(
        WebullProtectiveExitTriggerError,
        match="^EXIT_BAR_INCOMPLETE$",
    ):
        evaluate(future_bar)


@pytest.mark.parametrize("offset", [0, 1])
def test_replayed_or_older_bar_is_rejected(bar, offset):
    watermark = bar.ended_at + timedelta(seconds=offset)

    with pytest.raises(
        WebullProtectiveExitTriggerError,
        match="^EXIT_BAR_ALREADY_APPLIED$",
    ):
        evaluate(bar, watermark=watermark)


def test_naive_watermark_is_rejected(bar):
    with pytest.raises(
        WebullProtectiveExitTriggerError,
        match="^EXIT_BAR_INVALID$",
    ):
        evaluate(
            bar,
            watermark=bar.ended_at.replace(tzinfo=None),
        )
