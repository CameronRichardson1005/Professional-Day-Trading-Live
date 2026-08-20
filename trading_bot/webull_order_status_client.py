from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any

from webull.trade.trade_client import TradeClient

from .config import WEBULL_APP_KEY, WEBULL_APP_SECRET
from .webull_account_parser import (
    WebullResponseError,
    parse_account_list,
)
from .webull_sdk_security import build_secure_webull_api_client


class WebullOrderStatusError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class WebullBrokerOrderStatus:
    client_order_id: str
    broker_order_id: str
    symbol: str
    side: str
    local_state: str
    instrument_type: str
    order_type: str
    total_quantity: float
    filled_quantity: float
    filled_price: float | None
    limit_price: float | None


_STATUS_MAP = {
    "PENDING": "SUBMITTED",
    "SUBMITTED": "SUBMITTED",
    "PARTIAL_FILLED": "PARTIAL_FILLED",
    "FILLED": "FILLED",
    "CANCELLED": "CANCELLED",
    "FAILED": "FAILED",
}


def _required_string(payload: dict[str, Any], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise WebullOrderStatusError(
            "ORDER_DETAIL_REQUIRED_FIELD_MISSING"
        )
    return value.strip()


def _number(
    value: Any,
    *,
    code: str,
    positive: bool = False,
) -> float:
    if isinstance(value, bool):
        raise WebullOrderStatusError(code)
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise WebullOrderStatusError(code) from None
    if not isfinite(result) or result < 0:
        raise WebullOrderStatusError(code)
    if positive and result <= 0:
        raise WebullOrderStatusError(code)
    return result


def parse_order_detail(
    payload: Any,
    *,
    expected_client_order_id: str,
) -> WebullBrokerOrderStatus:
    if not isinstance(payload, dict):
        raise WebullOrderStatusError(
            "ORDER_DETAIL_INVALID_SHAPE"
        )

    top_client_order_id = _required_string(
        payload,
        "client_order_id",
    )
    combo_type = _required_string(payload, "combo_type").upper()

    if combo_type != "NORMAL":
        raise WebullOrderStatusError(
            "ORDER_DETAIL_UNSUPPORTED_COMBO"
        )

    if "orders" not in payload:
        raise WebullOrderStatusError(
            "ORDER_DETAIL_REQUIRED_FIELD_MISSING"
        )
    orders = payload["orders"]
    if (
        not isinstance(orders, list)
        or len(orders) != 1
        or not isinstance(orders[0], dict)
    ):
        raise WebullOrderStatusError(
            "ORDER_DETAIL_ORDER_COUNT_INVALID"
        )

    order = orders[0]
    nested_client_order_id = _required_string(
        order,
        "client_order_id",
    )
    broker_order_id = _required_string(order, "order_id")
    symbol = _required_string(order, "symbol").upper()
    side = _required_string(order, "side").upper()
    broker_status = _required_string(order, "status").upper()
    order_type = _required_string(order, "order_type").upper()
    instrument_type = _required_string(
        order,
        "instrument_type",
    ).upper()
    entrust_type = _required_string(
        order,
        "entrust_type",
    ).upper()

    if (
        top_client_order_id != expected_client_order_id
        or nested_client_order_id != expected_client_order_id
        or top_client_order_id != nested_client_order_id
    ):
        raise WebullOrderStatusError(
            "ORDER_DETAIL_CLIENT_ORDER_ID_MISMATCH"
        )
    if side != "BUY":
        raise WebullOrderStatusError(
            "ORDER_DETAIL_UNSUPPORTED_SIDE"
        )
    if broker_status not in _STATUS_MAP:
        raise WebullOrderStatusError(
            "ORDER_DETAIL_UNSUPPORTED_STATUS"
        )
    if order_type != "LIMIT":
        raise WebullOrderStatusError(
            "ORDER_DETAIL_UNSUPPORTED_ORDER_TYPE"
        )
    if instrument_type not in {"EQUITY", "STOCK"}:
        raise WebullOrderStatusError(
            "ORDER_DETAIL_UNSUPPORTED_INSTRUMENT_TYPE"
        )
    if entrust_type != "QTY":
        raise WebullOrderStatusError(
            "ORDER_DETAIL_UNSUPPORTED_ENTRUST_TYPE"
        )

    if "total_quantity" not in order:
        raise WebullOrderStatusError(
            "ORDER_DETAIL_REQUIRED_FIELD_MISSING"
        )
    total_quantity = _number(
        order["total_quantity"],
        code="ORDER_DETAIL_TOTAL_QUANTITY_INVALID",
        positive=True,
    )

    if "filled_quantity" not in order:
        raise WebullOrderStatusError(
            "ORDER_DETAIL_REQUIRED_FIELD_MISSING"
        )
    filled_quantity = _number(
        order["filled_quantity"],
        code="ORDER_DETAIL_FILLED_QUANTITY_INVALID",
    )
    if filled_quantity > total_quantity:
        raise WebullOrderStatusError(
            "ORDER_DETAIL_FILLED_QUANTITY_EXCEEDS_TOTAL"
        )
    if (
        broker_status == "FILLED"
        and filled_quantity != total_quantity
    ):
        raise WebullOrderStatusError(
            "ORDER_DETAIL_FILLED_QUANTITY_MISMATCH"
        )

    if "limit_price" not in order:
        raise WebullOrderStatusError(
            "ORDER_DETAIL_REQUIRED_FIELD_MISSING"
        )
    limit_price = _number(
        order["limit_price"],
        code="ORDER_DETAIL_LIMIT_PRICE_INVALID",
        positive=True,
    )

    filled_price_value = order.get("filled_price")
    if filled_price_value is None or filled_price_value == "":
        if filled_quantity > 0:
            raise WebullOrderStatusError(
                "ORDER_DETAIL_FILLED_PRICE_INVALID"
            )
        filled_price = None
    else:
        filled_price = _number(
            filled_price_value,
            code="ORDER_DETAIL_FILLED_PRICE_INVALID",
        )
        if filled_quantity > 0 and filled_price <= 0:
            raise WebullOrderStatusError(
                "ORDER_DETAIL_FILLED_PRICE_INVALID"
            )
        if filled_quantity == 0:
            if filled_price > 0:
                raise WebullOrderStatusError(
                    "ORDER_DETAIL_FILLED_PRICE_CONTRADICTS_QUANTITY"
                )
            filled_price = None

    return WebullBrokerOrderStatus(
        client_order_id=top_client_order_id,
        broker_order_id=broker_order_id,
        symbol=symbol,
        side=side,
        local_state=_STATUS_MAP[broker_status],
        instrument_type="EQUITY",
        order_type=order_type,
        total_quantity=total_quantity,
        filled_quantity=filled_quantity,
        filled_price=filled_price,
        limit_price=limit_price,
    )


class WebullOrderStatusClient:
    """Read a tracked simple equity limit order from Webull."""

    def __init__(self, trade_client: Any | None = None) -> None:
        if trade_client is not None:
            self._trade_client = trade_client
        else:
            self._trade_client = self._build_trade_client()

    @staticmethod
    def _build_trade_client() -> Any:
        if not WEBULL_APP_KEY or not WEBULL_APP_SECRET:
            raise WebullOrderStatusError(
                "ORDER_DETAIL_CREDENTIALS_MISSING"
            )
        try:
            api_client = build_secure_webull_api_client(
                WEBULL_APP_KEY,
                WEBULL_APP_SECRET,
            )
            return TradeClient(api_client)
        except Exception:
            raise WebullOrderStatusError(
                "ORDER_DETAIL_REQUEST_FAILED"
            ) from None

    @staticmethod
    def _read_json_response(response: Any) -> Any:
        if getattr(response, "status_code", None) != 200:
            raise WebullOrderStatusError(
                "ORDER_DETAIL_HTTP_ERROR"
            )
        try:
            return response.json()
        except Exception:
            raise WebullOrderStatusError(
                "ORDER_DETAIL_INVALID_JSON"
            ) from None

    def _get_single_account(self) -> Any:
        try:
            response = self._trade_client.account_v2.get_account_list()
        except Exception:
            raise WebullOrderStatusError(
                "ORDER_DETAIL_REQUEST_FAILED"
            ) from None
        payload = self._read_json_response(response)
        try:
            return parse_account_list(payload)
        except (WebullResponseError, TypeError, ValueError):
            raise WebullOrderStatusError(
                "ORDER_DETAIL_ACCOUNT_INVALID"
            ) from None

    def get_order_status(
        self,
        client_order_id: str,
    ) -> WebullBrokerOrderStatus:
        account = self._get_single_account()
        try:
            response = self._trade_client.order_v3.get_order_detail(
                account.account_id,
                client_order_id,
            )
        except Exception:
            raise WebullOrderStatusError(
                "ORDER_DETAIL_REQUEST_FAILED"
            ) from None
        payload = self._read_json_response(response)
        return parse_order_detail(
            payload,
            expected_client_order_id=client_order_id,
        )
