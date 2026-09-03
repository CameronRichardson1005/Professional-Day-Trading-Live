from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Iterable

from .risk_adjusted_allocator import (
    build_shadow_risk_adjusted_plan,
)
from .risk_adjusted_strategy_adapters import (
    build_manipulation_opportunity,
)
from .scanner_performance_summary import (
    PerformanceSummary,
    summarize,
)


@dataclass(frozen=True)
class WalkForwardAllocation:
    date: str
    symbol: str
    strategy: str
    event_time: str
    allocation: float
    realized_return_pct: float
    contribution_pct: float
    score: float
    reward_risk: float


@dataclass(frozen=True)
class WalkForwardDay:
    date: str
    baseline_return_pct: float
    v2_return_pct: float
    v2_cash_retained: float
    v2_allocated: float
    manipulation_signals: int
    manipulation_opportunities_scored: int
    manipulation_opportunities_unscored: int
    allocations: tuple[WalkForwardAllocation, ...]


@dataclass(frozen=True)
class WalkForwardPerformance:
    days: int
    compounded_return_pct: float
    average_daily_return_pct: float
    max_drawdown_pct: float
    positive_days: int
    negative_days: int
    flat_days: int


@dataclass(frozen=True)
class WalkForwardResult:
    days: tuple[WalkForwardDay, ...]
    baseline: WalkForwardPerformance
    v2: WalkForwardPerformance
    v2_helped_days: int
    v2_hurt_days: int
    v2_equal_days: int
    days_retaining_cash: int
    all_cash_days: int
    average_cash_retained: float
    average_capital_deployed: float


def _as_float(value) -> float | None:
    if value in {None, ""}:
        return None

    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_yes(value) -> bool:
    return str(value).strip().upper() == "YES"


def is_production_row(
    row: dict[str, str],
    *,
    permanent_symbols: set[str],
) -> bool:
    symbol = str(row.get("symbol", "")).strip().upper()
    return (
        symbol in permanent_symbols
        or str(row.get("v1_selected", "")).strip().upper()
        == "YES"
    )


def production_rows(
    rows: Iterable[dict[str, str]],
    *,
    permanent_symbols: set[str],
) -> list[dict[str, str]]:
    normalized_permanent = {
        str(symbol).strip().upper()
        for symbol in permanent_symbols
    }
    return [
        row
        for row in rows
        if is_production_row(
            row,
            permanent_symbols=normalized_permanent,
        )
    ]


def _selected_copy(
    row: dict[str, str],
) -> dict[str, str]:
    return {
        **row,
        "v1_selected": "YES",
    }


def performance_before_date(
    *,
    production_history: list[dict[str, str]],
    trading_date: str,
) -> PerformanceSummary:
    prior = [
        _selected_copy(row)
        for row in production_history
        if str(row.get("date", "")) < trading_date
    ]
    return summarize(
        rows=prior,
        model="v1",
        strategy="MANIPULATION",
        strict=True,
    )


def _manipulation_return(
    row: dict[str, str],
) -> float:
    if not _is_yes(row.get("manipulation_filled")):
        return 0.0

    value = _as_float(
        row.get("manipulation_return_pct")
    )
    return value if value is not None else 0.0


def _manipulation_opportunity(
    *,
    row: dict[str, str],
    performance: PerformanceSummary,
):
    entry = _as_float(row.get("manipulation_entry"))
    target = _as_float(row.get("manipulation_target"))
    stop = _as_float(
        row.get("manipulation_trading_stop")
    )

    if entry is None or target is None or stop is None:
        return None

    stock = SimpleNamespace(
        symbol=str(row["symbol"]).strip().upper(),
        signal="INVEST",
        limit_buy=entry,
        limit_sell=target,
        trading_stop_loss=stop,
    )

    try:
        return build_manipulation_opportunity(
            stock,
            performance=performance,
        )
    except ValueError:
        return None


