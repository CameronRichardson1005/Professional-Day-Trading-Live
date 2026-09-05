from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import json

import pytest

from trading_bot.models import Stock
from trading_bot.scanner import StockScanner, StockStats
from trading_bot.signal_quality_dataset import SignalQualityExample
from trading_bot.signal_quality_features import SignalQualityFeatures
from trading_bot.signal_quality_live_shadow import (
    build_live_signal_quality_payload,
    find_latest_signal_quality_model_before,
    write_live_signal_quality_snapshot,
    write_signal_quality_payload_atomic,
)
from trading_bot.signal_quality_model import (
    SignalQualityModelError,
    fit_signal_quality_model,
    write_signal_quality_model_atomic,
)


def model_feature(day: int, value: float) -> SignalQualityFeatures:
    trading_date = f"2026-07-{day:02d}"
    return SignalQualityFeatures(
        trading_date=trading_date,
        symbol=f"M{day}",
        opening_range_atr=value,
        red_body_fraction=0.2,
        close_location=0.1,
        upper_wick_fraction=0.6,
        lower_wick_fraction=0.1,
        atr_price_fraction=0.1,
        log_opening_dollar_volume=10.0,
        relative_opening_volume_20=1.0,
        v2_score=10.0,
        v2_rank_percentile=0.5,
        prior_close_trend_20=0.0,
        relative_opening_volume_missing=0.0,
        v2_context_missing=0.0,
        prior_close_trend_20_missing=0.0,
    )


def fitted_model():
    examples = tuple(
        SignalQualityExample(
            trading_date=f"2026-07-{index:02d}",
            symbol=f"M{index}",
            features=model_feature(index, value),
            realized_return_pct=value,
            outcome="TARGET" if value > 0 else "STOP",
        )
        for index, value in enumerate(
            (-2.0, -1.0, 0.0, 1.0, 2.0), start=1
        )
    )
    return fit_signal_quality_model(examples)


def invest_stock(symbol: str = "AAA") -> Stock:
    stock = Stock(symbol=symbol)
    stock.signal = "INVEST"
    stock.atr = 1.0
    stock.opening_bar = {
        "t": "2026-08-14T13:30:00Z",
        "o": 10.5,
        "h": 11.5,
        "l": 10.0,
        "c": 10.2,
        "v": 100_000,
    }
    return stock


def timestamp(day: date, hour: int = 13) -> str:
    return datetime(
        day.year,
        day.month,
        day.day,
        hour,
        tzinfo=timezone.utc,
    ).isoformat()


def symbol_history(symbols=("AAA", "BBB")):
    trading_day = date(2026, 8, 14)
    opening = {}
    daily = {}
    for symbol in symbols:
        opening[symbol] = [
            {
                "t": timestamp(
                    trading_day - timedelta(days=days_before)
                ),
                "v": 50_000,
            }
            for days_before in range(20, 0, -1)
        ]
        daily[symbol] = [
            {
                "t": timestamp(
                    trading_day - timedelta(days=days_before),
                    20,
                ),
                "c": 10.0,
            }
            for days_before in range(20, 0, -1)
        ]
    return opening, daily


def valid_statistics(symbols=("AAA", "BBB")):
    return [
        StockStats(
            symbol=symbol,
            valid_bars=20,
            avg_volume=1_000_000,
            avg_price=10.0,
            avg_range=1.0,
            avg_range_pct=10.0 - index,
            latest_price=10.0,
        )
        for index, symbol in enumerate(symbols)
    ]


class FakeMarketData:
    def __init__(self, opening, daily):
        self.opening = opening
        self.daily = daily
        self.calls = []

    def get_historical_opening_15min_bars(
        self, *, symbols_csv, start_date, end_date
    ):
        self.calls.append(
            ("opening", symbols_csv, start_date, end_date)
        )
        return deepcopy(self.opening)

    def get_daily_history(self, *, symbols_csv, count):
        self.calls.append(("daily", symbols_csv, count))
        return deepcopy(self.daily)


def test_model_discovery_uses_newest_strictly_earlier_cutoff(tmp_path) -> None:
    model = fitted_model()
    models = tmp_path / "models"
    models.mkdir()
    for cutoff in ("2026-08-10", "2026-08-13", "2026-08-14", "2026-08-15"):
        write_signal_quality_model_atomic(
            model,
            models / f"model_through_{cutoff}.json",
        )
    (models / "model_latest.json").write_text("{}", encoding="utf-8")

    selected = find_latest_signal_quality_model_before(
        trading_date="2026-08-14",
        models_dir=models,
    )

    assert selected == models / "model_through_2026-08-13.json"


def test_no_invest_signals_writes_without_market_data(tmp_path) -> None:
    stock = invest_stock()
    stock.signal = "NO INVEST"
    market = FakeMarketData(*symbol_history(("AAA",)))
    output = tmp_path / "live.json"

    written, payload = write_live_signal_quality_snapshot(
        trading_date="2026-08-14",
        stocks={"AAA": stock},
        scanner_statistics=[],
        scanner=StockScanner([]),
        market_data=market,
        research_dir=tmp_path,
        output_path=output,
    )

    assert written == output
    assert payload["status"] == "NO_INVEST_SIGNALS"
    assert payload["records"] == []
    assert market.calls == []


