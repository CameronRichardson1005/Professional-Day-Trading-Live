from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import trading_bot.webull_paper_order_service as paper_order_service_module

from trading_bot.webull_approval import (
    WebullApprovalQueue,
)
from trading_bot.webull_broker_risk import (
    WebullBrokerRiskDecision,
)
from trading_bot.webull_paper_order_service import (
    WebullPaperOrderService,
    WebullPaperOrderServiceError,
)
from trading_bot.webull_paper_order_store import (
    WebullPaperOrderRecord,
    WebullPaperOrderStore,
)
from trading_bot.webull_preview_store import (
    WebullPreviewStore,
)
from trading_bot.webull_safety import (
    WebullAccountState,
    WebullOrderProposal,
)


class FakeSnapshotClient:
    def __init__(
        self,
        account: WebullAccountState,
    ) -> None:
        self.account = account
        self.calls = 0

    def get_account_state(
        self,
    ) -> WebullAccountState:
        self.calls += 1
        return self.account


class FakeBrokerRiskGate:
    def __init__(self, decision):
        self.decision = decision
        self.calls = []

    def evaluate(self, *, target_date):
        self.calls.append(target_date)
        if isinstance(self.decision, Exception):
            raise self.decision
        return self.decision


SERVICE_NOW = datetime(
    2026,
    8,
    6,
    20,
    1,
    tzinfo=UTC,
)


def allowed_broker_risk():
    return WebullBrokerRiskDecision(
        allowed=True,
        reason="BROKER_RISK_APPROVED",
        trading_date=SERVICE_NOW.astimezone(
            ZoneInfo("America/New_York")
        ).date().isoformat(),
        verified_at=SERVICE_NOW,
        generation=1,
        daily_realized_pnl=0.0,
        current_unrealized_pnl=0.0,
        marked_pnl=0.0,
        max_daily_loss=50.0,
        remaining_daily_loss=50.0,
    )


def blocked_broker_risk():
    return WebullBrokerRiskDecision(
        allowed=False,
        reason="BROKER_DAILY_LOSS_LIMIT_REACHED",
        trading_date="2026-08-06",
        verified_at=None,
        generation=None,
        daily_realized_pnl=None,
        current_unrealized_pnl=None,
        marked_pnl=None,
        max_daily_loss=50.0,
        remaining_daily_loss=None,
    )


def cash_account(
    *,
    available_cash: float = 500.0,
    position_exposure: float = 0.0,
    open_buy_order_exposure: float = 0.0,
) -> WebullAccountState:
    return WebullAccountState(
        account_type="CASH",
        available_cash=available_cash,
        position_exposure=position_exposure,
        open_buy_order_exposure=(
            open_buy_order_exposure
        ),
        data_is_current=True,
    )


def build_service(tmp_path):
    preview_store = WebullPreviewStore(
        tmp_path / "previews.json"
    )

    preview_store.save_previews([
        {
            "symbol": "OPEN",
            "quantity": 10,
            "limitPrice": 4.25,
            "targetPrice": 4.60,
            "tradingStopPrice": 4.10,
            "proposedExposure": 42.50,
            "status": "PREVIEW READY",
            "createdAt": (
                "2026-08-06T20:00:00Z"
            ),
        }
    ])

    queue = WebullApprovalQueue(
        clock=lambda: SERVICE_NOW,
    )

    proposal = WebullOrderProposal(
        symbol="OPEN",
        side="BUY",
        quantity=10,
        limit_price=4.25,
        manually_approved=False,
    )

    ticket = queue.create(
        proposal=proposal,
        account=cash_account(),
    )

    queue.approve(
        approval_id=ticket.approval_id,
        approval_token=ticket.approval_token,
    )

    snapshot = FakeSnapshotClient(
        cash_account()
    )

    store = WebullPaperOrderStore(
        tmp_path / "paper-orders.json"
    )

    service = WebullPaperOrderService(
        approval_queue=queue,
        broker_risk_gate=FakeBrokerRiskGate(
            allowed_broker_risk()
        ),
        preview_store=preview_store,
        snapshot_client=snapshot,
        paper_order_store=store,
        clock=lambda: SERVICE_NOW,
        id_factory=lambda: "paper-order-1",
    )

    return (
        service,
        queue,
        ticket,
        snapshot,
        store,
    )


