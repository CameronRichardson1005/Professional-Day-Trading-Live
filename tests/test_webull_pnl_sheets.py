import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

from trading_bot.sheets_client import SheetsClient
from trading_bot.webull_pnl_ledger import (
    WebullDailyPnlSnapshot,
    WebullPnlTrade,
)


def make_client():
    client = object.__new__(SheetsClient)
    calls = []
    client.get_or_create_worksheet = lambda **kwargs: SimpleNamespace(
        title=kwargs["title"]
    )
    client._replace_date_rows = lambda **kwargs: calls.append(kwargs)
    client.format_worksheet = lambda worksheet: None
    return client, calls


def sample_trade(**changes):
    values = dict(
        trade_key="trade-1",
        symbol="OPEN",
        status="OPEN",
        opened_at=datetime(2026, 8, 26, 14, 0, tzinfo=UTC),
        closed_at=None,
        initial_quantity=10,
        remaining_quantity=10,
        buy_price=10,
        last_sell_price=None,
        market_price=10.25,
        gross_realized_pnl=0,
        gross_unrealized_pnl=2.5,
        strategy_name="MANIPULATION_OPENING_15M",
        fibonacci_target=10.5,
        stop_price=9.75,
        preview_match_status="MATCHED",
    )
    values.update(changes)
    return WebullPnlTrade(**values)


def sample_snapshot():
    return WebullDailyPnlSnapshot(
        date="2026-08-27",
        version=2,
        generation=4,
        supersedes_generation=3,
        audit_reason="BROKER_HISTORY_CORRECTION",
        verified_at=datetime(2026, 8, 27, 20, 5, tzinfo=UTC),
        closed_trades=1,
        open_trades=1,
        partial_trades=0,
        review_trades=0,
        gross_profit=5,
        gross_loss=0,
        gross_realized_pnl=5,
        gross_unrealized_pnl=2.5,
        gross_marked_pnl=7.5,
    )


def test_position_projection_emits_complete_literal_row():
    client, calls = make_client()
    trade = sample_trade()

    client.write_webull_pnl_positions(
        date_str="2026-08-27",
        trades=(trade,),
    )

    call = calls[0]
    assert call["sheet_name"] == "Webull Position P&L"
    assert call["replacement_rows"][0] == [
        "2026-08-27",
        trade.trade_key,
        "OPEN",
        "OPEN",
        "2026-08-26 10:00:00",
        "",
        10.0,
        10.0,
        10.0,
        "",
        10.25,
        0.0,
        2.5,
        2.5,
        "MANIPULATION_OPENING_15M",
        10.5,
        9.75,
        "MATCHED",
        "READ-ONLY WEBULL",
    ]


def test_daily_and_status_projection_emit_audited_rows():
    client, calls = make_client()
    snapshot = sample_snapshot()

    client.write_webull_pnl_daily_snapshot(snapshot)
    client.write_webull_pnl_reconciliation_status(
        date_str="2026-08-27",
        checked_at=datetime(2026, 8, 27, 20, 6, tzinfo=UTC),
        outcome="REVIEW_REQUIRED",
        diagnostic_code="BROKER_HISTORY_INCOMPLETE",
        last_verified_generation=4,
    )

    daily, status = calls
    assert daily["sheet_name"] == "Webull Daily P&L"
    assert daily["replacement_rows"] == [[
        "2026-08-27", 2, 4, 3, 1, 1, 0, 0,
        5.0, 0.0, 5.0, 2.5, 7.5,
        "2026-08-27 16:05:00",
        "BROKER_HISTORY_CORRECTION",
        "VERIFIED",
        "READ-ONLY WEBULL",
    ]]
    assert status["sheet_name"] == "Webull P&L Status"
    assert status["replacement_rows"] == [[
        "2026-08-27",
        "2026-08-27 16:06:00",
        "REVIEW_REQUIRED",
        "BROKER_HISTORY_INCOMPLETE",
        4,
        "READ-ONLY WEBULL",
    ]]


