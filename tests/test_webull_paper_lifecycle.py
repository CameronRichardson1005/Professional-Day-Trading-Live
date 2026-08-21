from datetime import UTC, datetime

import pytest

from trading_bot.webull_paper_lifecycle import CompletedBar, PaperLifecycleError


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
