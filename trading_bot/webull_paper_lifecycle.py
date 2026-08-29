from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time
from typing import Iterable
from zoneinfo import ZoneInfo

from trading_bot.webull_paper_order_store import (
    WebullPaperOrderRecord,
    WebullPaperOrderStore,
    WebullPaperOrderStoreConflictError,
    WebullPaperOrderStoreError,
)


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

        object.__setattr__(
            self,
            "started_at",
            self.started_at.astimezone(UTC),
        )
        object.__setattr__(
            self,
            "ended_at",
            self.ended_at.astimezone(UTC),
        )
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


@dataclass(frozen=True)
class PaperLifecycleTransition:
    paper_order_id: str
    symbol: str
    previous_status: str
    resulting_status: str
    outcome: str
    changed: bool


class WebullPaperLifecycleTracker:
    def __init__(
        self,
        store: WebullPaperOrderStore,
        time_exit_time: time = time(15, 55),
        market_timezone: ZoneInfo = ZoneInfo("America/New_York"),
    ) -> None:
        self.store = store
        self.time_exit_time = time_exit_time
        self.market_timezone = market_timezone

    def process_completed_bars(
        self,
        bars: Iterable[CompletedBar],
    ) -> list[PaperLifecycleTransition]:
        try:
            records = self.store.load()
        except WebullPaperOrderStoreError:
            raise PaperLifecycleError(
                "LIFECYCLE_STORE_UNAVAILABLE"
            ) from None
        transitions: list[PaperLifecycleTransition] = []

        for bar in sorted(
            bars,
            key=lambda item: (item.ended_at, item.symbol),
        ):
            for record in sorted(
                records.values(),
                key=lambda item: item.paper_order_id,
            ):
                if record.symbol != bar.symbol:
                    continue

                if record.lifecycle_status == "ENTRY PENDING":
                    self._process_pending_record(
                        records,
                        transitions,
                        record,
                        bar,
                    )
                elif record.lifecycle_status == "OPEN":
                    self._process_open_record(
                        records,
                        transitions,
                        record,
                        bar,
                    )
                elif record.lifecycle_status == "CLOSED":
                    transitions.append(
                        self._unchanged_transition(
                            record,
                            "ALREADY_CLOSED",
                        )
                    )

        return transitions

    def _process_pending_record(
        self,
        records: dict[str, WebullPaperOrderRecord],
        transitions: list[PaperLifecycleTransition],
        record: WebullPaperOrderRecord,
        bar: CompletedBar,
    ) -> None:
        if bar.started_at < record.submitted_at:
            transitions.append(
                self._unchanged_transition(
                    record,
                    "BAR_BEFORE_SUBMISSION",
                )
            )
        elif (
            record.target_price is None
            or record.stop_price is None
        ):
            transitions.append(
                self._unchanged_transition(
                    record,
                    "LIFECYCLE_PRICES_MISSING",
                )
            )
        elif (
            record.last_observed_bar_end is not None
            and (
                bar.ended_at <= record.last_observed_bar_end
                or bar.started_at < record.last_observed_bar_end
            )
        ):
            transitions.append(
                self._unchanged_transition(
                    record,
                    "STALE_BAR",
                )
            )
        elif bar.low_price > record.limit_price:
            observed = replace(
                record,
                last_observed_bar_end=bar.ended_at,
            )
            persisted, committed = self._persist(
                observed,
                expected=record,
            )
            records[persisted.paper_order_id] = persisted
            if not committed:
                transitions.append(
                    self._concurrent_transition(record, persisted)
                )
                return
            transitions.append(
                PaperLifecycleTransition(
                    paper_order_id=persisted.paper_order_id,
                    symbol=persisted.symbol,
                    previous_status=record.lifecycle_status,
                    resulting_status=persisted.lifecycle_status,
                    outcome="LIMIT_NOT_REACHED",
                    changed=True,
                )
            )
        else:
            opened = replace(
                record,
                lifecycle_status="OPEN",
                filled_at=bar.ended_at,
                fill_price=record.limit_price,
                highest_price=max(
                    record.limit_price,
                    bar.high_price,
                ),
                lowest_price=min(
                    record.limit_price,
                    bar.low_price,
                ),
                last_observed_bar_end=bar.ended_at,
            )
            persisted, committed = self._persist(
                opened,
                expected=record,
            )
            records[persisted.paper_order_id] = persisted
            if not committed:
                transitions.append(
                    self._concurrent_transition(record, persisted)
                )
                return
            transitions.append(
                PaperLifecycleTransition(
                    paper_order_id=persisted.paper_order_id,
                    symbol=persisted.symbol,
                    previous_status=record.lifecycle_status,
                    resulting_status=persisted.lifecycle_status,
                    outcome="ENTRY_FILLED",
                    changed=True,
                )
            )

    def _process_open_record(
        self,
        records: dict[str, WebullPaperOrderRecord],
        transitions: list[PaperLifecycleTransition],
        record: WebullPaperOrderRecord,
        bar: CompletedBar,
    ) -> None:
        watermark = (
            record.last_observed_bar_end
            if record.last_observed_bar_end is not None
            else record.filled_at
        )
        if (
            watermark is None
            or bar.ended_at <= watermark
            or bar.started_at < watermark
        ):
            transitions.append(
                self._unchanged_transition(
                    record,
                    "STALE_BAR",
                )
            )
            return

        normalized_highest = round(
            max(record.highest_price, bar.high_price),
            4,
        )
        normalized_lowest = round(
            min(record.lowest_price, bar.low_price),
            4,
        )
        extrema_changed = (
            normalized_highest != record.highest_price
            or normalized_lowest != record.lowest_price
        )
        observed = replace(
            record,
            highest_price=normalized_highest,
            lowest_price=normalized_lowest,
            last_observed_bar_end=bar.ended_at,
        )

        if bar.low_price <= record.stop_price:
            closed = replace(
                observed,
                lifecycle_status="CLOSED",
                closed_at=bar.ended_at,
                exit_price=record.stop_price,
                exit_reason="STOP",
            )
        elif bar.high_price >= record.target_price:
            closed = replace(
                observed,
                lifecycle_status="CLOSED",
                closed_at=bar.ended_at,
                exit_price=record.target_price,
                exit_reason="TARGET",
            )
        elif (
            bar.ended_at.astimezone(self.market_timezone).time()
            == self.time_exit_time
        ):
            closed = replace(
                observed,
                lifecycle_status="CLOSED",
                closed_at=bar.ended_at,
                exit_price=bar.close_price,
                exit_reason="TIME EXIT",
            )
        else:
            persisted, committed = self._persist(
                observed,
                expected=record,
            )
            records[persisted.paper_order_id] = persisted
            if not committed:
                transitions.append(
                    self._concurrent_transition(record, persisted)
                )
                return
            transitions.append(
                PaperLifecycleTransition(
                    paper_order_id=persisted.paper_order_id,
                    symbol=persisted.symbol,
                    previous_status=record.lifecycle_status,
                    resulting_status=persisted.lifecycle_status,
                    outcome=(
                        "OPEN_METRICS_UPDATED"
                        if extrema_changed
                        else "OPEN_OBSERVATION_RECORDED"
                    ),
                    changed=True,
                )
            )
            return

        persisted, committed = self._persist(
            closed,
            expected=record,
        )
        records[persisted.paper_order_id] = persisted
        if not committed:
            transitions.append(
                self._concurrent_transition(record, persisted)
            )
            return
        transitions.append(
            PaperLifecycleTransition(
                paper_order_id=persisted.paper_order_id,
                symbol=persisted.symbol,
                previous_status=record.lifecycle_status,
                resulting_status=persisted.lifecycle_status,
                outcome=persisted.exit_reason,
                changed=True,
            )
        )

    def _persist(
        self,
        record: WebullPaperOrderRecord,
        *,
        expected: WebullPaperOrderRecord,
    ) -> tuple[WebullPaperOrderRecord, bool]:
        try:
            persisted = self.store.update_if_current(
                record,
                expected_lifecycle_status=(
                    expected.lifecycle_status
                ),
                expected_last_observed_bar_end=(
                    expected.last_observed_bar_end
                ),
            )
            return persisted, True
        except WebullPaperOrderStoreConflictError:
            try:
                current = self.store.load().get(
                    record.paper_order_id
                )
            except WebullPaperOrderStoreError:
                raise PaperLifecycleError(
                    "LIFECYCLE_PERSISTENCE_FAILED"
                ) from None
            if current is None:
                raise PaperLifecycleError(
                    "LIFECYCLE_PERSISTENCE_FAILED"
                )
            return current, False
        except WebullPaperOrderStoreError:
            raise PaperLifecycleError(
                "LIFECYCLE_PERSISTENCE_FAILED"
            ) from None

    @staticmethod
    def _concurrent_transition(
        expected: WebullPaperOrderRecord,
        current: WebullPaperOrderRecord,
    ) -> PaperLifecycleTransition:
        return PaperLifecycleTransition(
            paper_order_id=current.paper_order_id,
            symbol=current.symbol,
            previous_status=expected.lifecycle_status,
            resulting_status=current.lifecycle_status,
            outcome="CONCURRENT_UPDATE",
            changed=False,
        )

    @staticmethod
    def _unchanged_transition(
        record: WebullPaperOrderRecord,
        outcome: str,
    ) -> PaperLifecycleTransition:
        return PaperLifecycleTransition(
            paper_order_id=record.paper_order_id,
            symbol=record.symbol,
            previous_status=record.lifecycle_status,
            resulting_status=record.lifecycle_status,
            outcome=outcome,
            changed=False,
        )
