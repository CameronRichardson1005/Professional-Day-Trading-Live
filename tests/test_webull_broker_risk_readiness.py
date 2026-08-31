import re
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from trading_bot.config import (
    WEBULL_ORDER_SUBMISSION_ENABLED,
    WEBULL_TRADING_KILL_SWITCH,
)
from trading_bot.webull_approval import WebullApprovalQueue
from trading_bot.webull_approval_store import WebullApprovalStore
from trading_bot.webull_broker_risk import WebullBrokerDailyLossGate
from trading_bot.webull_paper_order_service import (
    WebullPaperOrderService,
    WebullPaperOrderServiceError,
)
from trading_bot.webull_paper_order_store import WebullPaperOrderStore
from trading_bot.webull_pnl_broker import WebullPnlBrokerReader
from trading_bot.webull_pnl_ledger import WebullPnlLedgerStore
from trading_bot.webull_pnl_reconciler import WebullPnlReconciler
from trading_bot.webull_preview_store import WebullPreviewStore
from trading_bot.webull_safety import WebullAccountState, WebullOrderProposal


NOW = datetime(2026, 8, 30, 20, 0, tzinfo=UTC)
ACCOUNT_ID = "account-sensitive-001"
APP_SECRET = "app-secret-sensitive"
CREDENTIAL = "credential-sensitive"
RAW_RESPONSE = "raw-response-sensitive"


class FakeResponse:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return self._payload


def filled_order_group(key, *, price, filled_at):
    return {
        "client_order_id": f"client-sensitive-{key}",
        "orders": [{
            "client_order_id": f"client-sensitive-{key}",
            "order_id": f"broker-sensitive-{key}",
            "symbol": "HOLD",
            "side": "BUY",
            "status": "FILLED",
            "instrument_type": "EQUITY",
            "total_quantity": "1",
            "limit_price": str(price),
            "filled_quantity": "1",
            "filled_price": str(price),
            "filled_time": int(
                datetime.fromisoformat(
                    filled_at.replace("Z", "+00:00")
                ).timestamp() * 1000
            ),
            "app_secret": APP_SECRET,
            "credentials": CREDENTIAL,
            "raw_response": RAW_RESPONSE,
        }],
    }


def empty_order_group(key):
    return {
        "client_order_id": f"cursor-{key}",
        "orders": [{
            "client_order_id": f"cursor-{key}",
            "order_id": f"broker-cursor-{key}",
            "symbol": "HOLD",
            "side": "BUY",
            "status": "CANCELLED",
            "instrument_type": "EQUITY",
            "total_quantity": "1",
            "limit_price": "100",
            "filled_quantity": "0",
            "filled_price": None,
            "filled_time": None,
        }],
    }


class BrokerScenario:
    def __init__(self):
        self.observed_at = NOW
        self.orders = (
            filled_order_group(
                "hold-buy",
                price=100,
                filled_at="2026-08-29T14:00:00Z",
            ),
        )
        self.positions = [self._position(market_price=60)]

    @staticmethod
    def _position(*, market_price):
        return {
            "symbol": "HOLD",
            "quantity": "1",
            "market_price": str(market_price),
            "market_value": str(market_price),
            "app_secret": APP_SECRET,
            "credentials": CREDENTIAL,
            "raw_response": RAW_RESPONSE,
        }

    def history_page(self, cursor):
        boundary = empty_order_group("boundary")
        final = empty_order_group("final")
        if cursor is None:
            return [*self.orders, boundary]
        if cursor == "cursor-boundary":
            return [boundary, final]
        if cursor == "cursor-final":
            return []
        raise AssertionError(f"unexpected history cursor: {cursor}")


class FakeReadOnlyBrokerAccountApi:
    def __init__(self, scenario):
        self.scenario = scenario

    def get_account_list(self):
        return FakeResponse([{
            "account_id": ACCOUNT_ID,
            "account_type": "CASH",
            "app_secret": APP_SECRET,
            "credentials": CREDENTIAL,
            "raw_response": RAW_RESPONSE,
        }])

    def get_account_position(self, account_id):
        assert account_id == ACCOUNT_ID
        return FakeResponse(self.scenario.positions)


class FakeReadOnlyBrokerOrderApi:
    def __init__(self, scenario):
        self.scenario = scenario

    def get_order_history(
        self,
        account_id,
        *,
        page_size,
        start_date,
        end_date,
        last_client_order_id,
    ):
        assert account_id == ACCOUNT_ID
        assert page_size == 100
        assert start_date == "2026-08-01"
        assert end_date == "2026-08-31"
        return FakeResponse(
            self.scenario.history_page(last_client_order_id)
        )


class FakeReadOnlyAccountBoundary:
    def __init__(self):
        self.calls = 0

    def get_account_state(self):
        self.calls += 1
        return WebullAccountState(
            account_type="CASH",
            available_cash=1_000.0,
            position_exposure=0.0,
            open_buy_order_exposure=0.0,
            data_is_current=True,
        )