def test_approved_preview_creates_paper_order(
    tmp_path,
):
    service, queue, ticket, snapshot, store = (
        build_service(tmp_path)
    )

    result = service.submit_paper_order(
        symbol="open",
        approval_id=ticket.approval_id,
        approval_token=ticket.approval_token,
    )

    assert result.paper_order_id == "paper-order-1"
    assert result.symbol == "OPEN"
    assert result.side == "BUY"
    assert result.quantity == 10
    assert result.limit_price == 4.25
    assert result.proposed_exposure == 42.50
    assert result.status == "PAPER SUBMITTED"
    assert snapshot.calls == 1
    assert queue.status(ticket.approval_id) == (
        "CONSUMED"
    )

    persisted = store.load()["paper-order-1"]

    assert persisted == result


def test_retired_quick_flip_preview_is_rejected_before_mutation(
    tmp_path,
):
    service, queue, ticket, snapshot, store = (
        build_service(tmp_path)
    )
    retired = service.preview_store.load_preview("OPEN")
    retired["strategyName"] = "QUICK_FLIP"

    class HistoricalPreviewStore:
        @staticmethod
        def load_preview(symbol):
            assert symbol == "OPEN"
            return dict(retired)

    service.preview_store = HistoricalPreviewStore()

    with pytest.raises(
        WebullPaperOrderServiceError,
        match="RETIRED_STRATEGY",
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )

    assert queue.status(ticket.approval_id) == "APPROVED"
    assert store.load() == {}
    assert snapshot.calls == 0
    assert service.broker_risk_gate.calls == []


def test_progressing_clock_validates_after_fresh_broker_observation(
    tmp_path,
    monkeypatch,
):
    """A broker read completed after submission must remain valid authority."""
    submitted_at = SERVICE_NOW
    observed_at = submitted_at + timedelta(seconds=2)
    validation_now = observed_at + timedelta(seconds=1)
    events = []

    service, queue, ticket, snapshot, store = (
        build_service(tmp_path)
    )
    broker_risk = replace(
        allowed_broker_risk(),
        verified_at=observed_at,
    )

    original_load_preview = service.preview_store.load_preview

    def load_preview(symbol):
        events.append("preview.load")
        return original_load_preview(symbol)

    original_store_load = store.load

    def store_load():
        events.append("paper_store.load")
        return original_store_load()

    original_paper_risk = (
        paper_order_service_module.evaluate_webull_paper_risk
    )

    def evaluate_paper_risk(**kwargs):
        events.append("paper_risk.evaluate")
        return original_paper_risk(**kwargs)

    moments = iter((submitted_at, validation_now))

    def service_clock():
        moment = next(moments)
        events.append(
            "clock.submitted"
            if moment == submitted_at
            else "clock.validation"
        )
        return moment

    def evaluate_broker_risk(*, target_date):
        events.append("broker_risk.evaluate")
        assert target_date == "2026-08-06"
        return broker_risk

    original_snapshot = snapshot.get_account_state

    def get_account_state():
        events.append("account_snapshot.read")
        return original_snapshot()

    original_claim = queue.claim_for_paper_submission

    def claim_for_paper_submission(**kwargs):
        events.append("approval.claim")
        return original_claim(**kwargs)

    original_store_add = store.add

    def store_add(record):
        events.append("paper_store.add")
        return original_store_add(record)

    monkeypatch.setattr(
        service.preview_store,
        "load_preview",
        load_preview,
    )
    monkeypatch.setattr(store, "load", store_load)
    monkeypatch.setattr(
        paper_order_service_module,
        "evaluate_webull_paper_risk",
        evaluate_paper_risk,
    )
    service.clock = service_clock
    service.broker_risk_gate.evaluate = evaluate_broker_risk
    queue._clock = lambda: validation_now
    monkeypatch.setattr(
        snapshot,
        "get_account_state",
        get_account_state,
    )
    monkeypatch.setattr(
        queue,
        "claim_for_paper_submission",
        claim_for_paper_submission,
    )
    monkeypatch.setattr(store, "add", store_add)

    result = service.submit_paper_order(
        symbol="OPEN",
        approval_id=ticket.approval_id,
        approval_token=ticket.approval_token,
    )

    assert broker_risk.verified_at == observed_at
    assert submitted_at < observed_at <= validation_now
    assert result.submitted_at == submitted_at
    assert events == [
        "preview.load",
        "paper_store.load",
        "clock.submitted",
        "paper_risk.evaluate",
        "broker_risk.evaluate",
        "clock.validation",
        "account_snapshot.read",
        "approval.claim",
        "paper_store.add",
        "paper_store.load",
    ]


