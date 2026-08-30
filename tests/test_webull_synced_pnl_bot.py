from datetime import UTC, datetime
from types import SimpleNamespace

import trading_bot.bot as bot_module
import trading_bot.config as config
from trading_bot.bot import TradingBot
from trading_bot.webull_pnl_reconciler import WebullPnlReconciliationResult


class FakeReconciler:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def reconcile(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


class FakeSheets:
    def __init__(self):
        self.calls = []

    def write_webull_pnl_reconciliation_status(self, **kwargs):
        self.calls.append(("status", kwargs))

    def write_webull_pnl_positions(self, **kwargs):
        self.calls.append(("positions", kwargs))

    def write_webull_pnl_daily_snapshot(self, snapshot):
        self.calls.append(("daily", snapshot))

    def write_webull_pnl_daily_snapshots(self, snapshots):
        self.calls.append(("daily_batch", snapshots))


def make_bot():
    bot = object.__new__(TradingBot)
    bot.trading_sheets = FakeSheets()
    bot.initialise_trading_sheets = lambda: None
    return bot


def result(*, verified=True, daily=True, diagnostic_code=None):
    snapshot = SimpleNamespace(date="2026-08-27") if daily else None
    state = SimpleNamespace(generation=4, trades=("trade",))
    return WebullPnlReconciliationResult(
        verified=verified,
        outcome="VERIFIED" if verified else "REVIEW_REQUIRED",
        state=state,
        daily_snapshot=snapshot,
        diagnostic_code=diagnostic_code,
        appended_daily_snapshots=(() if snapshot is None else (snapshot,)),
    )


def test_success_writes_status_positions_and_optional_daily_snapshot():
    bot = make_bot()
    reconciler = FakeReconciler(result())

    returned = bot.write_webull_synced_pnl(
        date_str="2026-08-27",
        final_mark=True,
        reconciler=reconciler,
    )

    assert returned.verified is True
    assert reconciler.calls == [{
        "target_date": "2026-08-27", "final_mark": True,
    }]
    assert [name for name, _ in bot.trading_sheets.calls] == [
        "positions", "daily_batch", "status",
    ]


def test_success_without_daily_snapshot_writes_status_and_positions_only():
    bot = make_bot()
    bot.write_webull_synced_pnl(
        date_str="2026-08-27",
        final_mark=False,
        reconciler=FakeReconciler(result(daily=False)),
    )
    assert [name for name, _ in bot.trading_sheets.calls] == [
        "positions", "status",
    ]


def test_success_projects_every_snapshot_appended_by_reconciliation():
    bot = make_bot()
    historical = SimpleNamespace(date="2026-08-26")
    target = SimpleNamespace(date="2026-08-27")
    candidate = WebullPnlReconciliationResult(
        verified=True,
        outcome="VERIFIED",
        state=SimpleNamespace(generation=4, trades=("trade",)),
        daily_snapshot=target,
        appended_daily_snapshots=(historical, target),
    )

    bot.write_webull_synced_pnl(
        date_str="2026-08-27",
        final_mark=True,
        reconciler=FakeReconciler(candidate),
    )

    assert [
        value for name, value in bot.trading_sheets.calls
        if name == "daily_batch"
    ] == [(historical, target)]


def test_unchanged_startup_retries_latest_historical_snapshot_projection():
    superseded = SimpleNamespace(
        date="2026-08-26", version=1, generation=2,
    )
    corrected = SimpleNamespace(
        date="2026-08-26", version=2, generation=4,
    )
    candidate = WebullPnlReconciliationResult(
        verified=True,
        outcome="VERIFIED",
        state=SimpleNamespace(
            generation=4,
            trades=("trade",),
            daily_snapshots=(superseded, corrected),
        ),
        daily_snapshot=None,
        appended_daily_snapshots=(),
    )
    bot = make_bot()

    bot.write_webull_synced_pnl(
        date_str="2026-08-27",
        final_mark=False,
        reconciler=FakeReconciler(candidate),
    )

    assert [
        value for name, value in bot.trading_sheets.calls
        if name == "daily_batch"
    ] == [(corrected,)]


def test_all_latest_daily_rows_use_one_batch_projection_call():
    first = SimpleNamespace(date="2026-08-26", version=1, generation=3)
    corrected = SimpleNamespace(date="2026-08-26", version=2, generation=4)
    current = SimpleNamespace(date="2026-08-27", version=1, generation=4)
    candidate = WebullPnlReconciliationResult(
        verified=True,
        outcome="VERIFIED",
        state=SimpleNamespace(
            generation=4,
            trades=("trade",),
            daily_snapshots=(first, corrected, current),
        ),
        daily_snapshot=current,
        appended_daily_snapshots=(corrected, current),
    )
    bot = make_bot()

    bot.write_webull_synced_pnl(
        date_str="2026-08-27",
        final_mark=True,
        reconciler=FakeReconciler(candidate),
    )

    daily_calls = [
        value for name, value in bot.trading_sheets.calls
        if name in {"daily", "daily_batch"}
    ]
    assert daily_calls == [(corrected, current)]


def test_failed_reconciliation_writes_status_only():
    bot = make_bot()
    bot.write_webull_synced_pnl(
        date_str="2026-08-27",
        final_mark=True,
        reconciler=FakeReconciler(result(
            verified=False,
            daily=False,
            diagnostic_code="BROKER_HISTORY_INCOMPLETE",
        )),
    )
    assert [name for name, _ in bot.trading_sheets.calls] == ["status"]
    assert bot.trading_sheets.calls[0][1]["diagnostic_code"] == (
        "BROKER_HISTORY_INCOMPLETE"
    )


def test_sheets_initialisation_failure_does_not_block_broker_reconciliation():
    bot = object.__new__(TradingBot)
    bot.trading_sheets = None
    bot.initialise_trading_sheets = lambda: (_ for _ in ()).throw(
        RuntimeError("approvalToken=secret")
    )
    candidate = result()
    reconciler = FakeReconciler(candidate)

    returned = bot.write_webull_synced_pnl(
        date_str="2026-08-27",
        final_mark=True,
        reconciler=reconciler,
    )

    assert reconciler.calls == [{
        "target_date": "2026-08-27", "final_mark": True,
    }]
    assert returned is candidate
    assert returned.verified is True


def test_projection_failure_preserves_verified_broker_result():
    class FailingSheets(FakeSheets):
        def write_webull_pnl_positions(self, **kwargs):
            self.calls.append(("positions", kwargs))
            raise RuntimeError("rawResponse=secret")

    bot = make_bot()
    bot.trading_sheets = FailingSheets()
    candidate = result()

    returned = bot.write_webull_synced_pnl(
        date_str="2026-08-27",
        final_mark=True,
        reconciler=FakeReconciler(candidate),
    )

    assert returned is candidate
    assert returned.verified is True
    assert [name for name, _ in bot.trading_sheets.calls] == [
        "positions", "status",
    ]
    status = bot.trading_sheets.calls[-1][1]
    assert status["outcome"] == "VERIFIED"
    assert status["diagnostic_code"] == "SHEETS_PROJECTION_FAILED"


def test_reconciler_exception_replaces_stale_status_with_review_required():
    bot = make_bot()

    class FailingReconciler:
        def reconcile(self, **kwargs):
            raise RuntimeError("approvalToken=secret")

    returned = bot.write_webull_synced_pnl(
        date_str="2026-08-27",
        final_mark=True,
        reconciler=FailingReconciler(),
    )

    assert returned.verified is False
    assert [name for name, _ in bot.trading_sheets.calls] == ["status"]
    assert bot.trading_sheets.calls[0][1]["outcome"] == "REVIEW_REQUIRED"


def test_verified_result_without_state_fails_closed_to_status_only():
    bot = make_bot()
    malformed = WebullPnlReconciliationResult(
        verified=True,
        outcome="VERIFIED",
        state=None,
        daily_snapshot=None,
    )

    returned = bot.write_webull_synced_pnl(
        date_str="2026-08-27",
        final_mark=True,
        reconciler=FakeReconciler(malformed),
    )

    assert returned.verified is False
    assert returned.outcome == "REVIEW_REQUIRED"
    assert [name for name, _ in bot.trading_sheets.calls] == ["status"]
    assert bot.trading_sheets.calls[0][1]["outcome"] == "REVIEW_REQUIRED"


def test_startup_runs_once_only_when_enabled(monkeypatch):
    bot = make_bot()
    calls = []
    bot.write_webull_synced_pnl = lambda **kwargs: calls.append(kwargs)

    monkeypatch.setattr(bot_module, "WEBULL_PNL_LEDGER_ENABLED", False)
    bot._run_webull_pnl_startup("2026-08-27")
    assert calls == []

    monkeypatch.setattr(bot_module, "WEBULL_PNL_LEDGER_ENABLED", True)
    bot._run_webull_pnl_startup("2026-08-27")
    assert calls == [{"date_str": "2026-08-27", "final_mark": False}]


def test_startup_exception_is_sanitized_and_does_not_escape(monkeypatch, capsys):
    bot = make_bot()
    monkeypatch.setattr(bot_module, "WEBULL_PNL_LEDGER_ENABLED", True)
    bot.write_webull_synced_pnl = lambda **kwargs: (_ for _ in ()).throw(
        RuntimeError("approvalToken=secret")
    )

    bot._run_webull_pnl_startup("2026-08-27")

    output = capsys.readouterr().out
    assert "approvalToken" not in output
    assert "secret" not in output
    assert "read-only Webull P&L startup" in output


def test_factory_graph_has_no_order_mutation_methods(monkeypatch, tmp_path):
    class ReadOnlyReader:
        def get_snapshot(self, **kwargs):
            raise AssertionError("not called")

    monkeypatch.setattr(bot_module, "WebullPnlBrokerReader", ReadOnlyReader)
    monkeypatch.setattr(bot_module, "WEBULL_PNL_LEDGER_FILE", tmp_path / "pnl.json")
    monkeypatch.setattr(bot_module, "WEBULL_PNL_HISTORY_START_DATE", "2026-08-01")
    graph = object.__new__(TradingBot)._build_webull_pnl_reconciler()

    forbidden = {
        "place_order", "submit_order", "replace_order",
        "cancel_order", "close_order",
    }
    for component in (graph, graph.broker_reader, graph.store):
        assert not any(
            name in forbidden and callable(getattr(component, name, None))
            for name in dir(component)
        )


def test_broker_risk_gate_receives_the_pnl_reconciler(monkeypatch):
    bot = object.__new__(TradingBot)
    reconciler = object()
    constructed = []

    class CapturingGate:
        def __init__(self, *, reconciler):
            constructed.append(reconciler)

    bot._build_webull_pnl_reconciler = lambda: reconciler
    monkeypatch.setattr(
        bot_module,
        "WebullBrokerDailyLossGate",
        CapturingGate,
        raising=False,
    )

    bot._build_webull_broker_risk_gate()

    assert constructed == [reconciler]


def test_hard_safety_constants_remain_literal():
    assert config.WEBULL_ORDER_SUBMISSION_ENABLED is False
    assert config.WEBULL_TRADING_KILL_SWITCH is True
