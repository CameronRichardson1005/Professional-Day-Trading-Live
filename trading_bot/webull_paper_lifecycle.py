from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime


class PaperLifecycleError(RuntimeError):
    pass


@dataclass(frozen=True)
class CompletedBar:
    symbol: str
    started_at: datetime
    ended_at: datetime
    open_price: float
    high_price: float
    low_price: float
    close_price: float

    def __post_init__(self) -> None:
        symbol = self.symbol.strip().upper()
        object.__setattr__(self, "symbol", symbol)
        if not symbol:
            raise PaperLifecycleError("BAR_SYMBOL_REQUIRED")

        if (
            self.started_at.tzinfo is None
            or self.started_at.utcoffset() is None
            or self.ended_at.tzinfo is None
            or self.ended_at.utcoffset() is None
        ):
            raise PaperLifecycleError("BAR_TIMEZONE_REQUIRED")
        if self.ended_at <= self.started_at:
            raise PaperLifecycleError("BAR_TIME_RANGE_INVALID")

        for field in ("open_price", "high_price", "low_price", "close_price"):
            try:
                price = float(getattr(self, field))
            except (TypeError, ValueError):
                raise PaperLifecycleError("BAR_PRICE_INVALID") from None
            if not math.isfinite(price) or price <= 0:
                raise PaperLifecycleError("BAR_PRICE_INVALID")
            object.__setattr__(self, field, price)

        if self.high_price < max(self.open_price, self.close_price):
            raise PaperLifecycleError("BAR_OHLC_INVALID")
        if self.low_price > min(self.open_price, self.close_price):
            raise PaperLifecycleError("BAR_OHLC_INVALID")
