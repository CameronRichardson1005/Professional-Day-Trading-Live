from copy import deepcopy
from types import SimpleNamespace

import pytest

from trading_bot.webull_order_status_client import (
    WebullOrderStatusClient,
    WebullOrderStatusError,
    parse_order_detail,
)


CLIENT_ORDER_ID = "ctd11111111111111111111111111111"
ORDER_DETAIL = {
    "client_order_id": CLIENT_ORDER_ID,
    "combo_type": "NORMAL",
    "orders": [
        {
            "client_order_id": CLIENT_ORDER_ID,
            "order_id": "broker-1",
            "symbol": "OPEN",
            "side": "BUY",
            "status": "PARTIAL_FILLED",
            "order_type": "LIMIT",
            "instrument_type": "EQUITY",
            "entrust_type": "QTY",
            "total_quantity": "10.00000",
            "filled_quantity": "4.00000",
            "filled_price": "4.2400",
            "limit_price": "4.2500",
        }
    ],
}


class FakeResponse:
    def __init__(
        self,
        payload,
        *,
        status_code=200,
        json_error=None,
        text="raw broker response",
    ):
        self.payload = payload
        self.status_code = status_code
        self.json_error = json_error
        self.text = text

    def json(self):
        if self.json_error is not None:
            raise self.json_error
        return self.payload


class FakeAccountClient:
    def __init__(self, response):
        self.response = response
        self.calls = 0

    def get_account_list(self):
        self.calls += 1
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class FakeOrderClient:
    def __init__(self, response):
        self.response = response
        self.requested = None

    def get_order_detail(self, account_id, client_order_id):
        self.requested = (account_id, client_order_id)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def fake_trade_client(
    payload=ORDER_DETAIL,
    *,
    account_response=None,
    order_response=None,
):
    if account_response is None:
        account_response = FakeResponse(
            [
                {
                    "account_id": "account-1",
                    "account_type": "CASH",
                }
            ]
        )
    if order_response is None:
        order_response = FakeResponse(payload)

    return SimpleNamespace(
        account_v2=FakeAccountClient(account_response),
        order_v3=FakeOrderClient(order_response),
    )


def assert_error(call, code):
    with pytest.raises(WebullOrderStatusError) as captured:
        call()

    assert captured.value.args == (code,)
    assert captured.value.code == code
    assert "raw broker response" not in str(captured.value)
    assert "secret-access-token" not in str(captured.value)


def test_reads_single_order_detail_with_selected_account():
    trade_client = fake_trade_client()

    result = WebullOrderStatusClient(
        trade_client=trade_client
    ).get_order_status(CLIENT_ORDER_ID)

    assert trade_client.account_v2.calls == 1
    assert trade_client.order_v3.requested == (
        "account-1",
        CLIENT_ORDER_ID,
    )
    assert result.client_order_id == CLIENT_ORDER_ID
    assert result.broker_order_id == "broker-1"
    assert result.symbol == "OPEN"
    assert result.side == "BUY"
    assert result.local_state == "PARTIAL_FILLED"
    assert result.instrument_type == "EQUITY"
    assert result.order_type == "LIMIT"
    assert result.total_quantity == 10.0
    assert result.filled_quantity == 4.0
    assert result.filled_price == 4.24
    assert result.limit_price == 4.25


@pytest.mark.parametrize(
    ("broker_status", "local_state", "filled_quantity"),
    [
        ("PENDING", "SUBMITTED", "4"),
        ("SUBMITTED", "SUBMITTED", "4"),
        ("PARTIAL_FILLED", "PARTIAL_FILLED", "4"),
        ("FILLED", "FILLED", "10"),
        ("CANCELLED", "CANCELLED", "4"),
        ("FAILED", "FAILED", "4"),
    ],
)
def test_maps_documented_statuses(
    broker_status,
    local_state,
    filled_quantity,
):
    payload = deepcopy(ORDER_DETAIL)
    payload["orders"][0]["status"] = broker_status
    payload["orders"][0]["filled_quantity"] = filled_quantity

    result = parse_order_detail(
        payload,
        expected_client_order_id=CLIENT_ORDER_ID,
    )

    assert result.local_state == local_state