def test_broker_daily_loss_block_preserves_approval_and_paper_store(
    tmp_path,
):
    """Skipping a broker-loss block would consume an unsafe approval."""
    service, queue, ticket, snapshot, store = (
        build_service(tmp_path)
    )
    gate = FakeBrokerRiskGate(blocked_broker_risk())
    service.broker_risk_gate = gate

    with pytest.raises(
        WebullPaperOrderServiceError,
        match=(
            "^BROKER_RISK_CHECK_FAILED:"
            "BROKER_DAILY_LOSS_LIMIT_REACHED$"
        ),
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )

    assert gate.calls == ["2026-08-06"]
    assert snapshot.calls == 0
    assert queue.status(ticket.approval_id) == "APPROVED"
    assert store.load() == {}


def test_broker_risk_gate_exception_preserves_approval_and_paper_store(
    tmp_path,
):
    """Leaking a broker-gate failure would make approval reuse unsafe."""
    service, queue, ticket, snapshot, store = (
        build_service(tmp_path)
    )
    gate = FakeBrokerRiskGate(RuntimeError("broker detail"))
    service.broker_risk_gate = gate

    with pytest.raises(
        WebullPaperOrderServiceError,
        match=(
            "^BROKER_RISK_CHECK_FAILED:"
            "BROKER_RISK_RECONCILIATION_FAILED$"
        ),
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )

    assert gate.calls == ["2026-08-06"]
    assert snapshot.calls == 0
    assert queue.status(ticket.approval_id) == "APPROVED"
    assert store.load() == {}


def test_malformed_broker_risk_result_preserves_approval_and_paper_store(
    tmp_path,
):
    """Accepting a malformed broker decision could bypass the risk gate."""
    service, queue, ticket, snapshot, store = (
        build_service(tmp_path)
    )
    gate = FakeBrokerRiskGate(object())
    service.broker_risk_gate = gate

    with pytest.raises(
        WebullPaperOrderServiceError,
        match=(
            "^BROKER_RISK_CHECK_FAILED:"
            "BROKER_RISK_RESULT_INVALID$"
        ),
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )

    assert gate.calls == ["2026-08-06"]
    assert snapshot.calls == 0
    assert queue.status(ticket.approval_id) == "APPROVED"
    assert store.load() == {}


