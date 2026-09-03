from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .risk_adjusted_allocator import (
    RiskAdjustedOpportunity,
)
from .risk_adjusted_dominance_shadow import (
    build_dominance_equal_weight_plan,
)
from .risk_adjusted_shadow_report import (
    StrategyPerformanceContext,
    build_daily_shadow_allocation_report,
    build_strategy_performance_context,
    fractional_quantity_for_shadow_allocation,
    shadow_report_to_dict,
)
from .risk_adjusted_strategy_adapters import (
    build_manipulation_opportunity,
)
from .scanner_performance_summary import (
    load_master_rows,
)


_REALIZED_MASTER_PATTERN = re.compile(
    r"^scanner_realized_master_"
    r"(?P<start>\d{4}-\d{2}-\d{2})"
    r"_to_"
    r"(?P<end>\d{4}-\d{2}-\d{2})"
    r"\.csv$"
)


@dataclass(frozen=True)
class LiveShadowHistory:
    source_path: Path
    source_start_date: str
    source_end_date: str
    model: str
    strict: bool
    performance: StrategyPerformanceContext


def _date_text(value: date | str) -> str:
    if isinstance(value, date):
        return value.isoformat()

    return date.fromisoformat(
        str(value).strip()
    ).isoformat()


def find_latest_realized_master_before(
    *,
    trading_date: date | str,
    research_dir: Path | str = "runtime/research",
) -> Path | None:
    """Return the longest latest dataset ending before trading_date."""
    cutoff = date.fromisoformat(
        _date_text(trading_date)
    )
    directory = Path(research_dir)

    if not directory.exists():
        return None

    candidates = []

    for path in directory.glob(
        "scanner_realized_master_*.csv"
    ):
        match = _REALIZED_MASTER_PATTERN.match(path.name)
        if match is None:
            continue

        try:
            start_date = date.fromisoformat(
                match.group("start")
            )
            end_date = date.fromisoformat(
                match.group("end")
            )
        except ValueError:
            continue

        if end_date < cutoff:
            candidates.append(
                (end_date, start_date, path)
            )

    if not candidates:
        return None

    latest_end = max(
        item[0]
        for item in candidates
    )
    latest = [
        item
        for item in candidates
        if item[0] == latest_end
    ]
    latest.sort(
        key=lambda item: (
            item[1],
            str(item[2]),
        )
    )
    return latest[0][2]


def load_live_shadow_history(
    *,
    trading_date: date | str,
    research_dir: Path | str = "runtime/research",
    model: str = "v1",
    strict: bool = True,
) -> LiveShadowHistory:
    """Load causal Manipulation performance for a live shadow."""
    source_path = find_latest_realized_master_before(
        trading_date=trading_date,
        research_dir=research_dir,
    )

    if source_path is None:
        raise FileNotFoundError(
            "No realized scanner master dataset ends "
            "before the requested trading date."
        )

    match = _REALIZED_MASTER_PATTERN.match(source_path.name)
    if match is None:
        raise ValueError(
            "Realized master filename does not contain "
            "a valid research date range."
        )

    rows = load_master_rows(source_path)
    performance = build_strategy_performance_context(
        rows=rows,
        model=model,
        trading_date=trading_date,
        strict=strict,
    )

    return LiveShadowHistory(
        source_path=source_path,
        source_start_date=match.group("start"),
        source_end_date=match.group("end"),
        model=model.upper(),
        strict=strict,
        performance=performance,
    )


def _preview_daily_pool(
    preview: Any,
) -> float | None:
    if not isinstance(preview, dict):
        return None

    deployable = preview.get(
        "deployableCapitalPool"
    )
    reserved = preview.get(
        "reservedCapitalBeforeBatch"
    )

    if deployable is None and reserved is None:
        return None

    try:
        total = float(deployable or 0.0) + float(
            reserved or 0.0
        )
    except (TypeError, ValueError):
        return None

    if total < 0:
        return None

    return round(total, 2)


def derive_original_daily_pool(
    *,
    stocks: dict,
) -> float | None:
    """Recover the Manipulation preview pool before allocations."""
    for stock in stocks.values():
        pool = _preview_daily_pool(
            getattr(stock, "webull_preview", None)
        )
        if pool is not None:
            return pool

    return None


def current_production_allocations(
    *,
    stocks: dict,
) -> dict[tuple[str, str], float]:
    """Read current Manipulation preview recommendations."""
    allocations = {}

    for stock in stocks.values():
        preview = getattr(stock, "webull_preview", None)
        if not isinstance(preview, dict):
            continue
        if preview.get("status") not in {
            "PREVIEW READY",
            "PREVIEW UNFUNDED",
        }:
            continue

        try:
            allocation = float(
                preview.get(
                    "recommendedAllocation",
                    0.0,
                )
            )
        except (TypeError, ValueError):
            continue

        allocations[
            ("MANIPULATION", stock.symbol)
        ] = round(max(0.0, allocation), 2)

    return allocations


def build_live_opportunities(
    *,
    stocks: dict,
    performance: StrategyPerformanceContext,
) -> list[RiskAdjustedOpportunity]:
    """Build current Manipulation opportunities only."""
    opportunities = []

    for stock in stocks.values():
        if getattr(stock, "signal", None) != "INVEST":
            continue

        try:
            opportunity = build_manipulation_opportunity(
                stock,
                performance=performance.manipulation,
            )
        except ValueError:
            continue

        opportunities.append(opportunity)

    return opportunities


