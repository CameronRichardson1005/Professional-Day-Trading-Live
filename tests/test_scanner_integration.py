from datetime import datetime as RealDateTime
from types import SimpleNamespace

from trading_bot.bot import TradingBot
from trading_bot.config import CANDIDATE_TICKERS
from trading_bot.config import TICKERS
from trading_bot.scanner import StockScanner
from trading_bot.scanner import StockStats
from trading_bot.scanner import ScannerRules
from trading_bot.webull_safety import WebullAccountState


def test_bot_refreshes_symbols_from_scanner_results():
    bot = object.__new__(TradingBot)

    bot.stocks = {
        "CORE": SimpleNamespace(symbol="CORE"),
    }
    bot.symbols_csv = "CORE"
    bot.scanner = StockScanner(
        current_symbols=["CORE"],
    )

    class FakeWebull:
        def __init__(self):
            self.requested_symbols = None

        def get_scanner_statistics(
                self,
                symbols_csv,
                date_str,
        ):
            self.requested_symbols = symbols_csv

            return [
                StockStats(
                    symbol="SNAP",
                    valid_bars=30,
                    avg_volume=1_000_000,
                    avg_price=10.0,
                    avg_range=0.50,
                    avg_range_pct=5.0,
                ),
            ]

    webull = FakeWebull()
    bot.webull_strategy_market_data = webull

    selected = bot.refresh_symbols_for_date(
        "2026-07-27"
    )

    assert selected == ["CORE", "SNAP"]
    assert list(bot.stocks) == ["CORE", "SNAP"]
    assert bot.symbols_csv == "CORE,SNAP"
    assert webull.requested_symbols == ",".join(
        CANDIDATE_TICKERS
    )
    assert [
        stats.symbol
        for stats in bot.scanner_statistics
    ] == ["SNAP"]


def test_bot_scanner_does_not_request_or_select_mu():
    bot = object.__new__(TradingBot)
    bot.stocks = {
        "CORE": SimpleNamespace(symbol="CORE"),
    }
    bot.symbols_csv = "CORE"
    bot.scanner = StockScanner(
        current_symbols=["CORE"],
    )

    class CandidateEchoWebull:
        def __init__(self):
            self.requested_symbols = []

        def get_scanner_statistics(
                self,
                symbols_csv,
                date_str,
        ):
            self.requested_symbols = symbols_csv.split(",")
            return [
                StockStats(
                    symbol=symbol,
                    valid_bars=30,
                    avg_volume=1_000_000,
                    avg_price=10.0,
                    avg_range=0.50,
                    avg_range_pct=5.0,
                )
                for symbol in self.requested_symbols
            ]

    webull = CandidateEchoWebull()
    bot.webull_strategy_market_data = webull

    selected = bot.refresh_symbols_for_date(
        "2026-09-04"
    )

    assert "MU" not in webull.requested_symbols
    assert "MU" not in selected


def test_live_scanner_promotes_next_candidate_when_one_share_exceeds_safe_cash():
    bot = object.__new__(TradingBot)
    bot.scanner = StockScanner(
        current_symbols=["CORE"],
        rules=ScannerRules(candidate_limit=2),
    )

    class FixedSnapshotClient:
        def get_account_state(self):
            return WebullAccountState(
                account_type="CASH",
                available_cash=100.0,
                buying_power=100.0,
                position_exposure=25.0,
                open_buy_order_exposure=0.0,
            )

    bot.webull_account_snapshot_client_factory = (
        FixedSnapshotClient
    )

    bot._configure_live_scanner_affordability()

    statistics = [
        StockStats(
            symbol="EXPENSIVE",
            valid_bars=30,
            avg_volume=5_000_000,
            avg_price=80.0,
            avg_range=8.0,
            avg_range_pct=10.0,
            latest_price=95.0,
        ),
        StockStats(
            symbol="FIRST",
            valid_bars=30,
            avg_volume=2_000_000,
            avg_price=20.0,
            avg_range=1.6,
            avg_range_pct=8.0,
            latest_price=22.0,
        ),
        StockStats(
            symbol="SECOND",
            valid_bars=30,
            avg_volume=1_500_000,
            avg_price=15.0,
            avg_range=1.05,
            avg_range_pct=7.0,
            latest_price=16.0,
        ),
    ]

    assert bot.scanner.select_symbols(statistics) == [
        "CORE",
        "FIRST",
        "SECOND",
    ]


def test_live_scanner_keeps_normal_ranking_when_account_snapshot_fails():
    bot = object.__new__(TradingBot)
    bot.scanner = StockScanner(
        current_symbols=[],
        rules=ScannerRules(candidate_limit=1),
        maximum_affordable_price=1.0,
    )

    class FailingSnapshotClient:
        def get_account_state(self):
            raise RuntimeError(
                "CONTROLLED SNAPSHOT FAILURE"
            )

    bot.webull_account_snapshot_client_factory = (
        FailingSnapshotClient
    )

    bot._configure_live_scanner_affordability()

    selected = bot.scanner.select_symbols([
        StockStats(
            symbol="EXPENSIVE",
            valid_bars=30,
            avg_volume=5_000_000,
            avg_price=80.0,
            avg_range=8.0,
            avg_range_pct=10.0,
            latest_price=95.0,
        ),
    ])

    assert selected == ["EXPENSIVE"]


def test_all_scanner_sources_failure_uses_current_symbols():
    bot = object.__new__(TradingBot)

    original_stock = SimpleNamespace(
        symbol="CORE",
    )

    bot.stocks = {
        "CORE": original_stock,
        "OLD": SimpleNamespace(
            symbol="OLD"
        ),
    }

    bot.symbols_csv = "CORE,OLD"

    bot.scanner = StockScanner(
        current_symbols=["CORE"],
    )

    class FailingWebull:
        def get_scanner_statistics(
                self,
                **kwargs,
        ):
            raise RuntimeError(
                "CONTROLLED WEBULL FAILURE"
            )

    bot.webull_strategy_market_data = (
        FailingWebull()
    )

    selected = (
        bot.refresh_symbols_for_date(
            "2026-07-27"
        )
    )

    assert selected == ["CORE"]

    assert (
        bot.stocks["CORE"]
        is original_stock
    )

    assert list(
        bot.stocks
    ) == ["CORE"]

    assert bot.symbols_csv == "CORE"

    assert (
        bot.scanner_data_source
        is None
    )

def test_candidate_configuration_is_distinct():
    assert len(CANDIDATE_TICKERS) == len(
        set(CANDIDATE_TICKERS)
    )
    assert set(TICKERS).isdisjoint(
        CANDIDATE_TICKERS
    )


def test_scanner_universe_has_controlled_size():
    universe = list(TICKERS) + list(CANDIDATE_TICKERS)

    assert 20 <= len(universe) <= 30
    assert len(universe) == len(set(universe))
    assert len(TICKERS) == 6
    assert len(CANDIDATE_TICKERS) == 18
    assert "IONQ" in CANDIDATE_TICKERS


def test_default_scanner_never_selects_more_than_nine():
    statistics = [
        StockStats(
            symbol=symbol,
            valid_bars=30,
            avg_volume=2_000_000 - index,
            avg_price=10.0,
            avg_range=0.75,
            avg_range_pct=7.5,
        )
        for index, symbol in enumerate(CANDIDATE_TICKERS)
    ]

    scanner = StockScanner(
        current_symbols=TICKERS,
    )

    selected = scanner.select_symbols(statistics)

    assert selected[:len(TICKERS)] == TICKERS
    assert len(selected) == 9
    assert len(
        set(selected) & set(CANDIDATE_TICKERS)
    ) == 3
