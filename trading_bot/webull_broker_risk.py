from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
import math
import os
from typing import Callable
from zoneinfo import ZoneInfo

from .webull_pnl_ledger import WebullPnlLedgerState
from .webull_pnl_reconciler import WebullPnlReconciliationResult


_EASTERN = ZoneInfo("America/New_York")


class WebullBrokerRiskError(RuntimeError):
    pass


@dataclass(frozen=True)
class WebullBrokerRiskDecision:
    allowed: bool
    reason: str
    trading_date: str
    verified_at: datetime | None
    generation: int | None
    daily_realized_pnl: float | None
    current_unrealized_pnl: float | None
    marked_pnl: float | None
    max_daily_loss: float | None
    remaining_daily_loss: float | None


@dataclass(frozen=True)
class WebullBrokerRiskValidation:
    is_valid: bool
    allowed: bool
    reason: str


_BLOCKED_BROKER_RISK_REASONS = frozenset({
    "BROKER_DAILY_LOSS_LIMIT_REACHED",
    "BROKER_RISK_RECONCILIATION_FAILED",
    "BROKER_RISK_RESULT_INVALID",
    "BROKER_RISK_STATE_MISSING",
    "BROKER_RISK_DATE_MISMATCH",
    "BROKER_RISK_CLOCK_INVALID",
    "BROKER_RISK_TIMESTAMP_FUTURE",
    "BROKER_RISK_STALE",
    "BROKER_RISK_UNREALIZED_PNL_MISSING",
    "BROKER_RISK_NUMERIC_INVALID",
    "INVALID_WEBULL_MAX_DAILY_LOSS",
})


def validate_webull_broker_risk_decision(
    *,
    decision: object,
    now: object,
) -> WebullBrokerRiskValidation:
    """Return sanitized execution authority for a broker-risk decision."""
    invalid = WebullBrokerRiskValidation(
        is_valid=False,
        allowed=False,
        reason="BROKER_RISK_RESULT_INVALID",
    )

    if not isinstance(decision, WebullBrokerRiskDecision):
        return invalid

    if decision.allowed is False:
        if (
            isinstance(decision.reason, str)
            and decision.reason in _BLOCKED_BROKER_RISK_REASONS
        ):
            return WebullBrokerRiskValidation(
                is_valid=True,
                allowed=False,
                reason=decision.reason,
            )
        return invalid

    try:
        valid_allowed_decision = (
            decision.allowed is True
            and decision.reason == "BROKER_RISK_APPROVED"
            and _aware_datetime(now)
            and _aware_datetime(decision.verified_at)
        )
    except Exception:
        return invalid
    if not valid_allowed_decision:
        return invalid

    try:
        trading_date = date.fromisoformat(
            decision.trading_date
        )
    except (TypeError, ValueError):
        return invalid

    try:
        now_date = now.astimezone(_EASTERN).date()
        verified_date = decision.verified_at.astimezone(
            _EASTERN
        ).date()
    except Exception:
        return invalid
    if trading_date != now_date or verified_date != now_date:
        return WebullBrokerRiskValidation(
            is_valid=False,
            allowed=False,
            reason="BROKER_RISK_DATE_MISMATCH",
        )

    try:
        age_seconds = (
            now.astimezone(UTC)
            - decision.verified_at.astimezone(UTC)
        ).total_seconds()
    except Exception:
        return invalid
    if age_seconds < 0:
        return WebullBrokerRiskValidation(
            is_valid=False,
            allowed=False,
            reason="BROKER_RISK_TIMESTAMP_FUTURE",
        )
    if age_seconds > 60:
        return WebullBrokerRiskValidation(
            is_valid=False,
            allowed=False,
            reason="BROKER_RISK_STALE",
        )

    try:
        if (
            isinstance(decision.generation, bool)
            or not isinstance(decision.generation, int)
            or decision.generation <= 0
        ):
            raise ValueError("invalid generation")
        daily_realized_pnl = _finite_number(
            decision.daily_realized_pnl
        )
        current_unrealized_pnl = _finite_number(
            decision.current_unrealized_pnl
        )
        marked_pnl = _finite_number(decision.marked_pnl)
        max_daily_loss = _finite_number(
            decision.max_daily_loss
        )
        remaining_daily_loss = _finite_number(
            decision.remaining_daily_loss
        )
        if max_daily_loss <= 0:
            raise ValueError("invalid loss limit")
        if marked_pnl != round(
            daily_realized_pnl + current_unrealized_pnl,
            2,
        ):
            raise ValueError("inconsistent marked pnl")
        if remaining_daily_loss != round(
            max(max_daily_loss + marked_pnl, 0),
            2,
        ):
            raise ValueError("inconsistent remaining loss")
        if marked_pnl <= -max_daily_loss:
            raise ValueError("loss limit reached")
    except Exception:
        return invalid

    return WebullBrokerRiskValidation(
        is_valid=True,
        allowed=True,
        reason="BROKER_RISK_APPROVED",
    )