def test_daily_snapshot_batch_rewrites_all_dates_once():
    client = object.__new__(SheetsClient)
    worksheet = SimpleNamespace(title="Webull Daily P&L")
    client.get_or_create_worksheet = lambda **kwargs: worksheet
    calls = []
    client._replace_dates_rows = lambda **kwargs: calls.append(kwargs)
    client.format_worksheet = lambda value: calls.append({"formatted": value})
    first = replace(
        sample_snapshot(), date="2026-08-26", version=1, generation=3,
        supersedes_generation=None,
    )
    corrected = replace(first, version=2, generation=4, supersedes_generation=3)
    second = sample_snapshot()

    client.write_webull_pnl_daily_snapshots((first, corrected, second))

    assert len(calls) == 2
    rewrite = calls[0]
    assert rewrite["date_strs"] == {"2026-08-26", "2026-08-27"}
    assert [row[:3] for row in rewrite["replacement_rows"]] == [
        ["2026-08-26", 2, 4],
        ["2026-08-27", 2, 4],
    ]
    assert calls[1] == {"formatted": worksheet}


def test_status_projection_migrates_legacy_five_column_header():
    client = object.__new__(SheetsClient)
    legacy_columns = [
        "Date", "Checked At ET", "Outcome",
        "Last Verified Generation", "Source",
    ]
    worksheet = SimpleNamespace(
        title="Webull P&L Status",
        get_all_values=lambda: [
            legacy_columns,
            ["2026-08-26", "2026-08-26 16:05:00", "VERIFIED", 3,
             "READ-ONLY WEBULL"],
        ],
    )
    client.get_or_create_worksheet = lambda **kwargs: worksheet
    client._sheets_read_with_quota_retry = lambda operation, **kwargs: operation()
    rewrites = []
    client._rewrite_table = lambda **kwargs: rewrites.append(kwargs)
    client.format_worksheet = lambda value: None

    client.write_webull_pnl_reconciliation_status(
        date_str="2026-08-27",
        checked_at=datetime(2026, 8, 27, 20, 6, tzinfo=UTC),
        outcome="VERIFIED",
        last_verified_generation=4,
    )

    assert rewrites[0]["rows"][0] == [
        "2026-08-26", "2026-08-26 16:05:00", "VERIFIED", "", 3,
        "READ-ONLY WEBULL",
    ]


def test_projection_rows_are_idempotent_and_secret_free():
    client, calls = make_client()
    trade = sample_trade(
        trade_key="client-order-secret:broker-order-secret",
        gross_unrealized_pnl=None,
        market_price=None,
    )
    snapshot = sample_snapshot()

    for _ in range(2):
        client.write_webull_pnl_positions(
            date_str="2026-08-27", trades=(trade,)
        )
        client.write_webull_pnl_daily_snapshot(snapshot)
        client.write_webull_pnl_reconciliation_status(
            date_str="2026-08-27",
            checked_at=datetime(2026, 8, 27, 20, 6, tzinfo=UTC),
            outcome="REVIEW_REQUIRED",
            last_verified_generation=None,
        )

    assert calls[0]["replacement_rows"] == calls[3]["replacement_rows"]
    assert calls[1]["replacement_rows"] == calls[4]["replacement_rows"]
    assert calls[2]["replacement_rows"] == calls[5]["replacement_rows"]
    assert calls[0]["replacement_rows"][0][10] == ""
    assert calls[0]["replacement_rows"][0][12] == ""
    assert calls[2]["replacement_rows"][0][4] == ""

    emitted = json.dumps([
        {"columns": call["columns"], "rows": call["replacement_rows"]}
        for call in calls
    ]).lower().replace(" ", "").replace("_", "")
    for forbidden in (
        "accountid",
        "appsecret",
        "approvaltoken",
        "rawresponse",
        "clientorderid",
        "brokerorderid",
        "client-order-secret",
        "broker-order-secret",
    ):
        assert forbidden not in emitted