@pytest.mark.parametrize("instrument_type", ["EQUITY", "STOCK"])
def test_normalizes_supported_equity_instrument_names(instrument_type):
    payload = deepcopy(ORDER_DETAIL)
    payload["orders"][0]["instrument_type"] = instrument_type

    result = parse_order_detail(
        payload,
        expected_client_order_id=CLIENT_ORDER_ID,
    )

    assert result.instrument_type == "EQUITY"


@pytest.mark.parametrize("accounts", [[], [
    {"account_id": "account-1", "account_type": "CASH"},
    {"account_id": "account-2", "account_type": "CASH"},
]])
def test_rejects_ambiguous_account_selection(accounts):
    client = WebullOrderStatusClient(
        trade_client=fake_trade_client(
            account_response=FakeResponse(accounts)
        )
    )

    assert_error(
        lambda: client.get_order_status(CLIENT_ORDER_ID),
        "ORDER_DETAIL_ACCOUNT_INVALID",
    )


@pytest.mark.parametrize("endpoint", ["account", "detail"])
def test_non_200_responses_use_sanitized_error(endpoint):
    secret = "secret-access-token"
    account_response = None
    order_response = None
    if endpoint == "account":
        account_response = FakeResponse(
            {}, status_code=503, text=secret
        )
    else:
        order_response = FakeResponse(
            {}, status_code=503, text=secret
        )
    client = WebullOrderStatusClient(
        trade_client=fake_trade_client(
            account_response=account_response,
            order_response=order_response,
        )
    )

    assert_error(
        lambda: client.get_order_status(CLIENT_ORDER_ID),
        "ORDER_DETAIL_HTTP_ERROR",
    )


@pytest.mark.parametrize("endpoint", ["account", "detail"])
def test_invalid_json_uses_sanitized_error(endpoint):
    invalid_response = FakeResponse(
        None,
        json_error=ValueError(
            "secret-access-token raw broker response"
        ),
        text="secret-access-token raw broker response",
    )
    account_response = (
        invalid_response if endpoint == "account" else None
    )
    order_response = (
        invalid_response if endpoint == "detail" else None
    )
    client = WebullOrderStatusClient(
        trade_client=fake_trade_client(
            account_response=account_response,
            order_response=order_response,
        )
    )

    assert_error(
        lambda: client.get_order_status(CLIENT_ORDER_ID),
        "ORDER_DETAIL_INVALID_JSON",
    )


def test_malformed_account_fields_use_sanitized_error():
    client = WebullOrderStatusClient(
        trade_client=fake_trade_client(
            account_response=FakeResponse(
                [
                    {
                        "account_id": ["secret-access-token"],
                        "account_type": "CASH",
                    }
                ]
            )
        )
    )

    assert_error(
        lambda: client.get_order_status(CLIENT_ORDER_ID),
        "ORDER_DETAIL_ACCOUNT_INVALID",
    )


