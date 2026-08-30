from datetime import UTC, datetime
from types import SimpleNamespace

from trading_bot.bot import TradingBot
from trading_bot.webull_approval import (
    WebullApprovalTicket,
)


def ready_preview():
    return {
        "symbol": "OPEN",
        "status": "PREVIEW READY",
        "quantity": 25,
        "limitBuy": 4.25,
        "estimatedPositionValue": 106.25,
        "tradingStopLoss": 4.05,
    }


def test_integrated_paper_confirmation_decline():
    bot = object.__new__(TradingBot)

    calls = []

    bot.request_webull_approval = (
        lambda symbol: calls.append(
            ("request", symbol)
        )
    )

    records = (
        bot.process_webull_paper_confirmations(
            preview_results=[ready_preview()],
            input_fn=lambda prompt: "n",
        )
    )

    assert records == []
    assert calls == []


def test_integrated_paper_confirmation_approves_and_records():
    bot = object.__new__(TradingBot)

    calls = []

    ticket = WebullApprovalTicket(
        approval_id="approval-1",
        approval_token="secret-token",
        symbol="OPEN",
        quantity=25,
        limit_price=4.25,
        proposed_exposure=106.25,
        created_at=datetime.now(UTC),
        expires_at=datetime.now(UTC),
    )

    def request(symbol):
        calls.append(
            ("request", symbol)
        )
        return ticket

    def confirm(**kwargs):
        calls.append(
            (
                "confirm",
                kwargs["approval_id"],
                kwargs["approval_token"],
            )
        )
        return "APPROVED"

    def submit(**kwargs):
        calls.append(
            (
                "submit",
                kwargs["symbol"],
                kwargs["approval_id"],
                kwargs["approval_token"],
            )
        )
        return SimpleNamespace(
            status="PAPER SUBMITTED",
        )

    bot.request_webull_approval = request
    bot.confirm_webull_approval = confirm
    bot.submit_webull_paper_order = submit

    records = (
        bot.process_webull_paper_confirmations(
            preview_results=[ready_preview()],
            input_fn=lambda prompt: "y",
        )
    )

    assert len(records) == 1

    assert calls == [
        ("request", "OPEN"),
        (
            "confirm",
            "approval-1",
            "secret-token",
        ),
        (
            "submit",
            "OPEN",
            "approval-1",
            "secret-token",
        ),
    ]


def test_integrated_paper_confirmation_skips_failed_preview():
    bot = object.__new__(TradingBot)

    records = (
        bot.process_webull_paper_confirmations(
            preview_results=[{
                "symbol": "OPEN",
                "status": "PREVIEW FAILED",
            }],
            input_fn=lambda prompt: (
                (_ for _ in ()).throw(
                    AssertionError(
                        "Should not prompt."
                    )
                )
            ),
        )
    )

    assert records == []


def test_integrated_paper_confirmation_skips_unfunded_preview():
    bot = object.__new__(TradingBot)

    records = bot.process_webull_paper_confirmations(
        preview_results=[{
            "symbol": "OPEN",
            "status": "PREVIEW UNFUNDED",
            "orderable": False,
        }],
        input_fn=lambda prompt: (
            (_ for _ in ()).throw(
                AssertionError("Should not prompt.")
            )
        ),
    )

    assert records == []


def test_integrated_confirmation_explains_cash_risk_block(
    capsys,
):
    bot = object.__new__(TradingBot)

    ticket = WebullApprovalTicket(
        approval_id="approval-1",
        approval_token="secret-token",
        symbol="OPEN",
        quantity=25,
        limit_price=4.25,
        proposed_exposure=106.25,
        created_at=datetime.now(UTC),
        expires_at=datetime.now(UTC),
    )

    bot.request_webull_approval = (
        lambda symbol: ticket
    )
    bot.confirm_webull_approval = (
        lambda **kwargs: "APPROVED"
    )

    def blocked(**kwargs):
        raise RuntimeError(
            "PAPER_INSUFFICIENT_AVAILABLE_CASH"
        )

    bot.submit_webull_paper_order = blocked

    records = bot.process_webull_paper_confirmations(
        preview_results=[ready_preview()],
        input_fn=lambda prompt: "y",
    )

    output = capsys.readouterr().out

    assert records == []
    assert (
        "OPEN: BLOCKED BY PAPER RISK · insufficient "
        "simulated cash available for this order"
        in output
    )
    assert (
        "NO WEBULL BROKER ORDER WAS SUBMITTED"
        in output
    )


