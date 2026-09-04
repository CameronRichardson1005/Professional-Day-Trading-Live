from __future__ import annotations

from dataclasses import dataclass

from .manipulation_selling_pressure_backtest import (
    evaluate_entry_outcome,
)
from .models import Stock


@dataclass(frozen=True)
class ManipulationRealizedOutcome:
    symbol: str
    entry: float
    target: float
    trading_stop: float
    filled: bool
    outcome: str
    exit_price: float | None
    return_pct: float | None


def evaluate_manipulation_realized_outcome(
    *,
    stock: Stock,
    bars: list[dict],
) -> ManipulationRealizedOutcome | None:
    """
    Evaluate a Manipulation trade using the strategy's existing
    entry, target, and trading-stop geometry.

    This function does not modify Stock state.
    """
    if stock.signal != "INVEST":
        return None

    if (
        stock.limit_buy is None
        or stock.limit_sell is None
        or stock.trading_stop_loss is None
    ):
        return None

    entry = float(stock.limit_buy)
    target = float(stock.limit_sell)
    trading_stop = float(stock.trading_stop_loss)

    outcome = evaluate_entry_outcome(
        bars=bars,
        adjustment=0.0,
        entry=entry,
        target=target,
        trading_stop=trading_stop,
    )

    return ManipulationRealizedOutcome(
        symbol=stock.symbol,
        entry=entry,
        target=target,
        trading_stop=trading_stop,
        filled=outcome.filled,
        outcome=outcome.outcome,
        exit_price=outcome.exit_price,
        return_pct=outcome.return_pct,
    )