@pytest.mark.parametrize(
    "decision",
    [
        replace(
            allowed_broker_risk(),
            reason="UNTRUSTED_ALLOWED_REASON",
        ),
        replace(
            allowed_broker_risk(),
            verified_at=SERVICE_NOW - timedelta(
                seconds=61
            ),
        ),
        replace(
            blocked_broker_risk(),
            reason="untrusted broker detail",
        ),
    ],
)
def test_invalid_broker_risk_decision_preserves_approval_and_paper_store(
    tmp_path,
    decision,
):
    """Malformed gate authority must fail before any account access."""
    service, queue, ticket, snapshot, store = (
        build_service(tmp_path)
    )
    gate = FakeBrokerRiskGate(decision)
    service.broker_risk_gate = gate

    with pytest.raises(
        WebullPaperOrderServiceError,
        match=(
            "^BROKER_RISK_CHECK_FAILED:"
            "BROKER_RISK_RESULT_INVALID$"
        ),
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )

    assert gate.calls == ["2026-08-06"]
    assert snapshot.calls == 0
    assert queue.status(ticket.approval_id) == "APPROVED"
    assert store.load() == {}


def test_duplicate_paper_submission_is_blocked(
    tmp_path,
):
    service, _, ticket, _, _ = (
        build_service(tmp_path)
    )

    service.submit_paper_order(
        symbol="OPEN",
        approval_id=ticket.approval_id,
        approval_token=ticket.approval_token,
    )

    with pytest.raises(
        WebullPaperOrderServiceError,
        match="DUPLICATE_PAPER_SUBMISSION",
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )


def test_unapproved_ticket_is_rejected(tmp_path):
    preview_store = WebullPreviewStore(
        tmp_path / "previews.json"
    )

    preview_store.save_previews([
        {
            "symbol": "OPEN",
            "quantity": 10,
            "limitPrice": 4.25,
            "targetPrice": 4.60,
            "tradingStopPrice": 4.10,
            "proposedExposure": 42.50,
            "status": "PREVIEW READY",
            "createdAt": (
                "2026-08-06T20:00:00Z"
            ),
        }
    ])

    queue = WebullApprovalQueue(
        clock=lambda: SERVICE_NOW,
    )

    proposal = WebullOrderProposal(
        symbol="OPEN",
        side="BUY",
        quantity=10,
        limit_price=4.25,
    )

    ticket = queue.create(
        proposal=proposal,
        account=cash_account(),
    )

    service = WebullPaperOrderService(
        approval_queue=queue,
        broker_risk_gate=FakeBrokerRiskGate(
            allowed_broker_risk()
        ),
        preview_store=preview_store,
        snapshot_client=FakeSnapshotClient(
            cash_account()
        ),
        paper_order_store=WebullPaperOrderStore(
            tmp_path / "paper-orders.json"
        ),
        clock=lambda: SERVICE_NOW,
    )

    with pytest.raises(
        WebullPaperOrderServiceError,
        match="APPROVAL_NOT_APPROVED",
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )


def test_changed_preview_is_rejected(tmp_path):
    service, _, ticket, _, _ = (
        build_service(tmp_path)
    )

    service.preview_store.save_previews([
        {
            "symbol": "OPEN",
            "quantity": 11,
            "limitPrice": 4.25,
            "targetPrice": 4.60,
            "tradingStopPrice": 4.10,
            "proposedExposure": 46.75,
            "status": "PREVIEW READY",
            "createdAt": (
                "2026-08-06T20:00:00Z"
            ),
        }
    ])

    with pytest.raises(
        WebullPaperOrderServiceError,
        match="ORDER_CHANGED_AFTER_APPROVAL",
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )


def test_fresh_account_recheck_can_block_order(
    tmp_path,
):
    service, _, ticket, _, _ = (
        build_service(tmp_path)
    )

    service.snapshot_client = FakeSnapshotClient(
        cash_account(
            available_cash=42.50,
            position_exposure=470.0
        )
    )

    with pytest.raises(
        WebullPaperOrderServiceError,
        match="FINAL_SAFETY_RECHECK_FAILED",
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )


