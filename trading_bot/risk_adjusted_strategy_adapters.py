from __future__ import annotations

from typing import Any

from .models import Stock
from .risk_adjusted_allocator import (
    RiskAdjustedOpportunity,
)


def _optional_float(
    value: object,
) -> float | None:
    if value is None:
        return None

    return float(value)


def _historical_samples(
    performance: Any | None,
) -> int | None:
    if performance is None:
        return None

    value = getattr(
        performance,
        "filled_trades",
        None,
    )

    if value is None:
        return None

    return int(value)


def _historical_expectancy(
    performance: Any | None,
) -> float | None:
    if performance is None:
        return None

    return _optional_float(
        getattr(
            performance,
            "expectancy_per_filled_trade_pct",
            None,
        )
    )


def _historical_win_rate(
    performance: Any | None,
) -> float | None:
    if performance is None:
        return None

    return _optional_float(
        getattr(
            performance,
            "win_rate_pct",
            None,
        )
    )


def build_manipulation_opportunity(
    stock: Stock,
    *,
    performance: Any | None = None,
    setup_quality: float = 1.0,
    liquidity_quality: float = 1.0,
) -> RiskAdjustedOpportunity:
    """
    Convert a live Manipulation INVEST signal into the common
    risk-adjusted shadow-ranking format.

    Manipulation has an explicit trading stop, so downside risk is
    measured directly from entry to trading stop.
    """
    if stock.signal != "INVEST":
        raise ValueError(
            f"{stock.symbol} is not an INVEST signal."
        )

    if (
        stock.limit_buy is None
        or stock.limit_sell is None
        or stock.trading_stop_loss is None
    ):
        raise ValueError(
            f"{stock.symbol} is missing Manipulation "
            "entry, target, or trading stop."
        )

    entry = float(stock.limit_buy)
    target = float(stock.limit_sell)
    trading_stop = float(
        stock.trading_stop_loss
    )

    if entry <= 0:
        raise ValueError(
            f"{stock.symbol} has invalid entry price."
        )

    if target <= entry:
        raise ValueError(
            f"{stock.symbol} has no positive "
            "Manipulation reward."
        )

    if trading_stop >= entry:
        raise ValueError(
            f"{stock.symbol} has no positive "
            "Manipulation downside risk."
        )

    expected_reward_pct = (
        (target - entry)
        / entry
        * 100.0
    )

    expected_risk_pct = (
        (entry - trading_stop)
        / entry
        * 100.0
    )

    return RiskAdjustedOpportunity(
        symbol=stock.symbol,
        strategy="MANIPULATION",
        expected_reward_pct=round(
            expected_reward_pct,
            6,
        ),
        expected_risk_pct=round(
            expected_risk_pct,
            6,
        ),
        expectancy_pct=(
            _historical_expectancy(
                performance
            )
        ),
        win_rate_pct=(
            _historical_win_rate(
                performance
            )
        ),
        historical_samples=(
            _historical_samples(
                performance
            )
        ),
        setup_quality=setup_quality,
        liquidity_quality=(
            liquidity_quality
        ),
        entry_price=round(
            entry,
            6,
        ),
    )
