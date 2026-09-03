from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .risk_adjusted_dominance_shadow import (
    DominanceEqualPlan,
    build_dominance_equal_weight_plan,
)
from .config import TICKERS
from .risk_adjusted_live_shadow import (
    find_latest_realized_master_before,
)
from .risk_adjusted_walk_forward import (
    performance_before_date,
    production_rows,
)
from .scanner_performance_summary import (
    load_master_rows,
)
from .risk_adjusted_strategy_adapters import (
    build_manipulation_opportunity,
)


LIVE_COMMITTED_POLICY_METHOD = (
    "CAUSAL_DOMINANCE_EQUAL_WEIGHT_LIVE_V1"
)



def load_live_committed_history(
    *,
    trading_date: str,
    research_dir: Path | str = "runtime/research",
):
    """
    Load the exact causal history used by the committed
    walk-forward production policy.

    Production history is:
      - every permanent/core ticker, plus
      - candidates selected by scanner V1 on that historical day.

    performance_before_date() applies the strict anti-lookahead
    boundary and converts those production-eligible rows into the
    same historical summaries used during walk-forward research.
    """
    source_path = (
        find_latest_realized_master_before(
            trading_date=trading_date,
            research_dir=research_dir,
        )
    )

    if source_path is None:
        raise FileNotFoundError(
            "No realized scanner master dataset ends "
            "before the requested live trading date."
        )

    rows = load_master_rows(
        source_path
    )

    production_history = production_rows(
        rows,
        permanent_symbols={
            str(symbol).upper()
            for symbol in TICKERS
        },
    )

    manipulation = performance_before_date(
        production_history=production_history,
        trading_date=trading_date,
    )

    return SimpleNamespace(
        source_path=source_path,
        production_history=production_history,
        manipulation=manipulation,
    )

def build_live_manipulation_allocation_plan(
    *,
    stocks: dict[str, Any],
    trading_date: str,
    deployable_pool: float,
    research_dir: Path | str = "runtime/research",
) -> DominanceEqualPlan:
    """
    Build the committed 09:45 Manipulation capital decision.

    Historical performance is loaded strictly from a realized
    master whose end date is BEFORE trading_date.

    This function does not submit broker orders.
    """
    history = load_live_committed_history(
        trading_date=trading_date,
        research_dir=research_dir,
    )

    opportunities = []

    for stock in stocks.values():
        if getattr(
            stock,
            "signal",
            None,
        ) != "INVEST":
            continue

        opportunities.append(
            build_manipulation_opportunity(
                stock,
                performance=(
                    history.manipulation
                ),
            )
        )

    return build_dominance_equal_weight_plan(
        opportunities,
        deployable_pool=deployable_pool,
    )