def test_missing_preview_is_rejected(tmp_path):
    queue = WebullApprovalQueue()

    service = WebullPaperOrderService(
        approval_queue=queue,
        broker_risk_gate=FakeBrokerRiskGate(
            allowed_broker_risk()
        ),
        preview_store=WebullPreviewStore(
            tmp_path / "missing.json"
        ),
        snapshot_client=FakeSnapshotClient(
            cash_account()
        ),
        paper_order_store=WebullPaperOrderStore(
            tmp_path / "paper-orders.json"
        ),
    )

    with pytest.raises(
        WebullPaperOrderServiceError,
        match="PREVIEW_NOT_FOUND",
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id="approval",
            approval_token="token",
        )


def test_service_exposes_no_broker_actions(
    tmp_path,
):
    service, _, _, _, _ = build_service(
        tmp_path
    )

    assert not hasattr(service, "place_order")
    assert not hasattr(service, "replace_order")
    assert not hasattr(service, "cancel_order")
    assert not hasattr(service, "submit_order")


class FailingPaperOrderStore:
    def load(self):
        return {}

    def add(self, record):
        from trading_bot.webull_paper_order_store import (
            WebullPaperOrderStoreError,
        )

        raise WebullPaperOrderStoreError(
            "SIMULATED_DISK_FAILURE"
        )


def test_persistence_failure_restores_approval(
    tmp_path,
):
    service, queue, ticket, _, _ = (
        build_service(tmp_path)
    )

    service.paper_order_store = (
        FailingPaperOrderStore()
    )

    with pytest.raises(
        WebullPaperOrderServiceError,
        match="PAPER_ORDER_PERSISTENCE_FAILED",
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )

    assert queue.status(ticket.approval_id) == (
        "APPROVED"
    )


class WroteThenFailedPaperOrderStore:
    def __init__(self):
        self.records = {}

    def load(self):
        return self.records

    def add(self, record):
        from trading_bot.webull_paper_order_store import (
            WebullPaperOrderStoreError,
        )

        self.records[record.paper_order_id] = record

        raise WebullPaperOrderStoreError(
            "SIMULATED_POST_WRITE_FAILURE"
        )


def test_post_write_failure_keeps_approval_consumed(
    tmp_path,
):
    service, queue, ticket, _, _ = (
        build_service(tmp_path)
    )

    store = WroteThenFailedPaperOrderStore()
    service.paper_order_store = store

    result = service.submit_paper_order(
        symbol="OPEN",
        approval_id=ticket.approval_id,
        approval_token=ticket.approval_token,
    )

    assert result.status == "PAPER SUBMITTED"
    assert queue.status(ticket.approval_id) == (
        "CONSUMED"
    )
    assert len(store.records) == 1


def test_missing_lifecycle_data_is_rejected(
    tmp_path,
):
    service, _, ticket, _, _ = (
        build_service(tmp_path)
    )

    service.preview_store.save_previews([
        {
            "symbol": "OPEN",
            "quantity": 10,
            "limitPrice": 4.25,
            "proposedExposure": 42.50,
            "status": "PREVIEW READY",
            "createdAt": (
                "2026-08-06T20:00:00Z"
            ),
        }
    ])

    with pytest.raises(
        WebullPaperOrderServiceError,
        match="PREVIEW_LIFECYCLE_DATA_MISSING",
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )


def test_paper_submission_blocks_when_simulated_cash_is_insufficient(
    tmp_path,
    monkeypatch,
):
    service, queue, ticket, _, store = (
        build_service(tmp_path)
    )

    monkeypatch.setenv(
        "WEBULL_PAPER_STARTING_CASH",
        "40",
    )
    monkeypatch.setenv(
        "WEBULL_PAPER_MAX_DAILY_LOSS",
        "50",
    )

    with pytest.raises(
        WebullPaperOrderServiceError,
        match="PAPER_INSUFFICIENT_AVAILABLE_CASH",
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )

    assert queue.status(ticket.approval_id) == (
        "APPROVED"
    )
    assert store.load() == {}


