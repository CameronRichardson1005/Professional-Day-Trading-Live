import json
import os
import re
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import trading_bot.bot as bot_module
from trading_bot.bot import TradingBot
from trading_bot.config import (
    WEBULL_ORDER_SUBMISSION_ENABLED,
    WEBULL_TRADING_KILL_SWITCH,
)
from trading_bot.sheets_client import SheetsClient
from trading_bot.webull_pnl_broker import WebullPnlBrokerReader
from trading_bot.webull_pnl_ledger import WebullPnlLedgerStore
from trading_bot.webull_pnl_reconciler import (
    WebullPnlReconciler,
    WebullPnlReconciliationError,
    build_webull_pnl_state,
)
from trading_bot.webull_preview_store import WebullPreviewStore


class FakeResponse:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return self._payload


def order_group(key, side, quantity, price, filled_at):
    return {
        "client_order_id": f"client-{key}",
        "orders": [{
            "client_order_id": f"client-{key}",
            "order_id": f"broker-{key}",
            "symbol": "OPEN",
            "side": side,
            "status": "FILLED",
            "instrument_type": "EQUITY",
            "total_quantity": str(quantity),
            "limit_price": str(price),
            "filled_quantity": str(quantity),
            "filled_price": str(price),
            "filled_time": int(
                datetime.fromisoformat(
                    filled_at.replace("Z", "+00:00")
                ).timestamp() * 1000
            ),
        }],
    }


def zero_fill_group(key):
    return {
        "client_order_id": f"cursor-{key}",
        "orders": [{
            "client_order_id": f"cursor-{key}",
            "order_id": f"broker-cursor-{key}",
            "symbol": "OPEN",
            "side": "BUY",
            "status": "CANCELLED",
            "instrument_type": "EQUITY",
            "total_quantity": "1",
            "limit_price": "10",
            "filled_quantity": "0",
            "filled_price": None,
            "filled_time": None,
        }],
    }


class Scenario:
    def __init__(self):
        self.mode = "normal"
        self.orders = ()
        self.positions = []
        self.observed_at = datetime(2026, 8, 26, 20, 5, tzinfo=UTC)
        self.history_cursors = []

    def normal_pages(self, cursor):
        boundary = zero_fill_group("boundary")
        final = zero_fill_group("final")
        if cursor is None:
            return [*self.orders, boundary]
        if cursor == "cursor-boundary":
            return [boundary, final]
        if cursor == "cursor-final":
            return []
        raise AssertionError(f"unexpected cursor {cursor}")

    def pages(self, cursor):
        if self.mode == "cycle":
            if cursor is None:
                return [zero_fill_group("a")]
            if cursor == "cursor-a":
                return [zero_fill_group("b")]
            if cursor == "cursor-b":
                return [zero_fill_group("a")]
        return self.normal_pages(cursor)


class FakeAccountApi:
    def __init__(self, scenario):
        self.scenario = scenario

    def get_account_list(self):
        return FakeResponse([{
            "account_id": "account-never-persist",
            "account_type": "CASH",
        }])

    def get_account_position(self, account_id):
        assert account_id == "account-never-persist"
        return FakeResponse(self.scenario.positions)


class FakeOrderApi:
    def __init__(self, scenario):
        self.scenario = scenario

    def get_order_history(
        self,
        account_id,
        *,
        page_size,
        start_date,
        end_date,
        last_client_order_id,
    ):
        assert account_id == "account-never-persist"
        assert page_size == 100
        self.scenario.history_cursors.append(last_client_order_id)
        return FakeResponse(self.scenario.pages(last_client_order_id))


def trade_client(scenario):
    return SimpleNamespace(
        account_v2=FakeAccountApi(scenario),
        order_v3=FakeOrderApi(scenario),
    )


class RecordingSheets(SheetsClient):
    def __init__(self):
        self.calls = []

    def get_or_create_worksheet(self, **kwargs):
        return SimpleNamespace(title=kwargs["title"])

    def _replace_date_rows(self, **kwargs):
        self.calls.append({
            "sheet_name": kwargs["sheet_name"],
            "columns": list(kwargs["columns"]),
            "replacement_rows": [list(row) for row in kwargs["replacement_rows"]],
        })

    def format_worksheet(self, worksheet):
        return None