def test_integrated_confirmation_explains_daily_loss_halt(
    capsys,
):
    bot = object.__new__(TradingBot)

    ticket = WebullApprovalTicket(
        approval_id="approval-1",
        approval_token="secret-token",
        symbol="OPEN",
        quantity=25,
        limit_price=4.25,
        proposed_exposure=106.25,
        created_at=datetime.now(UTC),
        expires_at=datetime.now(UTC),
    )

    bot.request_webull_approval = (
        lambda symbol: ticket
    )
    bot.confirm_webull_approval = (
        lambda **kwargs: "APPROVED"
    )

    def blocked(**kwargs):
        raise RuntimeError(
            "PAPER_DAILY_LOSS_LIMIT_REACHED"
        )

    bot.submit_webull_paper_order = blocked

    records = bot.process_webull_paper_confirmations(
        preview_results=[ready_preview()],
        input_fn=lambda prompt: "y",
    )

    output = capsys.readouterr().out

    assert records == []
    assert (
        "OPEN: BLOCKED BY PAPER RISK · daily "
        "realized-loss limit has been reached"
        in output
    )
    assert (
        "NO WEBULL BROKER ORDER WAS SUBMITTED"
        in output
    )


def test_paper_trade_failure_message_fails_closed():
    message = TradingBot._paper_trade_failure_message(
        RuntimeError(
            "PAPER_RISK_CHECK_FAILED:"
            "INVALID_PAPER_MAX_DAILY_LOSS"
        )
    )

    assert message == (
        "BLOCKED BY PAPER RISK · local paper risk "
        "status could not be verified safely"
    )


def test_paper_trade_failure_message_preserves_other_errors():
    message = TradingBot._paper_trade_failure_message(
        RuntimeError("PREVIEW_NOT_FOUND")
    )

    assert message == (
        "LOCAL PAPER trade failed · PREVIEW_NOT_FOUND"
    )


def test_confirmation_shows_risk_before_prompt(
    monkeypatch,
    capsys,
):
    import trading_bot.bot as bot_module

    bot = object.__new__(TradingBot)

    seen = {}

    def load_risk(*, date_str, store):
        seen["date_str"] = date_str
        seen["store"] = store

        return SimpleNamespace(
            trading_allowed=True,
            reason="PAPER_TRADING_ALLOWED",
            available_for_new_orders=850.0,
            pending_reserved_cash=150.0,
            daily_realized_pnl=-10.0,
            max_daily_loss=50.0,
            remaining_daily_loss=40.0,
        )

    monkeypatch.setattr(
        bot_module,
        "load_webull_paper_risk_status",
        load_risk,
    )

    prompts = []

    bot.request_webull_approval = (
        lambda symbol: (_ for _ in ()).throw(
            AssertionError(
                "Declined trade should not request approval."
            )
        )
    )

    records = bot.process_webull_paper_confirmations(
        preview_results=[ready_preview()],
        date_str="2026-08-07",
        input_fn=lambda prompt: (
            prompts.append(prompt) or "n"
        ),
    )

    output = capsys.readouterr().out

    assert records == []
    assert seen == {
        "date_str": "2026-08-07",
        "store": None,
    }
    assert len(prompts) == 1

    assert "Paper risk: TRADING ALLOWED" in output
    assert (
        "Available for new orders: $850.00"
        in output
    )
    assert "Pending reserved: $150.00" in output
    assert "Daily realized P&L: $-10.00" in output
    assert (
        "Remaining daily loss: $40.00 of $50.00"
        in output
    )


def test_confirmation_skips_prompt_when_risk_halted(
    monkeypatch,
    capsys,
):
    import trading_bot.bot as bot_module

    bot = object.__new__(TradingBot)
    bot.webull_paper_lifecycle_tracker = (
        SimpleNamespace(store="paper-store")
    )

    monkeypatch.setattr(
        bot_module,
        "load_webull_paper_risk_status",
        lambda **kwargs: SimpleNamespace(
            trading_allowed=False,
            reason="PAPER_DAILY_LOSS_LIMIT_REACHED",
            available_for_new_orders=950.0,
            pending_reserved_cash=0.0,
            daily_realized_pnl=-50.0,
            max_daily_loss=50.0,
            remaining_daily_loss=0.0,
        ),
    )

    bot.request_webull_approval = (
        lambda symbol: (_ for _ in ()).throw(
            AssertionError(
                "Halted trade should not request approval."
            )
        )
    )

    records = bot.process_webull_paper_confirmations(
        preview_results=[ready_preview()],
        date_str="2026-08-07",
        input_fn=lambda prompt: (
            (_ for _ in ()).throw(
                AssertionError(
                    "Halted trade should not prompt."
                )
            )
        ),
    )

    output = capsys.readouterr().out

    assert records == []
    assert "Paper risk: TRADING HALTED" in output
    assert (
        "BLOCKED BY PAPER RISK · daily "
        "realized-loss limit has been reached"
        in output
    )
    assert (
        "NO WEBULL BROKER ORDER WAS SUBMITTED"
        in output
    )


