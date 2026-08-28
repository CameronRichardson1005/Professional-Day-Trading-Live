from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from trading_bot.webull_pnl_broker import (
    WebullPnlBrokerError,
    WebullPnlBrokerReader,
    WebullPnlOrderSnapshot,
    parse_webull_pnl_orders,
)


def valid_positive_fill_payload():
    return [{
        "client_order_id": "client-1",
        "orders": [{
            "client_order_id": "client-1",
            "order_id": "broker-1",
            "symbol": "OPEN",
            "side": "BUY",
            "status": "CANCELLED",
            "instrument_type": "EQUITY",
            "total_quantity": "10",
            "limit_price": "7.00",
            "filled_quantity": "4",
            "filled_price": "6.99",
            "filled_time": 1787321100000,
        }],
    }]


def test_cancelled_order_with_positive_fill_is_preserved():
    """Fails if a cancelled-but-filled cumulative order is discarded."""
    payload = valid_positive_fill_payload()
    payload[0]["client_order_id"] = " client-1 "
    payload[0]["orders"][0]["symbol"] = " open "
    payload[0]["orders"][0]["side"] = "buy"
    payload[0]["orders"][0]["status"] = "cancelled"

    orders = parse_webull_pnl_orders(payload)

    assert orders == (
        WebullPnlOrderSnapshot(
            order_key="client-1:broker-1",
            client_order_id="client-1",
            broker_order_id="broker-1",
            symbol="OPEN",
            side="BUY",
            broker_status="CANCELLED",
            total_quantity=10.0,
            limit_price=7.0,
            filled_quantity=4.0,
            filled_price=6.99,
            filled_at=datetime.fromtimestamp(
                1787321100,
                tz=UTC,
            ),
        ),
    )


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (("order_id", ""), "PNL_HISTORY_ORDER_ID_MISSING"),
        (("side", "SHORT"), "PNL_HISTORY_SIDE_UNSUPPORTED"),
        (("instrument_type", "OPTION"), "PNL_HISTORY_INSTRUMENT_UNSUPPORTED"),
        (("filled_quantity", "nan"), "PNL_HISTORY_NUMBER_INVALID"),
        (("filled_quantity", "11"), "PNL_HISTORY_QUANTITY_CONFLICT"),
        (("filled_price", None), "PNL_HISTORY_FILL_INCOMPLETE"),
    ],
)
def test_strict_history_rejects_malformed_positive_fill(change, code):
    """Fails if an invalid cumulative fill reaches the P&L ledger."""
    payload = valid_positive_fill_payload()
    payload[0]["orders"][0][change[0]] = change[1]

    with pytest.raises(WebullPnlBrokerError, match=f"^{code}$"):
        parse_webull_pnl_orders(payload)


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("client_order_id", ["client-1"], "PNL_HISTORY_CLIENT_ID_MISSING"),
        ("order_id", {"raw": "broker-1"}, "PNL_HISTORY_ORDER_ID_MISSING"),
        ("symbol", ["OPEN"], "PNL_HISTORY_SYMBOL_MISSING"),
        ("symbol", "OPEN\nRAW", "PNL_HISTORY_SYMBOL_MISSING"),
        ("symbol", "A" * 33, "PNL_HISTORY_SYMBOL_MISSING"),
        ("order_id", "A" * 129, "PNL_HISTORY_ORDER_ID_MISSING"),
    ],
)
def test_history_rejects_unbounded_or_non_string_broker_text(
    field,
    value,
    code,
):
    """Container/raw fragments must never become identities or symbols."""
    payload = valid_positive_fill_payload()
    payload[0]["orders"][0][field] = value
    if field == "client_order_id":
        payload[0]["client_order_id"] = value

    with pytest.raises(WebullPnlBrokerError, match=f"^{code}$"):
        parse_webull_pnl_orders(payload)


def test_history_rejects_conflicting_duplicate_order_identity():
    """Fails if a pagination duplicate changes a broker order's facts."""
    payload = valid_positive_fill_payload()
    conflicting = valid_positive_fill_payload()[0]
    conflicting["orders"][0]["filled_quantity"] = "5"
    payload.append(conflicting)

    with pytest.raises(
        WebullPnlBrokerError,
        match="^PNL_HISTORY_IDENTITY_CONFLICT$",
    ):
        parse_webull_pnl_orders(payload)


