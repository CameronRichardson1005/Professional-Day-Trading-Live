import pytest

from trading_bot.models import Stock
from trading_bot.scanner_outcome_research import (
    evaluate_manipulation_realized_outcome,
)


def bar(
    timestamp,
    *,
    open_price,
    high,
    low,
    close,
):
    return {
        "t": timestamp,
        "o": open_price,
        "h": high,
        "l": low,
        "c": close,
        "v": 1000,
    }


def test_manipulation_realized_outcome_reuses_preserved_trade():
    stock = Stock(symbol="TEST")
    stock.signal = "INVEST"
    stock.limit_buy = 10.00
    stock.limit_sell = 10.50
    stock.trading_stop_loss = 9.75

    bars = [
        bar(
            "2026-08-13T13:45:00Z",
            open_price=10.20,
            high=10.25,
            low=9.95,
            close=10.10,
        ),
        bar(
            "2026-08-13T13:50:00Z",
            open_price=10.10,
            high=10.60,
            low=10.05,
            close=10.50,
        ),
    ]

    result = evaluate_manipulation_realized_outcome(
        stock=stock,
        bars=bars,
    )

    assert result is not None
    assert result.filled is True
    assert result.outcome == "TARGET"
    assert result.exit_price == pytest.approx(10.50)
    assert result.return_pct == pytest.approx(5.0)


def test_manipulation_non_signal_has_no_realized_trade():
    stock = Stock(symbol="TEST")
    stock.signal = "NO INVEST"

    assert evaluate_manipulation_realized_outcome(
        stock=stock,
        bars=[],
    ) is None
