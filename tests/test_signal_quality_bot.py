from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import sys

import main as main_module
from trading_bot.bot import TradingBot
from trading_bot.models import Stock


def bare_bot():
    bot = object.__new__(TradingBot)
    stock = Stock(symbol="AAA")
    stock.signal = "INVEST"
    stock.webull_preview = {"quantity": 1}
    bot.stocks = {"AAA": stock}
    bot.scanner_statistics = [{"symbol": "AAA"}]
    bot.scanner = SimpleNamespace(maximum_affordable_price=20.0)
    return bot


def test_safe_wrapper_reports_success_without_mutating_state(capsys) -> None:
    bot = bare_bot()
    before = deepcopy(
        (
            bot.stocks,
            bot.scanner_statistics,
            bot.scanner.maximum_affordable_price,
            bot.stocks["AAA"].webull_preview,
        )
    )
    calls = []
    bot.write_signal_quality_live_shadow = lambda date_str: (
        calls.append(date_str)
        or (Path("runtime/test.json"), {"status": "SCORED"})
    )

    bot._run_signal_quality_shadow_safely("2026-08-14")

    assert calls == ["2026-08-14"]
    assert "Production behavior changed: NO" in capsys.readouterr().out
    assert (
        bot.stocks,
        bot.scanner_statistics,
        bot.scanner.maximum_affordable_price,
        bot.stocks["AAA"].webull_preview,
    ) == before


def test_safe_wrapper_catches_failure_without_mutating_state(capsys) -> None:
    bot = bare_bot()
    before = deepcopy(
        (
            bot.stocks,
            bot.scanner_statistics,
            bot.scanner.maximum_affordable_price,
            bot.stocks["AAA"].webull_preview,
        )
    )

    def fail(date_str):
        raise RuntimeError("isolated")

    bot.write_signal_quality_live_shadow = fail
    bot._run_signal_quality_shadow_safely("2026-08-14")

    assert "Signal Quality shadow failed" in capsys.readouterr().out
    assert (
        bot.stocks,
        bot.scanner_statistics,
        bot.scanner.maximum_affordable_price,
        bot.stocks["AAA"].webull_preview,
    ) == before


def install_main(monkeypatch, argv, result=None):
    calls = []

    class FakeBot:
        def run_signal_quality_backfill(self, start, end):
            calls.append((start, end))
            return result or {
                "dataset_path": "/tmp/dataset.csv",
                "walk_forward_path": "/tmp/walk.csv",
                "summary_path": "/tmp/summary.json",
                "model_path": "/tmp/model.json",
                "dataset_rows": 10,
                "scored_rows": 4,
                "unscored_rows": 6,
            }

        def initialise_sheets(self, *args, **kwargs):
            raise AssertionError("Signal Quality CLI must not use Sheets")

        def submit_webull_live_order(self, *args, **kwargs):
            raise AssertionError("Signal Quality CLI must not submit orders")

    monkeypatch.setattr(main_module, "TradingBot", FakeBot)
    monkeypatch.setattr(main_module, "setup_logging", lambda: "/tmp/test.log")
    monkeypatch.setattr(sys, "argv", argv)
    return calls


def test_signal_quality_cli_mode_is_available() -> None:
    assert "signal-quality-backfill" in main_module.AVAILABLE_MODES


def test_signal_quality_cli_rejects_wrong_argument_count(
    monkeypatch, capsys
) -> None:
    calls = install_main(
        monkeypatch, ["main.py", "signal-quality-backfill"]
    )

    assert main_module.main() == 2
    assert calls == []
    assert (
        "Usage: python main.py signal-quality-backfill START_DATE END_DATE"
        in capsys.readouterr().out
    )


def test_signal_quality_cli_rejects_invalid_or_reversed_dates(
    monkeypatch,
) -> None:
    calls = install_main(
        monkeypatch,
        ["main.py", "signal-quality-backfill", "bad", "2026-08-04"],
    )
    assert main_module.main() == 2
    assert calls == []

    calls = install_main(
        monkeypatch,
        [
            "main.py", "signal-quality-backfill",
            "2026-08-05", "2026-08-04",
        ],
    )
    assert main_module.main() == 2
    assert calls == []


def test_signal_quality_cli_delegates_only_local_research(
    monkeypatch, capsys
) -> None:
    calls = install_main(
        monkeypatch,
        [
            "main.py", "signal-quality-backfill",
            "2026-08-01", "2026-08-04",
        ],
    )

    assert main_module.main() == 0
    assert calls == [("2026-08-01", "2026-08-04")]
    output = capsys.readouterr().out
    assert "SHADOW RESEARCH ONLY" in output
    assert "NO PRODUCTION TRADING BEHAVIOR CHANGED" in output
    assert "/tmp/model.json" in output