def test_history_rejects_conflicting_duplicate_zero_fill_identity():
    """Fails if a zero-fill duplicate hides contradictory broker facts."""
    payload = valid_positive_fill_payload()
    payload[0]["orders"][0]["filled_quantity"] = "0"
    payload[0]["orders"][0]["filled_price"] = None
    payload[0]["orders"][0]["filled_time"] = None
    conflicting = valid_positive_fill_payload()[0]
    conflicting["orders"][0]["filled_quantity"] = "0"
    conflicting["orders"][0]["filled_price"] = None
    conflicting["orders"][0]["filled_time"] = None
    conflicting["orders"][0]["total_quantity"] = "9"
    payload.append(conflicting)

    with pytest.raises(
        WebullPnlBrokerError,
        match="^PNL_HISTORY_IDENTITY_CONFLICT$",
    ):
        parse_webull_pnl_orders(payload)


class FakeResponse:
    def __init__(self, payload, *, status_code=200):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def order_group(index: int):
    client_order_id = f"client-{index}"
    return {
        "client_order_id": client_order_id,
        "orders": [{
            "client_order_id": client_order_id,
            "order_id": f"broker-{index}",
            "symbol": "OPEN",
            "side": "BUY",
            "status": "FILLED",
            "instrument_type": "EQUITY",
            "total_quantity": "10",
            "limit_price": "7.00",
            "filled_quantity": "10",
            "filled_price": "7.00",
            "filled_time": 1787321100000 + index,
        }],
    }


class FakeAccountClient:
    def __init__(self, *, accounts, positions):
        self._accounts = accounts
        self._positions = positions
        self.position_account_ids = []

    def get_account_list(self):
        return self._accounts

    def get_account_position(self, account_id):
        self.position_account_ids.append(account_id)
        return self._positions


class FakeOrderClient:
    def __init__(self, pages):
        self._pages = iter(pages)
        self.calls = []

    def get_order_history(
        self,
        account_id,
        *,
        page_size,
        start_date,
        end_date,
        last_client_order_id,
    ):
        self.calls.append({
            "account_id": account_id,
            "page_size": page_size,
            "start_date": start_date,
            "end_date": end_date,
            "last_client_order_id": last_client_order_id,
        })
        return next(self._pages)


def trade_client(*, pages, positions=None, accounts=None):
    account_v2 = FakeAccountClient(
        accounts=accounts or FakeResponse([{
            "account_id": "account-1",
            "account_type": "CASH",
        }]),
        positions=positions or FakeResponse([]),
    )
    order_v3 = FakeOrderClient(pages)
    return SimpleNamespace(account_v2=account_v2, order_v3=order_v3)


def test_reader_reads_complete_paginated_history_and_positions():
    """Fails if a page boundary loses, duplicates, or skips an order."""
    first_page = [order_group(index) for index in range(100)]
    client = trade_client(
        pages=[
            FakeResponse(first_page),
            FakeResponse([first_page[-1], order_group(100)]),
            FakeResponse([]),
        ],
        positions=FakeResponse([{
            "symbol": " open ",
            "quantity": "2",
            "market_price": "7.50",
            "market_value": "15.00",
        }]),
    )
    observed_at = datetime(2026, 8, 27, 14, 30, tzinfo=UTC)

    snapshot = WebullPnlBrokerReader(
        trade_client=client,
        clock=lambda: observed_at,
    ).get_snapshot(start_date="2026-08-01", end_date="2026-08-27")

    assert len(snapshot.orders) == 101
    assert snapshot.orders[-1].order_key == "client-100:broker-100"
    assert snapshot.positions[0].symbol == "OPEN"
    assert snapshot.positions[0].market_value == 15.0
    assert snapshot.observed_at == observed_at
    assert snapshot.history_start_date == "2026-08-01"
    assert snapshot.history_end_date == "2026-08-27"
    assert client.order_v3.calls == [
        {
            "account_id": "account-1",
            "page_size": 100,
            "start_date": "2026-08-01",
            "end_date": "2026-08-27",
            "last_client_order_id": None,
        },
        {
            "account_id": "account-1",
            "page_size": 100,
            "start_date": "2026-08-01",
            "end_date": "2026-08-27",
            "last_client_order_id": "client-99",
        },
        {
            "account_id": "account-1",
            "page_size": 100,
            "start_date": "2026-08-01",
            "end_date": "2026-08-27",
            "last_client_order_id": "client-100",
        },
    ]
    assert client.account_v2.position_account_ids == ["account-1"]