def simulate_walk_forward_day(
    *,
    trading_date: str,
    day_rows: list[dict[str, str]],
    production_history: list[dict[str, str]],
    minimum_reward_risk: float = 1.25,
    dominance_ratio: float = 1.75,
    concentration_power: float = 2.0,
) -> WalkForwardDay:
    signal_rows = [
        row
        for row in day_rows
        if str(
            row.get("manipulation_signal", "")
        ).strip().upper()
        == "INVEST"
    ]

    performance = performance_before_date(
        production_history=production_history,
        trading_date=trading_date,
    )

    opportunities = []
    row_by_symbol = {}

    for row in signal_rows:
        opportunity = _manipulation_opportunity(
            row=row,
            performance=performance,
        )
        if opportunity is None:
            continue

        opportunities.append(opportunity)
        row_by_symbol[opportunity.symbol] = row

    plan = build_shadow_risk_adjusted_plan(
        opportunities,
        deployable_pool=1.0,
        minimum_reward_risk=minimum_reward_risk,
        dominance_ratio=dominance_ratio,
        concentration_power=concentration_power,
    )

    allocations = []

    for allocation in plan.allocations:
        if allocation.recommended_allocation <= 0:
            continue

        realized_return = _manipulation_return(
            row_by_symbol[allocation.symbol]
        )
        contribution = (
            allocation.recommended_allocation
            * realized_return
        )
        allocations.append(
            WalkForwardAllocation(
                date=trading_date,
                symbol=allocation.symbol,
                strategy="MANIPULATION",
                event_time="09:45_ET",
                allocation=allocation.recommended_allocation,
                realized_return_pct=realized_return,
                contribution_pct=contribution,
                score=allocation.score,
                reward_risk=allocation.reward_risk,
            )
        )

    baseline_return = (
        sum(
            _manipulation_return(row)
            for row in signal_rows
        )
        / len(signal_rows)
        if signal_rows
        else 0.0
    )
    v2_return = sum(
        item.contribution_pct
        for item in allocations
    )
    v2_allocated = sum(
        item.allocation
        for item in allocations
    )

    return WalkForwardDay(
        date=trading_date,
        baseline_return_pct=baseline_return,
        v2_return_pct=v2_return,
        v2_cash_retained=plan.cash_retained,
        v2_allocated=v2_allocated,
        manipulation_signals=len(signal_rows),
        manipulation_opportunities_scored=len(
            opportunities
        ),
        manipulation_opportunities_unscored=(
            len(signal_rows) - len(opportunities)
        ),
        allocations=tuple(allocations),
    )


def _performance(
    daily_returns: list[float],
) -> WalkForwardPerformance:
    equity = 1.0
    peak = 1.0
    max_drawdown = 0.0

    for value in daily_returns:
        equity *= 1.0 + value / 100.0
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = min(
                max_drawdown,
                (equity / peak - 1.0) * 100.0,
            )

    average = (
        sum(daily_returns) / len(daily_returns)
        if daily_returns
        else 0.0
    )

    return WalkForwardPerformance(
        days=len(daily_returns),
        compounded_return_pct=(equity - 1.0) * 100.0,
        average_daily_return_pct=average,
        max_drawdown_pct=max_drawdown,
        positive_days=sum(
            value > 0 for value in daily_returns
        ),
        negative_days=sum(
            value < 0 for value in daily_returns
        ),
        flat_days=sum(
            value == 0 for value in daily_returns
        ),
    )


def run_walk_forward(
    *,
    rows: list[dict[str, str]],
    permanent_symbols: set[str],
    minimum_reward_risk: float = 1.25,
    dominance_ratio: float = 1.75,
    concentration_power: float = 2.0,
) -> WalkForwardResult:
    history = production_rows(
        rows,
        permanent_symbols=permanent_symbols,
    )
    dates = sorted({
        str(row["date"])
        for row in history
    })
    by_date = {
        date_text: [
            row
            for row in history
            if str(row["date"]) == date_text
        ]
        for date_text in dates
    }

    days = tuple(
        simulate_walk_forward_day(
            trading_date=date_text,
            day_rows=by_date[date_text],
            production_history=history,
            minimum_reward_risk=minimum_reward_risk,
            dominance_ratio=dominance_ratio,
            concentration_power=concentration_power,
        )
        for date_text in dates
    )

    baseline_returns = [
        day.baseline_return_pct
        for day in days
    ]
    v2_returns = [
        day.v2_return_pct
        for day in days
    ]
    tolerance = 1e-12
    helped = sum(
        day.v2_return_pct
        > day.baseline_return_pct + tolerance
        for day in days
    )
    hurt = sum(
        day.v2_return_pct
        < day.baseline_return_pct - tolerance
        for day in days
    )

    return WalkForwardResult(
        days=days,
        baseline=_performance(baseline_returns),
        v2=_performance(v2_returns),
        v2_helped_days=helped,
        v2_hurt_days=hurt,
        v2_equal_days=len(days) - helped - hurt,
        days_retaining_cash=sum(
            day.v2_cash_retained > tolerance
            for day in days
        ),
        all_cash_days=sum(
            day.v2_cash_retained >= 1.0 - tolerance
            for day in days
        ),
        average_cash_retained=(
            sum(day.v2_cash_retained for day in days)
            / len(days)
            if days
            else 0.0
        ),
        average_capital_deployed=(
            sum(day.v2_allocated for day in days)
            / len(days)
            if days
            else 0.0
        ),
    )
