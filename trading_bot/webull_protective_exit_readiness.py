from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .webull_paper_lifecycle import CompletedBar
from .webull_pnl_ledger import (
    WebullPnlLedgerState,
    WebullPnlRealizedMatch,
    WebullPnlTrade,
)
from .webull_pnl_reconciler import WebullPnlReconciliationResult
from .webull_protective_exit import WebullProtectiveExitLedger
from .webull_protective_exit_broker import (
    InMemoryWebullProtectiveExitSandboxBroker,
)
from .webull_protective_exit_manager import (
    WebullSandboxProtectiveExitManager,
)


class WebullProtectiveExitReadinessError(RuntimeError):
    """A stable sandbox-readiness failure."""


@dataclass(frozen=True)
class WebullProtectiveExitReadinessResult:
    passed: bool
    outcomes: tuple[str, ...]
    bot_remaining_quantity: float
    protected_quantity: float
    sandbox_place_count: int


NOW = datetime(2026, 8, 31, 20, 10, tzinfo=UTC)
TARGET_BAR = CompletedBar(
    symbol="SOUN",
    started_at=NOW - timedelta(minutes=15),
    ended_at=NOW - timedelta(minutes=10),
    open_price=7.8,
    high_price=8.1,
    low_price=7.7,
    close_price=8.0,
)
LATER_BAR = CompletedBar(
    symbol="SOUN",
    started_at=NOW - timedelta(minutes=10),
    ended_at=NOW - timedelta(minutes=5),
    open_price=7.9,
    high_price=8.1,
    low_price=7.8,
    close_price=8.0,
)


def _fixed_readiness_reconciliation(
    *,
    remaining_quantity: float,
    observed_at: datetime,
) -> WebullPnlReconciliationResult:
    sold = round(4.0 - remaining_quantity, 6)
    matches = ()
    if sold > 0:
        matches = (WebullPnlRealizedMatch(
            match_key="readiness-match-1",
            buy_order_key="readiness-buy-1",
            sell_order_key="readiness-sell-1",
            symbol="SOUN",
            buy_time=NOW - timedelta(days=1),
            sell_time=NOW - timedelta(minutes=1),
            quantity=sold,
            buy_price=7.0,
            sell_price=8.0,
            gross_cost=round(sold * 7.0, 2),
            gross_proceeds=round(sold * 8.0, 2),
            gross_realized_pnl=round(sold, 2),
            return_pct=round(1.0 / 7.0 * 100, 2),
        ),)
    trade = WebullPnlTrade(
        trade_key="readiness-buy-1",
        symbol="SOUN",
        status=("OPEN" if sold == 0 else "PARTIALLY CLOSED"),
        opened_at=NOW - timedelta(days=1),
        closed_at=None,
        initial_quantity=4.0,
        remaining_quantity=remaining_quantity,
        buy_price=7.0,
        last_sell_price=None if sold == 0 else 8.0,
        market_price=8.0,
        gross_realized_pnl=round(sold, 2),
        gross_unrealized_pnl=round(remaining_quantity, 2),
        strategy_name="UNSUPPORTED_STRATEGY",
        fibonacci_target=8.0,
        stop_price=6.5,
        preview_match_status="MATCHED",
    )
    state = WebullPnlLedgerState(
        generation=1 if sold == 0 else 2,
        verified_at=observed_at,
        history_start_date="2026-08-01",
        history_end_date="2026-08-31",
        orders=(),
        open_lots=(),
        realized_matches=matches,
        trades=(trade,),
        daily_snapshots=(),
    )
    return WebullPnlReconciliationResult(
        verified=True,
        outcome="VERIFIED",
        state=state,
        daily_snapshot=None,
        observed_at=observed_at,
    )


def _manager(
    *,
    broker: InMemoryWebullProtectiveExitSandboxBroker,
    ledger: WebullProtectiveExitLedger,
) -> WebullSandboxProtectiveExitManager:
    return WebullSandboxProtectiveExitManager(
        broker=broker,
        ledger=ledger,
        clock=lambda: NOW,
        whole_symbol_protection=frozenset(),
        protected_quantities={"SOUN": 3},
    )


def _readiness_summary(
    *,
    broker: InMemoryWebullProtectiveExitSandboxBroker,
    ledger: WebullProtectiveExitLedger,
    outcomes: tuple[str, ...],
) -> WebullProtectiveExitReadinessResult:
    state = ledger.load()
    snapshot = broker.snapshot()
    if (
        len(state.parents) != 1
        or state.parents[0].status != "CLOSED"
        or state.parents[0].bot_remaining_quantity != 0
        or len(state.parents[0].attempts) != 2
        or len(broker.place_calls) != 2
        or len(snapshot.positions) != 1
        or snapshot.positions[0].symbol != "SOUN"
        or snapshot.positions[0].quantity != 3
        or snapshot.open_orders
    ):
        raise WebullProtectiveExitReadinessError(
            "EXIT_READINESS_MISMATCH"
        )
    return WebullProtectiveExitReadinessResult(
        passed=True,
        outcomes=outcomes,
        bot_remaining_quantity=0,
        protected_quantity=3,
        sandbox_place_count=2,
    )


def run_webull_protective_exit_readiness(
    *,
    root: Path,
) -> WebullProtectiveExitReadinessResult:
    broker = InMemoryWebullProtectiveExitSandboxBroker(
        execution_mode="SANDBOX",
        management_enabled=True,
        clock=lambda: NOW,
    )
    broker.seed_position(symbol="SOUN", quantity=7)
    ledger_path = Path(root) / "webull_protective_exits.json"
    ledger = WebullProtectiveExitLedger(
        ledger_path,
        clock=lambda: NOW,
    )
    manager = _manager(broker=broker, ledger=ledger)
    outcomes: list[str] = []

    submitted = manager.process(
        reconciliation=_fixed_readiness_reconciliation(
            remaining_quantity=4,
            observed_at=NOW,
        ),
        bot_position_id="readiness-buy-1",
        completed_bar=TARGET_BAR,
    )
    outcomes.append(submitted.code)
    broker.simulate_fill(
        client_order_id=submitted.client_order_id or "",
        cumulative_filled_quantity=2,
        average_fill_price=8.0,
    )
    outcomes.append(manager.reconcile_all()[0].attempt_status or "")
    broker.simulate_cancel(
        client_order_id=submitted.client_order_id or ""
    )
    outcomes.append(manager.reconcile_all()[0].attempt_status or "")

    restarted_ledger = WebullProtectiveExitLedger(
        ledger_path,
        clock=lambda: NOW,
    )
    restarted = _manager(
        broker=broker,
        ledger=restarted_ledger,
    )
    residual = restarted.process(
        reconciliation=_fixed_readiness_reconciliation(
            remaining_quantity=2,
            observed_at=NOW,
        ),
        bot_position_id="readiness-buy-1",
        completed_bar=LATER_BAR,
    )
    outcomes.append(residual.code)
    broker.simulate_fill(
        client_order_id=residual.client_order_id or "",
        cumulative_filled_quantity=2,
        average_fill_price=8.0,
    )
    outcomes.append(
        restarted.reconcile_all()[0].attempt_status or ""
    )
    return _readiness_summary(
        broker=broker,
        ledger=restarted_ledger,
        outcomes=tuple(outcomes),
    )