def configured_webull_max_daily_loss() -> float:
    raw = os.getenv("WEBULL_MAX_DAILY_LOSS", "50.00")
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as error:
        raise WebullBrokerRiskError("INVALID_WEBULL_MAX_DAILY_LOSS") from error
    if not math.isfinite(value) or value <= 0:
        raise WebullBrokerRiskError("INVALID_WEBULL_MAX_DAILY_LOSS")
    return round(value, 2)


class WebullBrokerDailyLossGate:
    def __init__(
        self, *, reconciler, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        max_snapshot_age_seconds: float = 60, max_daily_loss: float | None = None,
    ) -> None:
        self.reconciler = reconciler
        self.clock = clock
        self.max_snapshot_age_seconds = max_snapshot_age_seconds
        self.max_daily_loss = max_daily_loss

    @staticmethod
    def _blocked(
        *, reason: str, target_date: str, max_daily_loss: float | None = None,
    ) -> WebullBrokerRiskDecision:
        return WebullBrokerRiskDecision(
            False, reason, target_date, None, None, None, None, None,
            max_daily_loss, None,
        )

    def evaluate(self, *, target_date: str) -> WebullBrokerRiskDecision:
        try:
            result = self.reconciler.reconcile(
                target_date=target_date, final_mark=False,
            )
        except Exception:
            return self._blocked(
                reason="BROKER_RISK_RECONCILIATION_FAILED", target_date=target_date,
            )
        try:
            max_daily_loss = (
                configured_webull_max_daily_loss()
                if self.max_daily_loss is None else float(self.max_daily_loss)
            )
            if not math.isfinite(max_daily_loss) or max_daily_loss <= 0:
                raise WebullBrokerRiskError("INVALID_WEBULL_MAX_DAILY_LOSS")
            max_daily_loss = round(max_daily_loss, 2)
        except (TypeError, ValueError, OverflowError, WebullBrokerRiskError):
            return self._blocked(
                reason="INVALID_WEBULL_MAX_DAILY_LOSS", target_date=target_date,
            )
        if not isinstance(result, WebullPnlReconciliationResult):
            return self._blocked(
                reason="BROKER_RISK_RESULT_INVALID", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        if result.verified is False and result.outcome == "REVIEW_REQUIRED":
            return self._blocked(
                reason="BROKER_RISK_RECONCILIATION_FAILED", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        if result.verified is not True or result.outcome != "VERIFIED":
            return self._blocked(
                reason="BROKER_RISK_RESULT_INVALID", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        if result.state is None:
            return self._blocked(
                reason="BROKER_RISK_STATE_MISSING", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        if not isinstance(result.state, WebullPnlLedgerState):
            return self._blocked(
                reason="BROKER_RISK_RESULT_INVALID", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        if not _aware_datetime(result.observed_at):
            return self._blocked(
                reason="BROKER_RISK_RESULT_INVALID", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        try:
            target = date.fromisoformat(target_date)
        except (TypeError, ValueError):
            return self._blocked(
                reason="BROKER_RISK_DATE_MISMATCH", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        try:
            now = self.clock()
        except Exception:
            return self._blocked(
                reason="BROKER_RISK_CLOCK_INVALID", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        if not _aware_datetime(now):
            return self._blocked(
                reason="BROKER_RISK_CLOCK_INVALID", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        if now.astimezone(_EASTERN).date() != target:
            return self._blocked(
                reason="BROKER_RISK_DATE_MISMATCH", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        try:
            max_snapshot_age_seconds = _finite_number(self.max_snapshot_age_seconds)
            if max_snapshot_age_seconds < 0:
                raise ValueError("negative snapshot age")
            max_snapshot_age_seconds = min(max_snapshot_age_seconds, 60.0)
        except (TypeError, ValueError, OverflowError):
            return self._blocked(
                reason="BROKER_RISK_RESULT_INVALID", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        age = now.astimezone(UTC) - result.observed_at.astimezone(UTC)
        if age.total_seconds() < 0:
            return self._blocked(
                reason="BROKER_RISK_TIMESTAMP_FUTURE", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        if age.total_seconds() > max_snapshot_age_seconds:
            return self._blocked(
                reason="BROKER_RISK_STALE", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        state = result.state
        if (
            isinstance(state.generation, bool)
            or not isinstance(state.generation, int)
            or state.generation <= 0
            or not _aware_datetime(state.verified_at)
        ):
            return self._blocked(
                reason="BROKER_RISK_RESULT_INVALID", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        daily_realized_pnl = 0.0
        current_unrealized_pnl = 0.0
        try:
            for match in state.realized_matches:
                realized = _finite_number(match.gross_realized_pnl)
                if not _aware_datetime(match.sell_time):
                    raise ValueError("invalid sell time")
                if match.sell_time.astimezone(_EASTERN).date() == target:
                    daily_realized_pnl += realized
            for trade in state.trades:
                if trade.status not in {"OPEN", "PARTIALLY CLOSED"}:
                    continue
                if trade.market_price is None or trade.gross_unrealized_pnl is None:
                    return self._blocked(
                        reason="BROKER_RISK_UNREALIZED_PNL_MISSING",
                        target_date=target_date, max_daily_loss=max_daily_loss,
                    )
                _finite_number(trade.market_price)
                current_unrealized_pnl += _finite_number(trade.gross_unrealized_pnl)
        except (TypeError, ValueError, OverflowError):
            return self._blocked(
                reason="BROKER_RISK_NUMERIC_INVALID", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        try:
            daily_realized_pnl = _finite_number(
                round(_finite_number(daily_realized_pnl), 2)
            )
            current_unrealized_pnl = _finite_number(
                round(_finite_number(current_unrealized_pnl), 2)
            )
            marked_pnl = _finite_number(
                round(
                    _finite_number(
                        daily_realized_pnl + current_unrealized_pnl
                    ),
                    2,
                )
            )
            remaining_daily_loss = _finite_number(
                round(
                    max(
                        _finite_number(max_daily_loss + marked_pnl),
                        0.0,
                    ),
                    2,
                )
            )
        except (TypeError, ValueError, OverflowError):
            return self._blocked(
                reason="BROKER_RISK_NUMERIC_INVALID", target_date=target_date,
                max_daily_loss=max_daily_loss,
            )
        allowed = marked_pnl > -max_daily_loss
        return WebullBrokerRiskDecision(
            allowed,
            "BROKER_RISK_APPROVED" if allowed else "BROKER_DAILY_LOSS_LIMIT_REACHED",
            target_date,
            result.observed_at,
            state.generation,
            daily_realized_pnl,
            current_unrealized_pnl,
            marked_pnl,
            max_daily_loss,
            remaining_daily_loss,
        )


def _aware_datetime(value: object) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def _finite_number(value: object) -> float:
    if isinstance(value, bool):
        raise ValueError("boolean is not a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite number")
    return number
