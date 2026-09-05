import csv
from datetime import date, datetime, timedelta, timezone

import pytest

from trading_bot.signal_quality_dataset import (
    DATASET_SCHEMA_VERSION,
    build_signal_quality_examples,
    find_covering_realized_master,
    load_signal_quality_dataset,
    write_signal_quality_dataset,
)


def master_row(
    *,
    trading_date: str = "2026-08-14",
    symbol: str = "TEST",
    evaluation_status: str = "OK",
    signal: str = "INVEST",
    clean: str = "YES",
    return_pct="-2.5",
    outcome: str = "STOP",
    v2_rank="2",
    v2_score="12.5",
) -> dict[str, str]:
    return {
        "date": trading_date,
        "symbol": symbol,
        "evaluation_status": evaluation_status,
        "atr_14": "1.0",
        "opening_open": "10.5",
        "opening_high": "11.5",
        "opening_low": "10.0",
        "opening_close": "10.2",
        "post_opening_outcome_clean": clean,
        "manipulation_signal": signal,
        "manipulation_outcome": outcome,
        "manipulation_return_pct": str(return_pct),
        "v2_rank": str(v2_rank),
        "v2_score": str(v2_score),
        "quick_flip_signal": "INVEST",
        "quick_flip_return_pct": "999.0",
    }


def timestamp(day: date, hour: int) -> str:
    return datetime(
        day.year,
        day.month,
        day.day,
        hour,
        tzinfo=timezone.utc,
    ).isoformat()


def histories(
    *,
    symbol: str = "TEST",
    trading_day: date = date(2026, 8, 14),
    prior_volume: float = 50_000.0,
) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    opening = []
    daily = []
    for days_before in range(20, 0, -1):
        day = trading_day - timedelta(days=days_before)
        opening.append(
            {
                "t": timestamp(day, 13),
                "o": 10.0,
                "h": 10.5,
                "l": 9.5,
                "c": 10.0,
                "v": prior_volume,
            }
        )
        daily.append(
            {
                "t": timestamp(day, 20),
                "o": 10.0,
                "h": 10.0,
                "l": 10.0,
                "c": 10.0,
                "v": 1_000_000,
            }
        )
    opening.append(
        {
            "t": timestamp(trading_day, 13),
            "o": 10.5,
            "h": 11.5,
            "l": 10.0,
            "c": 10.2,
            "v": 100_000,
        }
    )
    return {symbol: opening}, {symbol: daily}


def merge_histories(*items):
    merged_opening = {}
    merged_daily = {}
    for opening, daily in items:
        merged_opening.update(opening)
        merged_daily.update(daily)
    return merged_opening, merged_daily


def test_builds_only_eligible_current_manipulation_examples() -> None:
    rows = [
        master_row(),
        master_row(symbol="NOINV", signal="NO INVEST"),
        master_row(symbol="INCOMP", evaluation_status="INCOMPLETE"),
        master_row(symbol="UNCLEAN", clean="NO"),
        master_row(symbol="BADLABEL", return_pct=""),
    ]
    opening, daily = histories()

    examples = build_signal_quality_examples(
        master_rows=rows,
        opening_history=opening,
        daily_history=daily,
    )

    assert [(row.trading_date, row.symbol) for row in examples] == [
        ("2026-08-14", "TEST"),
    ]
    assert examples[0].realized_return_pct == pytest.approx(-2.5)
    assert examples[0].outcome == "STOP"
    assert (
        examples[0].features.relative_opening_volume_20
        == pytest.approx(2.0)
    )


def test_retains_numeric_not_filled_zero_and_ignores_legacy_fields() -> None:
    opening, daily = histories()
    row = master_row(return_pct="0", outcome="NOT_FILLED")
    row["quick_flip_return_pct"] = "not-a-number"
    row["quick_flip_signal"] = "NO INVEST"

    examples = build_signal_quality_examples(
        master_rows=[row],
        opening_history=opening,
        daily_history=daily,
    )

    assert len(examples) == 1
    assert examples[0].realized_return_pct == 0.0
    assert examples[0].outcome == "NOT_FILLED"


def test_output_order_is_deterministic() -> None:
    first = master_row(symbol="AAA", v2_rank="1")
    second = master_row(symbol="BBB", v2_rank="2")
    a_history = histories(symbol="AAA")
    b_history = histories(symbol="BBB")
    opening, daily = merge_histories(b_history, a_history)

    examples = build_signal_quality_examples(
        master_rows=[second, first],
        opening_history=opening,
        daily_history=daily,
    )

    assert [example.symbol for example in examples] == ["AAA", "BBB"]