def ready_preview(symbol):
    return {
        "symbol": symbol,
        "quantity": 10,
        "limitPrice": 4.0,
        "targetPrice": 4.5,
        "tradingStopPrice": 3.5,
        "proposedExposure": 40.0,
        "status": "PREVIEW READY",
        "createdAt": "2026-08-30T19:59:00Z",
    }


def canonical_text(*paths):
    return re.sub(
        r"[^a-z0-9]",
        "",
        "\n".join(path.read_text(encoding="utf-8") for path in paths).lower(),
    )


def test_complete_account_truth_allows_once_then_boundary_loss_blocks_reuse(
    tmp_path,
):
    """Skipping a fresh whole-account mark would consume an unsafe approval."""
    preview_path = tmp_path / "previews.json"
    pnl_path = tmp_path / "pnl.json"
    approval_path = tmp_path / "approvals.json"
    paper_path = tmp_path / "paper-orders.json"
    preview_store = WebullPreviewStore(preview_path)
    preview_store.save_previews([
        ready_preview("ALPHA"),
        ready_preview("BETA"),
    ])

    scenario = BrokerScenario()
    broker_account = FakeReadOnlyBrokerAccountApi(scenario)
    broker_orders = FakeReadOnlyBrokerOrderApi(scenario)
    trade_client = SimpleNamespace(
        account_v2=broker_account,
        order_v3=broker_orders,
    )
    pnl_store = WebullPnlLedgerStore(pnl_path)
    reconciler = WebullPnlReconciler(
        store=pnl_store,
        broker_reader=WebullPnlBrokerReader(
            trade_client=trade_client,
            clock=lambda: scenario.observed_at,
        ),
        history_start_date="2026-08-01",
        preview_store=preview_store,
    )
    gate = WebullBrokerDailyLossGate(
        reconciler=reconciler,
        clock=lambda: NOW,
        max_daily_loss=50.0,
    )
    account_boundary = FakeReadOnlyAccountBoundary()
    queue = WebullApprovalQueue(
        clock=lambda: NOW,
        store=WebullApprovalStore(approval_path),
    )
    paper_store = WebullPaperOrderStore(paper_path)
    service = WebullPaperOrderService(
        approval_queue=queue,
        broker_risk_gate=gate,
        preview_store=preview_store,
        snapshot_client=account_boundary,
        paper_order_store=paper_store,
        clock=lambda: NOW,
        id_factory=lambda: "paper-order-1",
    )
    safe_account = WebullAccountState(
        account_type="CASH",
        available_cash=1_000.0,
        position_exposure=0.0,
        open_buy_order_exposure=0.0,
        data_is_current=True,
    )

    def approved_ticket(symbol):
        proposal = WebullOrderProposal(
            symbol=symbol,
            side="BUY",
            quantity=10,
            limit_price=4.0,
            manually_approved=False,
        )
        ticket = queue.create(
            proposal=proposal,
            account=safe_account,
        )
        queue.approve(
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )
        return ticket

    first_ticket = approved_ticket("ALPHA")
    first_order = service.submit_paper_order(
        symbol="ALPHA",
        approval_id=first_ticket.approval_id,
        approval_token=first_ticket.approval_token,
    )
    assert first_order.paper_order_id == "paper-order-1"
    assert queue.status(first_ticket.approval_id) == "CONSUMED"
    assert pnl_store.load().generation == 1

    scenario.positions = [scenario._position(market_price=50)]
    second_ticket = approved_ticket("BETA")
    with pytest.raises(
        WebullPaperOrderServiceError,
        match="^BROKER_RISK_CHECK_FAILED:BROKER_DAILY_LOSS_LIMIT_REACHED$",
    ):
        service.submit_paper_order(
            symbol="BETA",
            approval_id=second_ticket.approval_id,
            approval_token=second_ticket.approval_token,
        )

    assert queue.status(second_ticket.approval_id) == "APPROVED"
    assert len(paper_store.load()) == 1
    assert pnl_store.load().generation == 2
    assert account_boundary.calls == 1
    assert {
        preview["symbol"]
        for preview in WebullPreviewStore(preview_path).load_previews()
    } == {"ALPHA", "BETA"}

    for boundary in (
        trade_client,
        broker_account,
        broker_orders,
        account_boundary,
    ):
        for method_name in (
            "submit",
            "submit_order",
            "replace",
            "replace_order",
            "modify",
            "modify_order",
            "cancel",
            "cancel_order",
        ):
            assert not hasattr(boundary, method_name)

    serialized = canonical_text(
        preview_path,
        pnl_path,
        approval_path,
        paper_path,
    )
    for forbidden in (
        first_ticket.approval_token,
        second_ticket.approval_token,
        ACCOUNT_ID,
        APP_SECRET,
        CREDENTIAL,
        RAW_RESPONSE,
    ):
        assert re.sub(r"[^a-z0-9]", "", forbidden.lower()) not in serialized

    assert WEBULL_ORDER_SUBMISSION_ENABLED is False
    assert WEBULL_TRADING_KILL_SWITCH is True
