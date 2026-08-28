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


def make_bot():
    bot = object.__new__(TradingBot)
    bot.trading_sheets = FakeSheets()
    bot.initialise_trading_sheets = lambda: None
    return bot


def result(*, verified=True, daily=True):
    snapshot = SimpleNamespace(date="2026-08-27") if daily else None
    state = SimpleNamespace(generation=4, trades=("trade",))
    return WebullPnlReconciliationResult(
        verified=verified,
        outcome="VERIFIED" if verified else "REVIEW_REQUIRED",
        state=state,
        daily_snapshot=snapshot,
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
        "positions", "daily", "status",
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


def test_failed_reconciliation_writes_status_only():
    bot = make_bot()
    bot.write_webull_synced_pnl(
        date_str="2026-08-27",
        final_mark=True,
        reconciler=FakeReconciler(result(verified=False, daily=False)),
    )
    assert [name for name, _ in bot.trading_sheets.calls] == ["status"]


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


def test_hard_safety_constants_remain_literal():
    assert config.WEBULL_ORDER_SUBMISSION_ENABLED is False
    assert config.WEBULL_TRADING_KILL_SWITCH is True
