import csv
from datetime import date, datetime, timedelta, timezone

import pytest

from trading_bot.signal_quality_backfill import (
    SignalQualityBackfillError,
    run_signal_quality_backfill,
)
from trading_bot.signal_quality_walk_forward import WalkForwardConfig


def timestamp(day: date, hour: int) -> str:
    return datetime(
        day.year,
        day.month,
        day.day,
        hour,
        tzinfo=timezone.utc,
    ).isoformat()


def write_master(path, *, days=4, symbols=("AAA", "BBB")) -> None:
    fieldnames = [
        "date", "symbol", "evaluation_status", "atr_14",
        "opening_open", "opening_high", "opening_low", "opening_close",
        "post_opening_outcome_clean", "manipulation_signal",
        "manipulation_outcome", "manipulation_return_pct",
        "v2_rank", "v2_score",
    ]
    rows = []
    for day in range(1, days + 1):
        for rank, symbol in enumerate(symbols, start=1):
            value = day + rank - 3
            rows.append(
                {
                    "date": f"2026-08-{day:02d}",
                    "symbol": symbol,
                    "evaluation_status": "OK",
                    "atr_14": "1.0",
                    "opening_open": "10.5",
                    "opening_high": "11.5",
                    "opening_low": "10.0",
                    "opening_close": "10.2",
                    "post_opening_outcome_clean": "YES",
                    "manipulation_signal": "INVEST",
                    "manipulation_outcome": (
                        "TARGET" if value > 0 else "STOP"
                    ),
                    "manipulation_return_pct": str(value),
                    "v2_rank": str(rank),
                    "v2_score": str(30 - rank),
                }
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def histories(symbols=("AAA", "BBB")):
    opening = {}
    daily = {}
    start = date(2026, 7, 10)
    end = date(2026, 8, 4)
    for symbol in symbols:
        opening[symbol] = []
        daily[symbol] = []
        current = start
        while current <= end:
            opening[symbol].append(
                {
                    "t": timestamp(current, 13),
                    "o": 10.5,
                    "h": 11.5,
                    "l": 10.0,
                    "c": 10.2,
                    "v": 100_000 if current.month == 8 else 50_000,
                }
            )
            daily[symbol].append(
                {
                    "t": timestamp(current, 20),
                    "c": 10.0,
                }
            )
            current += timedelta(days=1)
    return opening, daily


class FakeMarketData:
    def __init__(self, *, fail=False):
        self.opening, self.daily = histories()
        self.calls = []
        self.fail = fail

    def get_historical_opening_15min_bars(
        self, *, symbols_csv, start_date, end_date
    ):
        self.calls.append(
            ("opening", symbols_csv, start_date, end_date)
        )
        if self.fail:
            raise RuntimeError("Webull unavailable")
        return self.opening

    def get_daily_history(self, *, symbols_csv, count):
        self.calls.append(("daily", symbols_csv, count))
        return self.daily


def config(**overrides):
    values = {
        "minimum_sessions": 2,
        "minimum_observations": 4,
        "maximum_sessions": 252,
        "bootstrap_samples": 20,
        "bootstrap_seed": 9,
    }
    values.update(overrides)
    return WalkForwardConfig(**values)


def test_backfill_builds_all_local_artifacts_with_two_batch_reads(tmp_path) -> None:
    master = tmp_path / (
        "scanner_realized_master_2026-08-01_to_2026-08-04.csv"
    )
    write_master(master)
    market = FakeMarketData()

    result = run_signal_quality_backfill(
        start_date="2026-08-01",
        end_date="2026-08-04",
        market_data=market,
        research_dir=tmp_path,
        walk_forward_config=config(),
    )

    assert market.calls == [
        ("opening", "AAA,BBB", "2026-06-02", "2026-08-04"),
        ("daily", "AAA,BBB", 400),
    ]
    assert result.source_master_path == master
    assert result.dataset_rows == 8
    assert result.scored_rows == 4
    assert result.unscored_rows == 4
    assert result.dataset_path == tmp_path / (
        "signal_quality/datasets/"
        "signal_quality_2026-08-01_to_2026-08-04.csv"
    )
    assert result.walk_forward_path.exists()
    assert result.summary_path.exists()
    assert result.model_path.exists()
    assert all(
        tmp_path in path.parents
        for path in (
            result.dataset_path,
            result.walk_forward_path,
            result.summary_path,
            result.model_path,
        )
    )


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("bad-date", "2026-08-04"),
        ("2026-08-05", "2026-08-04"),
    ],
)
def test_backfill_validates_date_range(tmp_path, start, end) -> None:
    with pytest.raises((ValueError, SignalQualityBackfillError)):
        run_signal_quality_backfill(
            start_date=start,
            end_date=end,
            market_data=FakeMarketData(),
            research_dir=tmp_path,
            walk_forward_config=config(),
        )


def test_backfill_requires_covering_master(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        run_signal_quality_backfill(
            start_date="2026-08-01",
            end_date="2026-08-04",
            market_data=FakeMarketData(),
            research_dir=tmp_path,
            walk_forward_config=config(),
        )


def test_backfill_failure_leaves_no_final_artifacts(tmp_path) -> None:
    master = tmp_path / (
        "scanner_realized_master_2026-08-01_to_2026-08-04.csv"
    )
    write_master(master)

    with pytest.raises(RuntimeError, match="Webull"):
        run_signal_quality_backfill(
            start_date="2026-08-01",
            end_date="2026-08-04",
            market_data=FakeMarketData(fail=True),
            research_dir=tmp_path,
            walk_forward_config=config(),
        )
    assert not (tmp_path / "signal_quality").exists()


def test_backfill_requires_latest_model_before_writing(tmp_path) -> None:
    master = tmp_path / (
        "scanner_realized_master_2026-08-01_to_2026-08-04.csv"
    )
    write_master(master)

    with pytest.raises(SignalQualityBackfillError, match="model"):
        run_signal_quality_backfill(
            start_date="2026-08-01",
            end_date="2026-08-04",
            market_data=FakeMarketData(),
            research_dir=tmp_path,
            walk_forward_config=config(
                minimum_sessions=5,
                minimum_observations=10,
            ),
        )
    assert not (tmp_path / "signal_quality").exists()
