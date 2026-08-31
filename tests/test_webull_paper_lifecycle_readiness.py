from datetime import UTC, datetime

import pytest

from trading_bot.config import (
    WEBULL_ORDER_SUBMISSION_ENABLED,
    WEBULL_TRADING_KILL_SWITCH,
)
from trading_bot.webull_approval import WebullApprovalQueue
from trading_bot.webull_broker_risk import WebullBrokerRiskDecision
from trading_bot.webull_paper_lifecycle import (
    CompletedBar,
    WebullPaperLifecycleTracker,
)
from trading_bot.webull_paper_order_service import (
    WebullPaperOrderService,
    WebullPaperOrderServiceError,
)
from trading_bot.webull_paper_order_store import (
    WebullPaperOrderStore,
)
from trading_bot.webull_paper_performance import (
    build_webull_paper_daily_performance,
)
from trading_bot.webull_preview_store import WebullPreviewStore
from trading_bot.webull_safety import (
    WebullAccountState,
    WebullOrderProposal,
)


class LocalAccountSnapshot:
    def get_account_state(self) -> WebullAccountState:
        return WebullAccountState(
            account_type="CASH",
            available_cash=500.00,
            position_exposure=0.00,
            open_buy_order_exposure=0.00,
            data_is_current=True,
        )


class LocalBrokerRiskGate:
    def __init__(self, *, submitted_at):
        self.submitted_at = submitted_at

    def evaluate(self, *, target_date):
        return WebullBrokerRiskDecision(
            allowed=True,
            reason="BROKER_RISK_APPROVED",
            trading_date=target_date,
            verified_at=self.submitted_at,
            generation=1,
            daily_realized_pnl=0.0,
            current_unrealized_pnl=0.0,
            marked_pnl=0.0,
            max_daily_loss=50.0,
            remaining_daily_loss=50.0,
        )


def test_local_paper_lifecycle_is_restart_safe_redacted_and_safe(
    tmp_path,
):
    preview_path = tmp_path / "previews.json"
    paper_path = tmp_path / "paper-orders.json"
    submitted_at = datetime(2026, 8, 21, 14, 0, tzinfo=UTC)

    preview_store = WebullPreviewStore(preview_path)
    preview_store.save_previews([
        {
            "symbol": "OPEN",
            "quantity": 10,
            "limitPrice": 7.00,
            "targetPrice": 7.50,
            "tradingStopPrice": 6.75,
            "proposedExposure": 70.00,
            "status": "PREVIEW READY",
            "createdAt": "2026-08-21T14:00:00Z",
        }
    ])

    queue = WebullApprovalQueue(clock=lambda: submitted_at)
    ticket = queue.create(
        proposal=WebullOrderProposal(
            symbol="OPEN",
            side="BUY",
            quantity=10,
            limit_price=7.00,
        ),
        account=LocalAccountSnapshot().get_account_state(),
    )
    queue.approve(
        approval_id=ticket.approval_id,
        approval_token=ticket.approval_token,
    )

    service = WebullPaperOrderService(
        approval_queue=queue,
        broker_risk_gate=LocalBrokerRiskGate(
            submitted_at=submitted_at,
        ),
        preview_store=preview_store,
        snapshot_client=LocalAccountSnapshot(),
        paper_order_store=WebullPaperOrderStore(paper_path),
        clock=lambda: submitted_at,
        id_factory=lambda: "paper-order-1",
    )

    submitted = service.submit_paper_order(
        symbol="OPEN",
        approval_id=ticket.approval_id,
        approval_token=ticket.approval_token,
    )

    assert submitted.lifecycle_status == "ENTRY PENDING"

    with pytest.raises(
        WebullPaperOrderServiceError,
        match="DUPLICATE_PAPER_SUBMISSION",
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )

    submitted_ledger = WebullPaperOrderStore(paper_path).load()
    assert list(submitted_ledger) == ["paper-order-1"]

    entry_bar = CompletedBar(
        symbol="OPEN",
        started_at=datetime(2026, 8, 21, 14, 0, tzinfo=UTC),
        ended_at=datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
        open_price=7.05,
        high_price=7.20,
        low_price=6.95,
        close_price=7.10,
    )
    target_bar = CompletedBar(
        symbol="OPEN",
        started_at=datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
        ended_at=datetime(2026, 8, 21, 14, 10, tzinfo=UTC),
        open_price=7.10,
        high_price=7.50,
        low_price=7.00,
        close_price=7.45,
    )
    tracker = WebullPaperLifecycleTracker(
        store=WebullPaperOrderStore(paper_path)
    )
    tracker.process_completed_bars([entry_bar])

    opened = WebullPaperOrderStore(paper_path).load()["paper-order-1"]
    assert opened.lifecycle_status == "OPEN"
    assert opened.fill_price == 7.00
    assert opened.filled_at == entry_bar.ended_at
    assert opened.highest_price == 7.20
    assert opened.lowest_price == 6.95

    tracker = WebullPaperLifecycleTracker(
        store=WebullPaperOrderStore(paper_path)
    )
    tracker.process_completed_bars([target_bar])

    closed_ledger = WebullPaperOrderStore(paper_path).load()
    assert list(closed_ledger) == ["paper-order-1"]
    closed = closed_ledger["paper-order-1"]
    assert closed.lifecycle_status == "CLOSED"
    assert closed.exit_reason == "TARGET"
    assert closed.exit_price == 7.50
    assert closed.closed_at == target_bar.ended_at
    assert closed.mfe_pct == 7.142857
    assert closed.mae_pct == -0.714286
    assert closed.realized_pnl == 5.00
    assert closed.return_pct == 7.142857

    report = build_webull_paper_daily_performance(
        date_str="2026-08-21",
        records=list(closed_ledger.values()),
    )
    assert report.orders_approved == 1
    assert report.trades_entered == 1
    assert report.open_trades == 0
    assert report.closed_trades == 1
    assert report.target_exits == 1
    assert report.stop_exits == 0
    assert report.time_exits == 0
    assert report.profitable_trades == 1
    assert report.losing_trades == 0
    assert report.breakeven_trades == 0
    assert report.realized_pnl == 5.00
    assert report.average_return_pct == 7.142857

    before_replay = paper_path.read_bytes()
    tracker.process_completed_bars([entry_bar, target_bar])
    assert paper_path.read_bytes() == before_replay

    for path in (preview_path, paper_path):
        serialized = "".join(
            character.lower()
            for character in path.read_text(encoding="utf-8")
            if character.isalnum()
        )
        for forbidden in (
            "token",
            "appsecret",
            "accountid",
            "rawresponse",
            "".join(
                character.lower()
                for character in ticket.approval_token
                if character.isalnum()
            ),
        ):
            assert forbidden not in serialized

    assert WEBULL_ORDER_SUBMISSION_ENABLED is False
    assert WEBULL_TRADING_KILL_SWITCH is True