def build_causal_dominance_equal_weight_shadow(
    *,
    opportunities: list[RiskAdjustedOpportunity],
    deployable_pool: float,
    production_allocations: dict[
        tuple[str, str],
        float,
    ],
) -> dict:
    """Build the 09:45 Manipulation-only dominance shadow."""
    plan = build_dominance_equal_weight_plan(
        opportunities,
        deployable_pool=deployable_pool,
    )
    by_key = {
        (item.symbol, item.strategy): item
        for item in opportunities
    }

    allocations = []

    for item in plan.allocations:
        opportunity = by_key[
            (item.symbol, item.strategy)
        ]
        allocations.append({
            "symbol": item.symbol,
            "strategy": item.strategy,
            "score": item.score,
            "rewardRisk": item.reward_risk,
            "allocationWeight": item.allocation_weight,
            "recommendedAllocation": (
                item.recommended_allocation
            ),
            "productionRecommendedAllocation": (
                production_allocations.get(
                    (item.strategy, item.symbol),
                    0.0,
                )
            ),
            "entryPrice": opportunity.entry_price,
            "fractionalQuantity": (
                fractional_quantity_for_shadow_allocation(
                    allocation=(
                        item.recommended_allocation
                    ),
                    entry_price=opportunity.entry_price,
                )
            ),
            "eligible": item.eligible,
            "rejectionReason": item.rejection_reason,
        })

    allocated = round(
        sum(
            item["recommendedAllocation"]
            for item in allocations
        ),
        2,
    )
    event = {
        "eventTime": "09:45_ET",
        "decisionReason": plan.decision_reason,
        "bestSymbol": plan.best_symbol,
        "bestStrategy": plan.best_strategy,
        "allocations": allocations,
    }

    return {
        "method": (
            "CAUSAL_DOMINANCE_EQUAL_WEIGHT_SHADOW_V1"
        ),
        "shadowOnly": True,
        "productionSizingChanged": False,
        "fractionalSizingResearch": True,
        "deployablePool": plan.deployable_pool,
        "events": [event],
        "allocated": allocated,
        "cashRetained": plan.cash_retained,
    }


def build_live_shadow_payload(
    *,
    trading_date: date | str,
    history: LiveShadowHistory,
    stocks: dict,
    deployable_pool: float,
) -> dict:
    """Build a Manipulation-only live allocation shadow payload."""
    opportunities = build_live_opportunities(
        stocks=stocks,
        performance=history.performance,
    )
    report = build_daily_shadow_allocation_report(
        trading_date=trading_date,
        model=history.model,
        opportunities=opportunities,
        deployable_pool=deployable_pool,
    )
    payload = shadow_report_to_dict(report)
    production_allocations = current_production_allocations(
        stocks=stocks,
    )
    dominance_shadow = (
        build_causal_dominance_equal_weight_shadow(
            opportunities=opportunities,
            deployable_pool=deployable_pool,
            production_allocations=(
                production_allocations
            ),
        )
    )

    payload.update({
        "historySource": str(history.source_path),
        "historyStartDate": history.source_start_date,
        "historyEndDate": history.source_end_date,
        "historyStrict": history.strict,
        "manipulationHistoricalSamples": (
            history.performance.manipulation.filled_trades
        ),
        "productionAllocations": [
            {
                "strategy": strategy,
                "symbol": symbol,
                "recommendedAllocation": allocation,
            }
            for (strategy, symbol), allocation
            in sorted(production_allocations.items())
        ],
        "dominanceEqualWeightShadow": dominance_shadow,
        "productionSizingChanged": False,
        "shadowOnly": True,
    })
    return payload


def write_live_shadow_payload_atomic(
    *,
    payload: dict,
    output_path: Path | str,
) -> Path:
    """Atomically persist one observation-only shadow snapshot."""
    path = Path(output_path)
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    temporary = path.with_suffix(
        path.suffix + ".tmp"
    )
    temporary.write_text(
        json.dumps(
            payload,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)
    return path


def write_live_shadow_snapshot(
    *,
    trading_date: date | str,
    stocks: dict,
    research_dir: Path | str = "runtime/research",
    output_path: Path | str | None = None,
) -> tuple[Path, dict]:
    """Build and persist a Manipulation-only live shadow snapshot."""
    trading_date_text = _date_text(trading_date)
    history = load_live_shadow_history(
        trading_date=trading_date_text,
        research_dir=research_dir,
        model="v1",
        strict=True,
    )
    deployable_pool = derive_original_daily_pool(
        stocks=stocks,
    )
    destination = (
        Path(output_path)
        if output_path is not None
        else (
            Path("runtime/risk_adjusted_shadow")
            / f"{trading_date_text}.json"
        )
    )

    if deployable_pool is None:
        payload = {
            "tradingDate": trading_date_text,
            "model": "V1",
            "status": "SKIPPED_NO_CAPITAL_METADATA",
            "shadowOnly": True,
            "productionSizingChanged": False,
            "historySource": str(history.source_path),
            "historyStartDate": history.source_start_date,
            "historyEndDate": history.source_end_date,
            "historyStrict": history.strict,
            "manipulationHistoricalSamples": (
                history.performance.manipulation.filled_trades
            ),
            "comparisons": [],
        }
    else:
        payload = build_live_shadow_payload(
            trading_date=trading_date_text,
            history=history,
            stocks=stocks,
            deployable_pool=deployable_pool,
        )
        payload["status"] = "READY"

    written = write_live_shadow_payload_atomic(
        payload=payload,
        output_path=destination,
    )
    return written, payload
