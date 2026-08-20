import sys

import main as main_module


def test_cross_provider_scanner_research_mode_is_retired(
    monkeypatch,
    capsys,
):
    class FakeBot:
        pass

    monkeypatch.setattr(
        main_module,
        "TradingBot",
        FakeBot,
    )
    monkeypatch.setattr(
        main_module,
        "setup_logging",
        lambda: "logs/test.log",
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "main.py",
            "scanner-research",
            "2026-08-01",
            "2026-08-20",
        ],
    )

    assert (
        "scanner-research"
        not in main_module.AVAILABLE_MODES
    )
    assert main_module.main() == 2
    assert (
        "Unknown mode"
        in capsys.readouterr().out
    )
