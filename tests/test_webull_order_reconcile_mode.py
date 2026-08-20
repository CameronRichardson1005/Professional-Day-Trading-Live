from types import SimpleNamespace
import sys

import main as main_module
import trading_bot.bot as bot_module
from trading_bot.bot import TradingBot


CLIENT_ORDER_ID = "ctd11111111111111111111111111111"


def result(**overrides):
    values = {
        "client_order_id": CLIENT_ORDER_ID,
        "symbol": "OPEN",
        "previous_state": "SUBMITTED",
        "current_state": "FILLED",
        "outcome": "RECONCILED",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def install_main(monkeypatch, argv, returned_results):
    calls = []

    class FakeBot:
        def reconcile_webull_orders(self, client_order_id=None):
            calls.append(client_order_id)
            return returned_results

    monkeypatch.setattr(main_module, "TradingBot", FakeBot)
    monkeypatch.setattr(main_module, "setup_logging", lambda: "/tmp/test.log")
    monkeypatch.setattr(sys, "argv", argv)
    return calls


def test_reconciliation_mode_is_available():
    assert "webull-order-reconcile" in main_module.AVAILABLE_MODES


def test_main_routes_single_tracked_order_reconciliation(monkeypatch, capsys):
    calls = install_main(
        monkeypatch,
        ["main.py", "webull-order-reconcile", CLIENT_ORDER_ID],
        [result()],
    )

    assert main_module.main() == 0
    assert calls == [CLIENT_ORDER_ID]
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"{CLIENT_ORDER_ID} OPEN SUBMITTED -> FILLED RECONCILED"
    )


def test_main_routes_batch_reconciliation_without_an_id(monkeypatch, capsys):
    calls = install_main(
        monkeypatch,
        ["main.py", "webull-order-reconcile"],
        [
            result(current_state="PARTIAL_FILLED"),
            result(
                client_order_id="ctd22222222222222222222222222222",
                symbol="SOFI",
                previous_state="PARTIAL_FILLED",
            ),
        ],
    )

    assert main_module.main() == 0
    assert calls == [None]
    assert capsys.readouterr().out.splitlines()[-2:] == [
        f"{CLIENT_ORDER_ID} OPEN SUBMITTED -> PARTIAL_FILLED RECONCILED",
        "ctd22222222222222222222222222222 SOFI "
        "PARTIAL_FILLED -> FILLED RECONCILED",
    ]


def test_main_returns_success_for_an_empty_batch(monkeypatch, capsys):
    calls = install_main(
        monkeypatch,
        ["main.py", "webull-order-reconcile"],
        [],
    )

    assert main_module.main() == 0
    assert calls == [None]
    assert capsys.readouterr().out == "Log file: /tmp/test.log\n"


def test_main_returns_manual_review_exit_code(monkeypatch, capsys):
    calls = install_main(
        monkeypatch,
        ["main.py", "webull-order-reconcile"],
        [
            result(
                current_state="SUBMITTED",
                outcome="MANUAL_REVIEW_REQUIRED",
            )
        ],
    )

    assert main_module.main() == 1
    assert calls == [None]
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"{CLIENT_ORDER_ID} OPEN SUBMITTED -> SUBMITTED "
        "MANUAL_REVIEW_REQUIRED"
    )


def test_diagnostic_output_excludes_sensitive_values(monkeypatch, capsys):
    install_main(
        monkeypatch,
        ["main.py", "webull-order-reconcile"],
        [
            result(
                current_state="SUBMITTED",
                outcome="MANUAL_REVIEW_REQUIRED",
            )
        ],
    )

    assert main_module.main() == 1
    output = capsys.readouterr().out
    assert "account-1" not in output
    assert "WEBULL_APP_SECRET" not in output
    assert "raw broker response" not in output


def test_diagnostic_failure_does_not_echo_exception_details(monkeypatch, capsys):
    class FakeBot:
        def reconcile_webull_orders(self, client_order_id=None):
            raise RuntimeError("account-1 WEBULL_APP_SECRET raw broker response")

    monkeypatch.setattr(main_module, "TradingBot", FakeBot)
    monkeypatch.setattr(main_module, "setup_logging", lambda: "/tmp/test.log")
    monkeypatch.setattr(sys, "argv", ["main.py", "webull-order-reconcile"])

    assert main_module.main() == 1
    output = capsys.readouterr().out
    assert "account-1" not in output
    assert "WEBULL_APP_SECRET" not in output
    assert "raw broker response" not in output


def test_main_rejects_more_than_one_client_order_id(monkeypatch, capsys):
    calls = install_main(
        monkeypatch,
        ["main.py", "webull-order-reconcile", CLIENT_ORDER_ID, "extra"],
        [],
    )

    assert main_module.main() == 2
    assert calls == []
    assert capsys.readouterr().out.splitlines()[-1] == (
        "Usage: python main.py webull-order-reconcile [CLIENT_ORDER_ID]"
    )


def test_empty_batch_does_not_construct_webull_status_client(monkeypatch):
    events = []

    class EmptyStore:
        def __init__(self):
            events.append("store")

        def reconcilable(self):
            events.append("reconcilable")
            return []

    class UnexpectedStatusClient:
        def __init__(self):
            raise AssertionError("Empty reconciliation must remain local.")

    monkeypatch.setattr(bot_module, "WebullLiveOrderStore", EmptyStore, raising=False)
    monkeypatch.setattr(
        bot_module,
        "WebullOrderStatusClient",
        UnexpectedStatusClient,
        raising=False,
    )

    bot = object.__new__(TradingBot)

    assert bot.reconcile_webull_orders() == []
    assert events == ["store", "reconcilable"]


def test_single_order_constructs_read_only_dependencies_inside_method(monkeypatch):
    events = []

    class FakeStore:
        def __init__(self):
            events.append("store")

    class FakeStatusClient:
        def __init__(self):
            events.append("status-client")

    class FakeReconciler:
        def __init__(self, *, store, status_client):
            events.append((store.__class__.__name__, status_client.__class__.__name__))

        def reconcile_one(self, client_order_id):
            events.append(client_order_id)
            return result()

    monkeypatch.setattr(bot_module, "WebullLiveOrderStore", FakeStore, raising=False)
    monkeypatch.setattr(
        bot_module,
        "WebullOrderStatusClient",
        FakeStatusClient,
        raising=False,
    )
    monkeypatch.setattr(
        bot_module,
        "WebullOrderReconciler",
        FakeReconciler,
        raising=False,
    )

    bot = object.__new__(TradingBot)

    assert bot.reconcile_webull_orders(CLIENT_ORDER_ID) == [result()]
    assert events == [
        "store",
        "status-client",
        ("FakeStore", "FakeStatusClient"),
        CLIENT_ORDER_ID,
    ]