def test_no_causal_model_writes_without_market_data(tmp_path) -> None:
    market = FakeMarketData(*symbol_history(("AAA",)))

    _, payload = write_live_signal_quality_snapshot(
        trading_date="2026-08-14",
        stocks={"AAA": invest_stock()},
        scanner_statistics=valid_statistics(("AAA",)),
        scanner=StockScanner([]),
        market_data=market,
        research_dir=tmp_path,
        output_path=tmp_path / "live.json",
    )

    assert payload["status"] == "NO_CAUSAL_MODEL"
    assert payload["records"] == []
    assert market.calls == []


def test_selected_malformed_model_is_rejected(tmp_path) -> None:
    models = tmp_path / "models"
    models.mkdir()
    (models / "model_through_2026-08-13.json").write_text(
        "{}", encoding="utf-8"
    )
    market = FakeMarketData(*symbol_history(("AAA",)))

    with pytest.raises(SignalQualityModelError):
        write_live_signal_quality_snapshot(
            trading_date="2026-08-14",
            stocks={"AAA": invest_stock()},
            scanner_statistics=valid_statistics(("AAA",)),
            scanner=StockScanner([]),
            market_data=market,
            research_dir=tmp_path,
            output_path=tmp_path / "live.json",
        )


def test_scores_valid_symbols_while_isolating_incomplete_features() -> None:
    opening, daily = symbol_history()
    daily["BBB"] = []
    stocks = {
        "AAA": invest_stock("AAA"),
        "BBB": invest_stock("BBB"),
    }

    payload = build_live_signal_quality_payload(
        trading_date="2026-08-14",
        stocks=stocks,
        scanner_statistics=valid_statistics(),
        scanner=StockScanner([]),
        opening_history=opening,
        daily_history=daily,
        model=fitted_model(),
    )
    records = {row["symbol"]: row for row in payload["records"]}

    assert records["AAA"]["status"] == "SCORED"
    assert records["BBB"]["status"] == "INCOMPLETE_FEATURES"
    assert payload["status"] == "PARTIAL"


def test_live_snapshot_uses_two_batch_reads_and_does_not_mutate(tmp_path) -> None:
    model = fitted_model()
    models = tmp_path / "models"
    write_signal_quality_model_atomic(
        model, models / "model_through_2026-07-31.json"
    )
    opening, daily = symbol_history()
    opening["AAA"].extend(
        [
            {"t": "2026-08-14T13:45:00Z", "v": 999_999_999},
            {"t": "2026-08-15T13:30:00Z", "v": 999_999_999},
        ]
    )
    daily["AAA"].append(
        {"t": "2026-08-15T20:00:00Z", "c": 999.0}
    )
    market = FakeMarketData(opening, daily)
    stocks = {
        "AAA": invest_stock("AAA"),
        "BBB": invest_stock("BBB"),
    }
    statistics = valid_statistics()
    scanner = StockScanner([])
    before = deepcopy((stocks, statistics, scanner.__dict__))

    _, payload = write_live_signal_quality_snapshot(
        trading_date="2026-08-14",
        stocks=stocks,
        scanner_statistics=statistics,
        scanner=scanner,
        market_data=market,
        research_dir=tmp_path,
        output_path=tmp_path / "live.json",
    )

    assert market.calls == [
        ("opening", "AAA,BBB", "2026-06-15", "2026-08-14"),
        ("daily", "AAA,BBB", 60),
    ]
    assert (stocks, statistics, scanner.__dict__) == before
    assert payload["shadowOnly"] is True
    assert payload["productionBehaviorChanged"] is False
    assert payload["tradingDate"] == "2026-08-14"
    assert payload["modelTrainingEndDate"] < payload["tradingDate"]
    assert [row["symbol"] for row in payload["records"]] == [
        "AAA", "BBB"
    ]
    assert {row["status"] for row in payload["records"]} == {"SCORED"}
    assert all(
        0.0 <= row["qualityScore"] <= 100.0
        for row in payload["records"]
    )
    assert payload["records"][0]["features"][
        "relative_opening_volume_20"
    ] == pytest.approx(2.0)


def test_atomic_writer_replaces_idempotently_and_preserves_on_error(tmp_path) -> None:
    output = tmp_path / "live.json"
    first = {"status": "FIRST", "records": []}
    second = {"status": "SECOND", "records": [{"symbol": "AAA"}]}

    write_signal_quality_payload_atomic(payload=first, output_path=output)
    write_signal_quality_payload_atomic(payload=second, output_path=output)

    assert json.loads(output.read_text(encoding="utf-8")) == second
    assert not output.with_suffix(".json.tmp").exists()

    with pytest.raises(TypeError):
        write_signal_quality_payload_atomic(
            payload={"invalid": {"not", "json"}},
            output_path=output,
        )
    assert json.loads(output.read_text(encoding="utf-8")) == second
    assert not output.with_suffix(".json.tmp").exists()