def test_pending_paper_order_reserves_cash_before_second_submission(
    tmp_path,
    monkeypatch,
):
    service, queue, ticket, _, store = (
        build_service(tmp_path)
    )

    monkeypatch.setenv(
        "WEBULL_PAPER_STARTING_CASH",
        "80",
    )
    monkeypatch.setenv(
        "WEBULL_PAPER_MAX_DAILY_LOSS",
        "50",
    )

    first = service.submit_paper_order(
        symbol="OPEN",
        approval_id=ticket.approval_id,
        approval_token=ticket.approval_token,
    )

    assert first.lifecycle_status == (
        "ENTRY PENDING"
    )

    second_preview = WebullPreviewStore(
        service.preview_store.path
    )

    second_preview.save_previews([
        {
            "symbol": "SOUN",
            "quantity": 10,
            "limitPrice": 4.25,
            "targetPrice": 4.50,
            "tradingStopPrice": 4.00,
            "proposedExposure": 42.50,
            "status": "PREVIEW READY",
            "createdAt": "2026-08-06T20:02:00Z",
        }
    ])

    second_proposal = WebullOrderProposal(
        symbol="SOUN",
        side="BUY",
        quantity=10,
        limit_price=4.25,
        manually_approved=False,
    )

    second_ticket = queue.create(
        proposal=second_proposal,
        account=cash_account(),
    )

    queue.approve(
        approval_id=second_ticket.approval_id,
        approval_token=(
            second_ticket.approval_token
        ),
    )

    with pytest.raises(
        WebullPaperOrderServiceError,
        match="PAPER_INSUFFICIENT_AVAILABLE_CASH",
    ):
        service.submit_paper_order(
            symbol="SOUN",
            approval_id=second_ticket.approval_id,
            approval_token=(
                second_ticket.approval_token
            ),
        )

    assert queue.status(
        second_ticket.approval_id
    ) == "APPROVED"

    assert len(store.load()) == 1


def test_daily_loss_halt_blocks_service_before_approval_consumption(
    tmp_path,
    monkeypatch,
):
    service, queue, ticket, snapshot, store = (
        build_service(tmp_path)
    )

    monkeypatch.setenv(
        "WEBULL_PAPER_STARTING_CASH",
        "10000",
    )
    monkeypatch.setenv(
        "WEBULL_PAPER_MAX_DAILY_LOSS",
        "50",
    )

    loss_time = datetime(
        2026,
        8,
        6,
        19,
        30,
        tzinfo=UTC,
    )

    prior = WebullPaperOrderRecord(
        paper_order_id="prior-loss",
        approval_reference="prior-approval",
        idempotency_key="prior-key",
        symbol="SOUN",
        side="BUY",
        quantity=10,
        limit_price=10.0,
        proposed_exposure=100.0,
        status="PAPER SUBMITTED",
        created_at=loss_time,
        submitted_at=loss_time,
        safety_reason="APPROVED_BY_SAFETY_GATE",
        target_price=11.0,
        stop_price=5.0,
        lifecycle_status="CLOSED",
        filled_at=loss_time,
        fill_price=10.0,
        highest_price=10.0,
        lowest_price=5.0,
        mfe_pct=0.0,
        mae_pct=-50.0,
        closed_at=loss_time,
        exit_price=5.0,
        exit_reason="STOP",
        realized_pnl=-50.0,
        return_pct=-50.0,
    )

    store.add(prior)

    with pytest.raises(
        WebullPaperOrderServiceError,
        match="PAPER_DAILY_LOSS_LIMIT_REACHED",
    ):
        service.submit_paper_order(
            symbol="OPEN",
            approval_id=ticket.approval_id,
            approval_token=ticket.approval_token,
        )

    # Portfolio risk is checked before the existing
    # Webull account snapshot / approval claim.
    assert snapshot.calls == 0

    # The user's approval remains available rather than being
    # incorrectly consumed by a blocked paper submission.
    assert queue.status(ticket.approval_id) == (
        "APPROVED"
    )

    persisted = store.load()

    assert set(persisted) == {
        "prior-loss",
    }