def test_complete_cross_day_webull_synced_pnl_readiness(tmp_path, monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 8, 29, 20, 6, tzinfo=tz or UTC)

    monkeypatch.setattr(bot_module, "datetime", FixedDateTime)
    preview_path = tmp_path / "previews.json"
    ledger_path = tmp_path / "pnl.json"
    WebullPreviewStore(preview_path).save_previews([{
        "symbol": "OPEN",
        "quantity": 10,
        "limitPrice": 10.0,
        "proposedExposure": 100.0,
        "status": "PREVIEW READY",
        "createdAt": "2026-08-26T13:55:00Z",
        "strategyName": "MANIPULATION_OPENING_15M",
        "targetPrice": 10.5,
        "tradingStopPrice": 9.5,
    }])
    scenario = Scenario()
    reader = WebullPnlBrokerReader(
        trade_client=trade_client(scenario),
        clock=lambda: scenario.observed_at,
    )
    sheets = RecordingSheets()
    bot = object.__new__(TradingBot)
    bot.trading_sheets = sheets
    bot.initialise_trading_sheets = lambda: None

    def reconcile(date_str, *, final_mark=True):
        service = WebullPnlReconciler(
            store=WebullPnlLedgerStore(ledger_path),
            broker_reader=reader,
            history_start_date="2026-08-01",
            preview_store=WebullPreviewStore(preview_path),
        )
        return bot.write_webull_synced_pnl(
            date_str=date_str,
            final_mark=final_mark,
            reconciler=service,
        )

    buy = order_group("buy", "BUY", 10, 10, "2026-08-26T14:00:00Z")
    scenario.orders = (buy,)
    scenario.positions = [{
        "symbol": "OPEN", "quantity": "10",
        "market_price": "10.25", "market_value": "102.50",
    }]
    scenario.observed_at = datetime(2026, 8, 26, 20, 5, tzinfo=UTC)
    day_one = reconcile("2026-08-26")
    assert day_one.verified is True
    assert day_one.state.trades[0].status == "OPEN"
    assert day_one.state.trades[0].gross_unrealized_pnl == 2.5
    assert day_one.state.trades[0].fibonacci_target == 10.5
    assert day_one.state.trades[0].closed_at is None
    assert scenario.history_cursors[-3:] == [
        None, "cursor-boundary", "cursor-final",
    ]

    verified_day_one = ledger_path.read_bytes()
    for failure in ("cycle", "position", "unmatched"):
        sheets.calls.clear()
        scenario.mode = "cycle" if failure == "cycle" else "normal"
        if failure == "position":
            scenario.orders = (buy,)
            scenario.positions = [{
                "symbol": "OPEN", "quantity": "9",
                "market_price": "10.25", "market_value": "92.25",
            }]
        elif failure == "unmatched":
            scenario.orders = (
                buy,
                order_group("oversell", "SELL", 11, 10.5, "2026-08-27T15:00:00Z"),
            )
            scenario.positions = []
            scenario.observed_at = datetime(2026, 8, 27, 20, 5, tzinfo=UTC)
            unmatched_snapshot = reader.get_snapshot(
                start_date="2026-08-01",
                end_date="2026-08-28",
            )
            with pytest.raises(
                WebullPnlReconciliationError,
                match="^UNMATCHED_SELL_INVENTORY$",
            ):
                build_webull_pnl_state(
                    previous=WebullPnlLedgerStore(ledger_path).load(),
                    broker=unmatched_snapshot,
                    history_start_date="2026-08-01",
                    target_date="2026-08-27",
                    final_mark=True,
                    previews=WebullPreviewStore(preview_path).load_previews(),
                )
        failed = reconcile("2026-08-27")
        assert failed.verified is False
        assert failed.outcome == "REVIEW_REQUIRED"
        assert ledger_path.read_bytes() == verified_day_one
        assert [call["sheet_name"] for call in sheets.calls] == [
            "Webull P&L Status"
        ]

    sell_one = order_group("sell-one", "SELL", 4, 10.75, "2026-08-27T15:00:00Z")
    scenario.mode = "normal"
    scenario.orders = (buy, sell_one)
    scenario.positions = [{
        "symbol": "OPEN", "quantity": "6",
        "market_price": "10.50", "market_value": "63.00",
    }]
    scenario.observed_at = datetime(2026, 8, 27, 20, 5, tzinfo=UTC)
    day_two = reconcile("2026-08-27")
    assert day_two.verified is True
    assert day_two.state.trades[0].status == "PARTIALLY CLOSED"
    assert day_two.state.trades[0].remaining_quantity == 6
    assert day_two.state.trades[0].gross_realized_pnl == 3

    sell_two = order_group("sell-two", "SELL", 6, 9.5, "2026-08-28T15:00:00Z")
    scenario.orders = (buy, sell_one, sell_two)
    scenario.positions = []
    scenario.observed_at = datetime(2026, 8, 28, 20, 5, tzinfo=UTC)
    sheets.calls.clear()
    day_three = reconcile("2026-08-28")
    assert day_three.verified is True
    assert day_three.state.trades[0].status == "CLOSED"
    assert day_three.state.trades[0].gross_realized_pnl == 0

    final_bytes = ledger_path.read_bytes()
    first_rows = json.loads(json.dumps(sheets.calls, default=str))
    sheets.calls.clear()
    replay = reconcile("2026-08-28")
    assert replay.verified is True
    assert ledger_path.read_bytes() == final_bytes
    assert json.loads(json.dumps(sheets.calls, default=str)) == first_rows

    assert os.stat(ledger_path).st_mode & 0o777 == 0o600
    ledger_text = ledger_path.read_text(encoding="utf-8").lower()
    for forbidden in (
        "account-never-persist", "accountid", "appsecret",
        "approvaltoken", "rawresponse", "credential",
    ):
        assert forbidden not in ledger_text

    sheet_text = re.sub(r"[^a-z0-9]", "", json.dumps(sheets.calls).lower())
    for forbidden in (
        "account-never-persist", "accountid", "appsecret",
        "approvaltoken", "rawresponse", "client-buy", "broker-buy",
        "client-sell-one", "broker-sell-one", "client-sell-two", "broker-sell-two",
    ):
        assert re.sub(r"[^a-z0-9]", "", forbidden.lower()) not in sheet_text

    assert WEBULL_ORDER_SUBMISSION_ENABLED is False
    assert WEBULL_TRADING_KILL_SWITCH is True