def test_derives_v2_percentiles_and_missing_permanent_context() -> None:
    rows = [
        master_row(symbol="AAA", v2_rank="1", v2_score="30"),
        master_row(symbol="BBB", v2_rank="2", v2_score="20"),
        master_row(symbol="CCC", v2_rank="3", v2_score="10"),
        master_row(symbol="PERM", v2_rank="", v2_score=""),
    ]
    opening, daily = merge_histories(
        histories(symbol="AAA"),
        histories(symbol="BBB"),
        histories(symbol="CCC"),
        histories(symbol="PERM"),
    )

    examples = build_signal_quality_examples(
        master_rows=rows,
        opening_history=opening,
        daily_history=daily,
    )
    by_symbol = {example.symbol: example for example in examples}

    assert by_symbol["AAA"].features.v2_rank_percentile == 1.0
    assert by_symbol["BBB"].features.v2_rank_percentile == 0.5
    assert by_symbol["CCC"].features.v2_rank_percentile == 0.0
    assert by_symbol["PERM"].features.v2_score is None
    assert by_symbol["PERM"].features.v2_rank_percentile is None
    assert by_symbol["PERM"].features.v2_context_missing == 1.0


def touch_master(path) -> None:
    path.write_text("date,symbol\n", encoding="utf-8")


def test_finds_narrowest_covering_realized_master(tmp_path) -> None:
    research = tmp_path / "research"
    research.mkdir()
    wide = research / "scanner_realized_master_2026-01-01_to_2026-12-31.csv"
    narrow_old = research / "scanner_realized_master_2026-08-01_to_2026-08-31.csv"
    narrow_new = research / "scanner_realized_master_2026-08-02_to_2026-09-01.csv"
    noncovering = research / "scanner_realized_master_2026-08-10_to_2026-08-20.csv"
    for path in (wide, narrow_old, narrow_new, noncovering):
        touch_master(path)

    selected = find_covering_realized_master(
        start_date="2026-08-14",
        end_date="2026-08-21",
        research_dir=research,
    )

    assert selected == narrow_new


def test_covering_master_raises_when_no_file_covers(tmp_path) -> None:
    touch_master(
        tmp_path
        / "scanner_realized_master_2026-08-15_to_2026-08-20.csv"
    )

    with pytest.raises(FileNotFoundError, match="cover"):
        find_covering_realized_master(
            start_date="2026-08-14",
            end_date="2026-08-21",
            research_dir=tmp_path,
        )


def test_csv_round_trip_preserves_example(tmp_path) -> None:
    opening, daily = histories()
    example = build_signal_quality_examples(
        master_rows=[master_row()],
        opening_history=opening,
        daily_history=daily,
    )[0]
    output = tmp_path / "dataset.csv"

    assert write_signal_quality_dataset(
        examples=[example],
        output_path=output,
    ) == output
    loaded = load_signal_quality_dataset(output)

    assert loaded == (example,)
    with output.open(newline="", encoding="utf-8") as handle:
        row = next(csv.DictReader(handle))
    assert row["schema_version"] == DATASET_SCHEMA_VERSION


def rewrite_csv(path, mutation) -> None:
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
        fieldnames = list(rows[0])
    mutation(rows, fieldnames)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


@pytest.mark.parametrize(
    ("mutation", "match"),
    [
        (
            lambda rows, names: rows[0].update(
                {"schema_version": "UNKNOWN"}
            ),
            "schema",
        ),
        (
            lambda rows, names: rows[0].update(
                {"realized_return_pct": "nan"}
            ),
            "finite",
        ),
        (
            lambda rows, names: rows.append(dict(rows[0])),
            "Duplicate",
        ),
    ],
)
def test_loader_rejects_invalid_rows(tmp_path, mutation, match) -> None:
    opening, daily = histories()
    example = build_signal_quality_examples(
        master_rows=[master_row()],
        opening_history=opening,
        daily_history=daily,
    )[0]
    output = tmp_path / "dataset.csv"
    write_signal_quality_dataset(
        examples=[example], output_path=output
    )
    rewrite_csv(output, mutation)

    with pytest.raises(ValueError, match=match):
        load_signal_quality_dataset(output)


def test_loader_rejects_missing_columns(tmp_path) -> None:
    path = tmp_path / "incomplete.csv"
    path.write_text(
        "schema_version,date,symbol\n"
        f"{DATASET_SCHEMA_VERSION},2026-08-14,TEST\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="columns"):
        load_signal_quality_dataset(path)