def test_confirmation_risk_display_failure_does_not_bypass_final_gate(
    monkeypatch,
    capsys,
):
    import trading_bot.bot as bot_module

    bot = object.__new__(TradingBot)
    bot.webull_paper_lifecycle_tracker = None

    def fail_risk(**kwargs):
        raise RuntimeError("ledger unavailable")

    monkeypatch.setattr(
        bot_module,
        "load_webull_paper_risk_status",
        fail_risk,
    )

    ticket = WebullApprovalTicket(
        approval_id="approval-1",
        approval_token="secret-token",
        symbol="OPEN",
        quantity=25,
        limit_price=4.25,
        proposed_exposure=106.25,
        created_at=datetime.now(UTC),
        expires_at=datetime.now(UTC),
    )

    bot.request_webull_approval = (
        lambda symbol: ticket
    )
    bot.confirm_webull_approval = (
        lambda **kwargs: "APPROVED"
    )

    def final_gate(**kwargs):
        raise RuntimeError(
            "PAPER_RISK_CHECK_FAILED:"
            "LEDGER_UNAVAILABLE"
        )

    bot.submit_webull_paper_order = final_gate

    records = bot.process_webull_paper_confirmations(
        preview_results=[ready_preview()],
        date_str="2026-08-07",
        input_fn=lambda prompt: "y",
    )

    output = capsys.readouterr().out

    assert records == []

    assert "Paper risk status: UNAVAILABLE" in output
    assert (
        "local paper risk status could not be "
        "verified safely"
        in output
    )
    assert (
        "NO WEBULL BROKER ORDER WAS SUBMITTED"
        in output
    )


def test_paper_submission_passes_broker_risk_gate_to_service(
    monkeypatch,
):
    import trading_bot.bot as bot_module

    bot = object.__new__(TradingBot)
    approval_queue = object()
    broker_risk_gate = object()
    expected_record = SimpleNamespace(status="PAPER SUBMITTED")
    constructed = []

    class CapturingService:
        def __init__(self, **kwargs):
            constructed.append(kwargs)

        def submit_paper_order(self, **kwargs):
            assert kwargs == {
                "symbol": "OPEN",
                "approval_id": "approval-1",
                "approval_token": "secret-token",
            }
            return expected_record

    bot.webull_approval_queue = approval_queue
    bot._build_webull_broker_risk_gate = lambda: broker_risk_gate
    monkeypatch.setattr(
        bot_module,
        "WebullPaperOrderService",
        CapturingService,
    )

    returned = bot.submit_webull_paper_order(
        symbol="OPEN",
        approval_id="approval-1",
        approval_token="secret-token",
    )

    assert returned is expected_record
    assert constructed == [{
        "approval_queue": approval_queue,
        "broker_risk_gate": broker_risk_gate,
    }]


def test_preview_approval_request_and_confirmation_do_not_build_broker_risk_gate(
    monkeypatch,
):
    import trading_bot.bot as bot_module

    now = datetime.now(UTC)
    ticket = WebullApprovalTicket(
        approval_id="approval-1",
        approval_token="secret-token",
        symbol="OPEN",
        quantity=25,
        limit_price=4.25,
        proposed_exposure=106.25,
        created_at=now,
        expires_at=now,
    )

    class ApprovalQueue:
        def __init__(self):
            self.calls = []

        def has_active_duplicate(self, proposal):
            self.calls.append(("duplicate", proposal.symbol))
            return False

        def create(self, *, proposal, account):
            self.calls.append(("create", proposal.symbol, account))
            return ticket

        def approve(self, *, approval_id, approval_token):
            self.calls.append(("approve", approval_id, approval_token))

        def status(self, approval_id):
            self.calls.append(("status", approval_id))
            return "APPROVED"

    class PreviewStore:
        def load_preview(self, symbol):
            assert symbol == "OPEN"
            return {
                "status": "PREVIEW READY",
                "createdAt": now.isoformat(),
                "quantity": 25,
                "limitPrice": 4.25,
                "proposedExposure": 106.25,
            }

    class SnapshotClient:
        def get_account_state(self):
            return "account-state"

    bot = object.__new__(TradingBot)
    bot.webull_approval_queue = ApprovalQueue()
    bot._build_webull_broker_risk_gate = lambda: (_ for _ in ()).throw(
        AssertionError("Preview approval must not build broker risk gate.")
    )
    monkeypatch.setattr(bot_module, "WebullPreviewStore", PreviewStore)
    monkeypatch.setattr(
        bot_module,
        "WebullAccountSnapshotClient",
        SnapshotClient,
    )

    assert bot.request_webull_approval("open") is ticket
    assert bot.confirm_webull_approval(
        approval_id="approval-1",
        approval_token="secret-token",
    ) == "APPROVED"
    assert bot.webull_approval_queue.calls == [
        ("duplicate", "OPEN"),
        ("create", "OPEN", "account-state"),
        ("approve", "approval-1", "secret-token"),
        ("status", "approval-1"),
    ]