@pytest.mark.parametrize("endpoint", ["account", "detail"])
def test_sdk_failures_use_sanitized_error(endpoint):
    failure = RuntimeError(
        "secret-access-token raw broker response"
    )
    account_response = failure if endpoint == "account" else None
    order_response = failure if endpoint == "detail" else None
    client = WebullOrderStatusClient(
        trade_client=fake_trade_client(
            account_response=account_response,
            order_response=order_response,
        )
    )

    assert_error(
        lambda: client.get_order_status(CLIENT_ORDER_ID),
        "ORDER_DETAIL_REQUEST_FAILED",
    )


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (
            lambda payload: payload.update(
                client_order_id="ctd22222222222222222222222222222"
            ),
            "ORDER_DETAIL_CLIENT_ORDER_ID_MISMATCH",
        ),
        (
            lambda payload: payload["orders"][0].update(
                client_order_id="ctd22222222222222222222222222222"
            ),
            "ORDER_DETAIL_CLIENT_ORDER_ID_MISMATCH",
        ),
        (
            lambda payload: payload.update(combo_type="COMBO"),
            "ORDER_DETAIL_UNSUPPORTED_COMBO",
        ),
        (
            lambda payload: payload.update(orders=[]),
            "ORDER_DETAIL_ORDER_COUNT_INVALID",
        ),
        (
            lambda payload: payload.update(
                orders=payload["orders"] * 2
            ),
            "ORDER_DETAIL_ORDER_COUNT_INVALID",
        ),
        (
            lambda payload: payload["orders"][0].update(
                status="UNKNOWN"
            ),
            "ORDER_DETAIL_UNSUPPORTED_STATUS",
        ),
        (
            lambda payload: payload["orders"][0].update(
                order_type="MARKET"
            ),
            "ORDER_DETAIL_UNSUPPORTED_ORDER_TYPE",
        ),
        (
            lambda payload: payload["orders"][0].update(
                instrument_type="OPTION"
            ),
            "ORDER_DETAIL_UNSUPPORTED_INSTRUMENT_TYPE",
        ),
        (
            lambda payload: payload["orders"][0].update(
                entrust_type="CASH"
            ),
            "ORDER_DETAIL_UNSUPPORTED_ENTRUST_TYPE",
        ),
        (
            lambda payload: payload["orders"][0].update(side="SELL"),
            "ORDER_DETAIL_UNSUPPORTED_SIDE",
        ),
    ],
)
def test_rejects_contradictory_or_unsupported_shape(mutate, code):
    payload = deepcopy(ORDER_DETAIL)
    mutate(payload)

    assert_error(
        lambda: parse_order_detail(
            payload,
            expected_client_order_id=CLIENT_ORDER_ID,
        ),
        code,
    )


@pytest.mark.parametrize(
    ("location", "field"),
    [
        ("top", "client_order_id"),
        ("top", "combo_type"),
        ("order", "client_order_id"),
        ("order", "order_id"),
        ("order", "symbol"),
        ("order", "side"),
        ("order", "status"),
        ("order", "order_type"),
        ("order", "instrument_type"),
        ("order", "entrust_type"),
        ("order", "total_quantity"),
        ("order", "filled_quantity"),
        ("order", "limit_price"),
    ],
)
def test_rejects_absent_required_fields(location, field):
    payload = deepcopy(ORDER_DETAIL)
    target = payload if location == "top" else payload["orders"][0]
    del target[field]

    assert_error(
        lambda: parse_order_detail(
            payload,
            expected_client_order_id=CLIENT_ORDER_ID,
        ),
        "ORDER_DETAIL_REQUIRED_FIELD_MISSING",
    )


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("total_quantity", float("nan"), "ORDER_DETAIL_TOTAL_QUANTITY_INVALID"),
        ("total_quantity", float("inf"), "ORDER_DETAIL_TOTAL_QUANTITY_INVALID"),
        ("total_quantity", -1, "ORDER_DETAIL_TOTAL_QUANTITY_INVALID"),
        ("total_quantity", 0, "ORDER_DETAIL_TOTAL_QUANTITY_INVALID"),
        ("filled_quantity", float("nan"), "ORDER_DETAIL_FILLED_QUANTITY_INVALID"),
        ("filled_quantity", float("inf"), "ORDER_DETAIL_FILLED_QUANTITY_INVALID"),
        ("filled_quantity", -1, "ORDER_DETAIL_FILLED_QUANTITY_INVALID"),
        ("filled_price", float("nan"), "ORDER_DETAIL_FILLED_PRICE_INVALID"),
        ("filled_price", float("inf"), "ORDER_DETAIL_FILLED_PRICE_INVALID"),
        ("filled_price", -1, "ORDER_DETAIL_FILLED_PRICE_INVALID"),
        ("filled_price", 0, "ORDER_DETAIL_FILLED_PRICE_INVALID"),
        ("limit_price", float("nan"), "ORDER_DETAIL_LIMIT_PRICE_INVALID"),
        ("limit_price", float("inf"), "ORDER_DETAIL_LIMIT_PRICE_INVALID"),
        ("limit_price", -1, "ORDER_DETAIL_LIMIT_PRICE_INVALID"),
        ("limit_price", 0, "ORDER_DETAIL_LIMIT_PRICE_INVALID"),
    ],
)
def test_rejects_invalid_numbers(field, value, code):
    payload = deepcopy(ORDER_DETAIL)
    payload["orders"][0][field] = value

    assert_error(
        lambda: parse_order_detail(
            payload,
            expected_client_order_id=CLIENT_ORDER_ID,
        ),
        code,
    )