@pytest.mark.parametrize(
    ("pages", "max_pages", "code"),
    [
        (
            [FakeResponse([order_group(1)]), FakeResponse([order_group(1)])],
            2,
            "PNL_HISTORY_CURSOR_STALLED",
        ),
        ([FakeResponse({})], 1, "PNL_HISTORY_PAGE_INVALID"),
        ([FakeResponse([], status_code=500)], 1, "PNL_HISTORY_HTTP_ERROR"),
        ([FakeResponse([order_group(1)])], 1, "PNL_HISTORY_PAGINATION_INCOMPLETE"),
    ],
)
def test_reader_fails_closed_when_history_acquisition_is_ambiguous(
    pages,
    max_pages,
    code,
):
    """Fails if pagination cannot prove a complete, advancing history."""
    with pytest.raises(WebullPnlBrokerError, match=f"^{code}$"):
        WebullPnlBrokerReader(
            trade_client=trade_client(pages=pages),
            max_pages=max_pages,
        ).get_snapshot(start_date="2026-08-01", end_date="2026-08-27")


def test_reader_rejects_contradictory_boundary_duplicate():
    """Fails if duplicate page data disagrees about one broker identity."""
    first = order_group(1)
    conflicting = order_group(1)
    conflicting["orders"][0]["filled_price"] = "7.01"

    with pytest.raises(
        WebullPnlBrokerError,
        match="^PNL_HISTORY_IDENTITY_CONFLICT$",
    ):
        WebullPnlBrokerReader(
            trade_client=trade_client(
                pages=[
                    FakeResponse([first]),
                    FakeResponse([conflicting]),
                    FakeResponse([]),
                ],
            ),
        ).get_snapshot(start_date="2026-08-01", end_date="2026-08-27")


@pytest.mark.parametrize(
    "pages",
    [
        [
            FakeResponse([order_group(0), order_group(1)]),
            FakeResponse([order_group(2), order_group(1), order_group(3)]),
            FakeResponse([]),
        ],
        [
            FakeResponse([order_group(0), order_group(1)]),
            FakeResponse([order_group(1), order_group(0), order_group(2)]),
            FakeResponse([]),
        ],
        [
            FakeResponse([order_group(0), order_group(1), order_group(0)]),
            FakeResponse([]),
        ],
    ],
)
def test_reader_rejects_reordered_or_overlapping_history_pages(pages):
    """Only an exact first-item cursor boundary may overlap adjacent pages."""
    with pytest.raises(
        WebullPnlBrokerError,
        match="^PNL_HISTORY_PAGE_ORDER_INVALID$",
    ):
        WebullPnlBrokerReader(
            trade_client=trade_client(pages=pages),
        ).get_snapshot(start_date="2026-08-01", end_date="2026-08-27")


def test_reader_rejects_a_cursor_that_cycles_to_an_earlier_page():
    """Fails if pagination revisits a prior cursor after advancing."""
    with pytest.raises(
        WebullPnlBrokerError,
        match="^PNL_HISTORY_CURSOR_STALLED$",
    ):
        WebullPnlBrokerReader(
            trade_client=trade_client(
                pages=[
                    FakeResponse([order_group(1)]),
                    FakeResponse([order_group(2)]),
                    FakeResponse([order_group(1)]),
                ],
            ),
            max_pages=3,
        ).get_snapshot(start_date="2026-08-01", end_date="2026-08-27")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("limit_price", []),
        ("limit_price", {}),
        ("filled_price", []),
        ("filled_price", {}),
        ("filled_time", []),
        ("filled_time", {}),
    ],
)
def test_history_rejects_container_numeric_values_with_a_stable_code(
    field,
    value,
):
    """Fails if broker containers escape strict numeric validation."""
    payload = valid_positive_fill_payload()
    payload[0]["orders"][0][field] = value

    with pytest.raises(
        WebullPnlBrokerError,
        match="^PNL_HISTORY_NUMBER_INVALID$",
    ):
        parse_webull_pnl_orders(payload)


def test_reader_exposes_only_snapshot_acquisition():
    """Fails if the strict P&L reader gains an order-action surface."""
    reader = WebullPnlBrokerReader(trade_client=trade_client(pages=[]))

    for name in (
        "place_order",
        "submit_order",
        "replace_order",
        "cancel_order",
        "close_order",
        "preview_order",
        "trade_client",
        "raw_client",
    ):
        assert not hasattr(reader, name)
