import importlib.util
import sys

import main as main_module
import trading_bot.bot as bot_module
import trading_bot.config as config
import trading_bot.scanner_master_dataset as master_module
import trading_bot.scanner_outcome_research as outcome_module
import trading_bot.scanner_realized_performance as realized_module
from trading_bot.bot import TradingBot
from trading_bot.scanner_performance_summary import (
    load_master_rows,
)


def test_quick_flip_runtime_configuration_is_removed():
    assert not hasattr(config, "QUICK_FLIP_MONITOR_START")
    assert not hasattr(config, "QUICK_FLIP_MONITOR_CUTOFF")
    assert not hasattr(
        config,
        "QUICK_FLIP_MONITOR_INTERVAL_SECONDS",
    )


def test_trading_bot_constructor_has_no_quick_flip_state():
    bot = TradingBot()

    forbidden = (
        "quick_flip_monitor",
        "quick_flip_results",
        "quick_flip_status",
        "live_committed_policy_quick_flip_funded",
    )

    assert all(
        not hasattr(bot, name)
        for name in forbidden
    )


def test_bot_module_exposes_no_quick_flip_runtime_types():
    assert not hasattr(bot_module, "QuickFlipMonitor")
    assert not hasattr(bot_module, "QuickFlipCandle")
    assert not hasattr(bot_module, "reconcile_minute_bars")


def test_trading_bot_exposes_no_quick_flip_workflow():
    forbidden = (
        "run_quick_flip_monitor",
        "_calculate_quick_flip_strategy",
        "calculate_parallel_strategies",
        "write_new_quick_flip_results",
        "_notify_quick_flip_preview",
    )

    assert all(
        not hasattr(TradingBot, name)
        for name in forbidden
    )


def test_backfill_runs_only_manipulation(monkeypatch):
    events = []
    bot = object.__new__(TradingBot)
    bot.scanner_statistics = None
    bot.trading_sheets = object()
    bot.refresh_symbols_for_date = (
        lambda *, date_str: events.append(
            ("scanner", date_str)
        )
        or ["BBAI", "OPEN"]
    )
    bot.calculate_strategy = (
        lambda *, date_str: events.append(
            ("manipulation", date_str)
        )
    )
    bot.current_invest_symbols = (
        lambda: events.append(("invest",))
        or ["OPEN"]
    )
    bot.calculate_parallel_strategies = (
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError(
                "Retired Quick Flip calculation was called."
            )
        )
    )
    bot.build_manipulation_selling_pressure_shadows = (
        lambda *, date_str: events.append(
            ("selling-pressure", date_str)
        )
        or {"BBAI": object()}
    )
    bot.initialise_trading_sheets = (
        lambda: events.append(("sheets",))
    )
    bot.write_new_manipulation_results = (
        lambda *, date_str: events.append(
            ("write-manipulation", date_str)
        )
    )
    bot.write_manipulation_selling_pressure_research = (
        lambda *, date_str: events.append(
            ("write-selling-pressure", date_str)
        )
    )

    monkeypatch.setattr(
        "trading_bot.market_calendar.nyse_trading_dates",
        lambda start, end: [start],
    )

    result = bot.run_historical_backfill("2026-08-31")

    assert result == {
        "date": "2026-08-31",
        "selected_symbols": ["BBAI", "OPEN"],
        "manipulation": ["OPEN"],
        "selling_pressure_symbols": ["BBAI"],
    }
    assert events == [
        ("scanner", "2026-08-31"),
        ("manipulation", "2026-08-31"),
        ("invest",),
        ("selling-pressure", "2026-08-31"),
        ("sheets",),
        ("write-manipulation", "2026-08-31"),
        ("write-selling-pressure", "2026-08-31"),
    ]


def test_backfill_cli_reports_only_manipulation(
    monkeypatch,
    capsys,
    tmp_path,
):
    class FakeBot:
        def run_historical_backfill(self, *, date_str):
            return {
                "date": date_str,
                "selected_symbols": ["BBAI", "OPEN"],
                "manipulation": ["OPEN"],
                "selling_pressure_symbols": ["BBAI"],
            }

    monkeypatch.setattr(main_module, "TradingBot", FakeBot)
    monkeypatch.setattr(
        main_module,
        "setup_logging",
        lambda: tmp_path / "test.log",
    )
    monkeypatch.setattr(
        main_module,
        "nyse_trading_dates",
        lambda start, end: [start],
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["main.py", "backfill", "2026-08-31"],
    )

    assert main_module.main() == 0

    output = capsys.readouterr().out.lower()
    assert "manipulation invest: open" in output
    assert "quick flip" not in output


def test_new_master_schema_is_manipulation_only():
    columns = getattr(
        master_module,
        "MASTER_COLUMNS",
        master_module.MASTER_FIELDNAMES,
    )
    lowered = {
        name.lower()
        for name in columns
    }

    assert not any(
        name.startswith("quick_flip")
        for name in lowered
    )
    assert "manipulation_signal" in lowered
    assert "manipulation_return_pct" in lowered


def test_active_research_exposes_no_quick_flip_evaluator():
    assert not hasattr(
        realized_module,
        "filter_quick_flip_monitor_minutes",
    )
    assert not hasattr(
        outcome_module,
        "evaluate_quick_flip_realized_outcome",
    )


def test_legacy_quick_flip_columns_remain_readable(tmp_path):
    path = tmp_path / "legacy.csv"
    path.write_text(
        (
            "date,symbol,manipulation_signal,"
            "quick_flip_signal\n"
            "2026-08-14,SOXL,NO INVEST,INVEST\n"
        ),
        encoding="utf-8",
    )

    rows = load_master_rows(path)

    assert rows[0]["quick_flip_signal"] == "INVEST"


def test_quick_flip_runtime_modules_are_not_importable():
    retired = (
        "quick_flip_strategy",
        "quick_flip_monitor",
        "quick_flip_webull_preview",
        "quick_flip_webull_preview_service",
    )

    assert all(
        importlib.util.find_spec(
            f"trading_bot.{module}"
        ) is None
        for module in retired
    )