def test_rejects_filled_quantity_above_total():
    payload = deepcopy(ORDER_DETAIL)
    payload["orders"][0]["filled_quantity"] = "11"

    assert_error(
        lambda: parse_order_detail(
            payload,
            expected_client_order_id=CLIENT_ORDER_ID,
        ),
        "ORDER_DETAIL_FILLED_QUANTITY_EXCEEDS_TOTAL",
    )


@pytest.mark.parametrize("filled_quantity", ["0", "4"])
def test_filled_status_requires_complete_quantity(filled_quantity):
    payload = deepcopy(ORDER_DETAIL)
    payload["orders"][0]["status"] = "FILLED"
    payload["orders"][0]["filled_quantity"] = filled_quantity

    assert_error(
        lambda: parse_order_detail(
            payload,
            expected_client_order_id=CLIENT_ORDER_ID,
        ),
        "ORDER_DETAIL_FILLED_QUANTITY_MISMATCH",
    )


def test_malformed_filled_price_uses_sanitized_error():
    payload = deepcopy(ORDER_DETAIL)
    payload["orders"][0]["filled_price"] = [
        "secret-access-token"
    ]

    assert_error(
        lambda: parse_order_detail(
            payload,
            expected_client_order_id=CLIENT_ORDER_ID,
        ),
        "ORDER_DETAIL_FILLED_PRICE_INVALID",
    )


def test_requires_fill_price_only_when_quantity_is_filled():
    payload = deepcopy(ORDER_DETAIL)
    payload["orders"][0]["filled_quantity"] = "0"
    del payload["orders"][0]["filled_price"]

    result = parse_order_detail(
        payload,
        expected_client_order_id=CLIENT_ORDER_ID,
    )

    assert result.filled_price is None

    payload["orders"][0]["filled_quantity"] = "1"
    assert_error(
        lambda: parse_order_detail(
            payload,
            expected_client_order_id=CLIENT_ORDER_ID,
        ),
        "ORDER_DETAIL_FILLED_PRICE_INVALID",
    )


def test_rejects_positive_fill_price_when_quantity_is_zero():
    payload = deepcopy(ORDER_DETAIL)
    payload["orders"][0]["filled_quantity"] = "0"
    payload["orders"][0]["filled_price"] = "4.24"

    assert_error(
        lambda: parse_order_detail(
            payload,
            expected_client_order_id=CLIENT_ORDER_ID,
        ),
        "ORDER_DETAIL_FILLED_PRICE_CONTRADICTS_QUANTITY",
    )


def test_normalizes_zero_fill_price_to_none_when_unfilled():
    payload = deepcopy(ORDER_DETAIL)
    payload["orders"][0]["filled_quantity"] = "0"
    payload["orders"][0]["filled_price"] = "0"

    result = parse_order_detail(
        payload,
        expected_client_order_id=CLIENT_ORDER_ID,
    )

    assert result.filled_price is None


@pytest.mark.parametrize(
    "attribute",
    [
        "place_order",
        "submit_order",
        "replace_order",
        "modify_order",
        "cancel_order",
        "preview_order",
        "batch_order",
        "trade_client",
    ],
)
def test_client_exposes_no_mutation_or_raw_client_surface(attribute):
    client = WebullOrderStatusClient(
        trade_client=fake_trade_client()
    )

    assert not hasattr(client, attribute)
