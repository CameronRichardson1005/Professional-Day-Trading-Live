from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Callable

from .webull_paper_lifecycle import CompletedBar
from .webull_pnl_reconciler import WebullPnlReconciliationResult
from .webull_protective_exit import (
    ACTIVE_ATTEMPT_STATUSES,
    WebullProtectiveExitAttemptRecord,
    WebullProtectiveExitIntent,
    WebullProtectiveExitLedger,
    WebullProtectiveExitLedgerError,
    build_webull_protective_exit_intent,
    build_webull_protective_exit_residual_intent,
)
from .webull_protective_exit_broker import (
    WebullProtectiveBrokerOrderState,
    WebullProtectiveBrokerSnapshot,
    WebullProtectiveExitBrokerError,
    WebullProtectiveExitSandboxBroker,
)
from .webull_protective_exit_ownership import (
    WebullProtectiveExitOwnership,
    WebullProtectiveExitOwnershipError,
    resolve_webull_protective_exit_ownership,
)
from .webull_protective_exit_trigger import (
    ProtectiveExitLevels,
    WebullProtectiveExitTriggerError,
    evaluate_protective_exit,
)


class WebullProtectiveExitManagerError(RuntimeError):
    """A stable, non-sensitive protective-exit manager failure."""


@dataclass(frozen=True)
class WebullProtectiveExitOutcome:
    code: str
    changed: bool
    parent_key: str | None = None
    client_order_id: str | None = None
    attempt_status: str | None = None


_REVIEW_LOCAL_STATUSES = frozenset({
    "BROKER_STATE_UNKNOWN",
    "POSITION_STATE_UNKNOWN",
    "REVIEW_REQUIRED",
})


def _aware(value: datetime) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def _mapped_broker_status(status: str) -> str:
    normalized = str(status).strip().upper()
    if normalized in {"SUBMITTED", "NEW", "WORKING"}:
        return "SUBMITTED"
    if normalized in {
        "PARTIALLY_FILLED",
        "PARTIAL_FILLED",
        "PARTIAL",
    }:
        return "PARTIALLY_FILLED"
    if normalized in {"FILLED", "FINAL_FILLED"}:
        return "FILLED"
    if normalized in {"CANCELLED", "CANCELED", "EXPIRED"}:
        return "CANCELLED"
    if normalized in {"CANCEL_PENDING", "PENDING_CANCEL"}:
        return "CANCEL_PENDING"
    if normalized in {"REJECTED", "FAILED"}:
        return "REJECTED"
    return "BROKER_STATE_UNKNOWN"


class WebullSandboxProtectiveExitManager:
    def __init__(
        self,
        *,
        broker: WebullProtectiveExitSandboxBroker,
        ledger: WebullProtectiveExitLedger,
        clock: Callable[[], datetime],
        whole_symbol_protection: frozenset[str],
        protected_quantities: Mapping[str, float],
        max_snapshot_age_seconds: int = 60,
    ) -> None:
        if str(getattr(broker, "execution_mode", "")).upper() != (
            "SANDBOX"
        ):
            raise WebullProtectiveExitManagerError(
                "SANDBOX_MODE_REQUIRED"
            )
        if (
            isinstance(max_snapshot_age_seconds, bool)
            or not isinstance(max_snapshot_age_seconds, int)
            or max_snapshot_age_seconds <= 0
        ):
            raise WebullProtectiveExitManagerError(
                "EXIT_SNAPSHOT_STALE"
            )
        self.broker = broker
        self.ledger = ledger
        self.clock = clock
        self.whole_symbol_protection = frozenset(
            str(symbol).strip().upper()
            for symbol in whole_symbol_protection
        )
        self.protected_quantities = dict(protected_quantities)
        self.max_snapshot_age_seconds = max_snapshot_age_seconds

    def _now(self) -> datetime:
        value = self.clock()
        if not _aware(value):
            raise WebullProtectiveExitManagerError(
                "EXIT_SNAPSHOT_STALE"
            )
        return value.astimezone(UTC)

    def _require_armed(self) -> None:
        if not bool(
            getattr(self.broker, "management_enabled", False)
        ):
            raise WebullProtectiveExitManagerError(
                "SANDBOX_EXIT_MANAGEMENT_DISABLED"
            )

    def _fresh_snapshot(self) -> WebullProtectiveBrokerSnapshot:
        try:
            snapshot = self.broker.snapshot()
        except WebullProtectiveExitBrokerError:
            raise WebullProtectiveExitManagerError(
                "EXIT_SNAPSHOT_STALE"
            ) from None
        if not _aware(snapshot.observed_at):
            raise WebullProtectiveExitManagerError(
                "EXIT_SNAPSHOT_STALE"
            )
        age = self._now() - snapshot.observed_at.astimezone(UTC)
        if (
            age.total_seconds() < 0
            or age.total_seconds()
            > self.max_snapshot_age_seconds
        ):
            raise WebullProtectiveExitManagerError(
                "EXIT_SNAPSHOT_STALE"
            )
        return snapshot

    @staticmethod
    def _has_open_sell(
        snapshot: WebullProtectiveBrokerSnapshot,
        *,
        symbol: str,
    ) -> bool:
        return any(
            str(order.symbol).strip().upper() == symbol
            and str(order.side).strip().upper() == "SELL"
            for order in snapshot.open_orders
        )

    @staticmethod
    def _levels(
        reconciliation: WebullPnlReconciliationResult,
        *,
        bot_position_id: str,
    ) -> ProtectiveExitLevels:
        state = reconciliation.state
        if state is None:
            raise WebullProtectiveExitManagerError(
                "EXIT_OWNERSHIP_UNVERIFIED"
            )
        trades = [
            trade
            for trade in state.trades
            if trade.trade_key == bot_position_id
        ]
        if len(trades) != 1:
            raise WebullProtectiveExitManagerError(
                "EXIT_OWNERSHIP_UNVERIFIED"
            )
        trade = trades[0]
        if trade.stop_price is None or trade.fibonacci_target is None:
            raise WebullProtectiveExitManagerError(
                "EXIT_LEVELS_UNAVAILABLE"
            )
        return ProtectiveExitLevels(
            stop_price=trade.stop_price,
            target_price=trade.fibonacci_target,
            entry_price=trade.buy_price,
        )

    def _ownership(
        self,
        *,
        reconciliation: WebullPnlReconciliationResult,
        bot_position_id: str,
        snapshot: WebullProtectiveBrokerSnapshot,
    ) -> WebullProtectiveExitOwnership:
        try:
            return resolve_webull_protective_exit_ownership(
                reconciliation=reconciliation,
                bot_position_id=bot_position_id,
                broker_positions=snapshot.positions,
                whole_symbol_protection=(
                    self.whole_symbol_protection
                ),
                protected_quantities=self.protected_quantities,
                now=self._now(),
                max_snapshot_age_seconds=(
                    self.max_snapshot_age_seconds
                ),
            )
        except WebullProtectiveExitOwnershipError as error:
            raise WebullProtectiveExitManagerError(
                str(error)
            ) from None

    @staticmethod
    def _validate_broker_state(
        *,
        attempt: WebullProtectiveExitAttemptRecord,
        state: WebullProtectiveBrokerOrderState,
    ) -> None:
        intent = attempt.intent
        try:
            limit_price = float(state.limit_price)
            filled = float(state.filled_quantity)
        except (TypeError, ValueError):
            raise WebullProtectiveExitManagerError(
                "EXIT_BROKER_MISMATCH"
            ) from None
        if (
            state.client_order_id != intent.client_order_id
            or not str(state.broker_order_id).strip()
            or state.symbol != intent.symbol
            or state.side != "SELL"
            or state.quantity != intent.quantity
            or not math.isfinite(limit_price)
            or abs(limit_price - intent.limit_price) > 0.000001
            or not math.isfinite(filled)
            or filled < attempt.filled_quantity
            or filled > intent.quantity
            or (
                attempt.broker_order_id is not None
                and state.broker_order_id
                != attempt.broker_order_id
            )
            or _mapped_broker_status(state.status)
            == "BROKER_STATE_UNKNOWN"
        ):
            raise WebullProtectiveExitManagerError(
                "EXIT_BROKER_MISMATCH"
            )

    def _mark_broker_mismatch(
        self,
        attempt: WebullProtectiveExitAttemptRecord,
    ) -> None:
        try:
            self.ledger.transition_attempt(
                client_order_id=attempt.client_order_id,
                expected_status=attempt.status,
                resulting_status="BROKER_STATE_UNKNOWN",
                last_error="EXIT_BROKER_MISMATCH",
            )
        except WebullProtectiveExitLedgerError:
            raise WebullProtectiveExitManagerError(
                "EXIT_LEDGER_CONFLICT"
            ) from None

    @staticmethod
    def _validate_position_state(
        *,
        attempt: WebullProtectiveExitAttemptRecord,
        state: WebullProtectiveBrokerOrderState,
        snapshot: WebullProtectiveBrokerSnapshot,
    ) -> None:
        expected = (
            attempt.intent.broker_position_quantity
            - float(state.filled_quantity)
        )
        matches = [
            position
            for position in snapshot.positions
            if str(position.symbol).strip().upper()
            == attempt.intent.symbol
        ]
        if expected <= 0.000001:
            valid = not matches
        elif len(matches) == 1:
            try:
                observed = float(matches[0].quantity)
            except (TypeError, ValueError):
                observed = math.nan
            valid = (
                math.isfinite(observed)
                and observed > 0
                and abs(observed - expected) <= 0.000001
            )
        else:
            valid = False
        if not valid:
            raise WebullProtectiveExitManagerError(
                "EXIT_POSITION_MISMATCH"
            )

    def _mark_position_mismatch(
        self,
        attempt: WebullProtectiveExitAttemptRecord,
    ) -> None:
        try:
            self.ledger.transition_attempt(
                client_order_id=attempt.client_order_id,
                expected_status=attempt.status,
                resulting_status="POSITION_STATE_UNKNOWN",
                last_error="EXIT_POSITION_MISMATCH",
            )
        except WebullProtectiveExitLedgerError:
            raise WebullProtectiveExitManagerError(
                "EXIT_LEDGER_CONFLICT"
            ) from None

    def _lookup_broker_state(
        self,
        attempt: WebullProtectiveExitAttemptRecord,
    ) -> WebullProtectiveBrokerOrderState | None:
        try:
            return self.broker.lookup(attempt.client_order_id)
        except WebullProtectiveExitBrokerError:
            self._mark_broker_mismatch(attempt)
            raise WebullProtectiveExitManagerError(
                "EXIT_BROKER_MISMATCH"
            ) from None

    def _record_broker_state(
        self,
        *,
        attempt: WebullProtectiveExitAttemptRecord,
        state: WebullProtectiveBrokerOrderState,
        reconciled: bool,
        snapshot: WebullProtectiveBrokerSnapshot | None = None,
    ) -> WebullProtectiveExitOutcome:
        try:
            self._validate_broker_state(
                attempt=attempt,
                state=state,
            )
        except WebullProtectiveExitManagerError:
            self._mark_broker_mismatch(attempt)
            raise
        position_snapshot = snapshot or self._fresh_snapshot()
        try:
            self._validate_position_state(
                attempt=attempt,
                state=state,
                snapshot=position_snapshot,
            )
        except WebullProtectiveExitManagerError:
            self._mark_position_mismatch(attempt)
            raise
        resulting_status = _mapped_broker_status(state.status)
        try:
            updated = self.ledger.transition_attempt(
                client_order_id=attempt.client_order_id,
                expected_status=attempt.status,
                resulting_status=resulting_status,
                broker_order_id=state.broker_order_id,
                broker_status=state.status,
                filled_quantity=state.filled_quantity,
                average_fill_price=state.average_fill_price,
                last_reconciled_at=self._now(),
            )
        except WebullProtectiveExitLedgerError:
            raise WebullProtectiveExitManagerError(
                "EXIT_LEDGER_CONFLICT"
            ) from None
        return WebullProtectiveExitOutcome(
            code=(
                "EXIT_RECONCILED"
                if reconciled
                else "EXIT_SUBMITTED"
            ),
            changed=True,
            parent_key=attempt.intent.parent_key,
            client_order_id=attempt.client_order_id,
            attempt_status=updated.status,
        )

    def reconcile_all(
        self,
    ) -> tuple[WebullProtectiveExitOutcome, ...]:
        self._require_armed()
        snapshot = self._fresh_snapshot()
        outcomes: list[WebullProtectiveExitOutcome] = []
        state = self.ledger.load()
        for parent in state.parents:
            if parent.status == "CLOSED":
                continue
            attempt = parent.attempts[-1]
            if attempt.status in _REVIEW_LOCAL_STATUSES:
                outcomes.append(WebullProtectiveExitOutcome(
                    code="EXIT_REVIEW_REQUIRED",
                    changed=False,
                    parent_key=parent.parent_key,
                    client_order_id=attempt.client_order_id,
                    attempt_status=attempt.status,
                ))
                continue
            if attempt.status == "SUBMISSION_UNKNOWN":
                broker_state = self._lookup_broker_state(attempt)
                if broker_state is None:
                    outcomes.append(WebullProtectiveExitOutcome(
                        code="EXIT_SUBMISSION_UNKNOWN",
                        changed=False,
                        parent_key=parent.parent_key,
                        client_order_id=attempt.client_order_id,
                        attempt_status=attempt.status,
                    ))
                    continue
            elif attempt.status in {"PREPARED", "REJECTED", "CANCELLED"}:
                pending_codes = {
                    "PREPARED": "EXIT_PREPARED_PENDING",
                    "REJECTED": "EXIT_REVIEW_REQUIRED",
                    "CANCELLED": "EXIT_RESIDUAL_PENDING",
                }
                outcomes.append(WebullProtectiveExitOutcome(
                    code=pending_codes[attempt.status],
                    changed=False,
                    parent_key=parent.parent_key,
                    client_order_id=attempt.client_order_id,
                    attempt_status=attempt.status,
                ))
                continue
            else:
                broker_state = self._lookup_broker_state(attempt)
                if broker_state is None:
                    resulting = (
                        "SUBMISSION_UNKNOWN"
                        if attempt.status == "SUBMITTING"
                        else "BROKER_STATE_UNKNOWN"
                    )
                    self.ledger.transition_attempt(
                        client_order_id=attempt.client_order_id,
                        expected_status=attempt.status,
                        resulting_status=resulting,
                        last_error=(
                            "EXIT_SUBMISSION_UNKNOWN"
                            if resulting == "SUBMISSION_UNKNOWN"
                            else "EXIT_BROKER_MISMATCH"
                        ),
                    )
                    outcomes.append(WebullProtectiveExitOutcome(
                        code=(
                            "EXIT_SUBMISSION_UNKNOWN"
                            if resulting == "SUBMISSION_UNKNOWN"
                            else "EXIT_REVIEW_REQUIRED"
                        ),
                        changed=True,
                        parent_key=parent.parent_key,
                        client_order_id=attempt.client_order_id,
                        attempt_status=resulting,
                    ))
                    continue
            try:
                self._validate_broker_state(
                    attempt=attempt,
                    state=broker_state,
                )
            except WebullProtectiveExitManagerError:
                self._mark_broker_mismatch(attempt)
                raise
            try:
                self._validate_position_state(
                    attempt=attempt,
                    state=broker_state,
                    snapshot=snapshot,
                )
            except WebullProtectiveExitManagerError:
                self._mark_position_mismatch(attempt)
                raise
            mapped = _mapped_broker_status(broker_state.status)
            unchanged = (
                mapped == attempt.status
                and broker_state.broker_order_id
                == attempt.broker_order_id
                and broker_state.filled_quantity
                == attempt.filled_quantity
                and broker_state.average_fill_price
                == attempt.average_fill_price
            )
            if unchanged:
                outcomes.append(WebullProtectiveExitOutcome(
                    code="ACTIVE_SELL_ALREADY_EXISTS",
                    changed=False,
                    parent_key=parent.parent_key,
                    client_order_id=attempt.client_order_id,
                    attempt_status=attempt.status,
                ))
            else:
                outcomes.append(self._record_broker_state(
                    attempt=attempt,
                    state=broker_state,
                    reconciled=True,
                    snapshot=snapshot,
                ))
        return tuple(outcomes)

    def _reject_pre_submit(
        self,
        attempt: WebullProtectiveExitAttemptRecord,
        code: str,
    ) -> None:
        self.ledger.transition_attempt(
            client_order_id=attempt.client_order_id,
            expected_status="PREPARED",
            resulting_status="REJECTED",
            last_error=code,
        )
        raise WebullProtectiveExitManagerError(code)

    def _submit_prepared(
        self,
        *,
        attempt: WebullProtectiveExitAttemptRecord,
        reconciliation: WebullPnlReconciliationResult,
        bot_position_id: str,
        success_code: str,
    ) -> WebullProtectiveExitOutcome:
        intent = attempt.intent
        fresh_snapshot = self._fresh_snapshot()
        if self._has_open_sell(
            fresh_snapshot,
            symbol=intent.symbol,
        ):
            self._reject_pre_submit(
                attempt,
                "ACTIVE_SELL_ALREADY_EXISTS",
            )
        try:
            fresh_ownership = self._ownership(
                reconciliation=reconciliation,
                bot_position_id=bot_position_id,
                snapshot=fresh_snapshot,
            )
        except WebullProtectiveExitManagerError as error:
            self._reject_pre_submit(attempt, str(error))
        if (
            fresh_ownership.symbol != intent.symbol
            or fresh_ownership.safe_exit_quantity < intent.quantity
            or fresh_ownership.bot_remaining_quantity
            != intent.bot_remaining_quantity
            or fresh_ownership.protected_quantity
            != intent.protected_quantity
            or fresh_ownership.broker_position_quantity
            != intent.broker_position_quantity
        ):
            self._reject_pre_submit(
                attempt,
                "EXIT_POSITION_MISMATCH",
            )
        submitting = self.ledger.transition_attempt(
            client_order_id=attempt.client_order_id,
            expected_status="PREPARED",
            resulting_status="SUBMITTING",
        )
        try:
            broker_state = self.broker.place(intent)
        except WebullProtectiveExitBrokerError as error:
            if error.ambiguous:
                self.ledger.transition_attempt(
                    client_order_id=intent.client_order_id,
                    expected_status="SUBMITTING",
                    resulting_status="SUBMISSION_UNKNOWN",
                    last_error="EXIT_SUBMISSION_UNKNOWN",
                )
                raise WebullProtectiveExitManagerError(
                    "EXIT_SUBMISSION_UNKNOWN"
                ) from None
            self.ledger.transition_attempt(
                client_order_id=intent.client_order_id,
                expected_status="SUBMITTING",
                resulting_status="REJECTED",
                last_error="EXIT_SUBMISSION_REJECTED",
            )
            raise WebullProtectiveExitManagerError(
                "EXIT_SUBMISSION_REJECTED"
            ) from None
        outcome = self._record_broker_state(
            attempt=submitting,
            state=broker_state,
            reconciled=False,
        )
        return replace(outcome, code=success_code)

    def prepare_residual(
        self,
        *,
        parent_key: str,
        reconciliation: WebullPnlReconciliationResult,
        latest_completed_bar: CompletedBar,
    ) -> WebullProtectiveExitOutcome:
        self._require_armed()
        state = self.ledger.load()
        matches = [
            parent
            for parent in state.parents
            if parent.parent_key == parent_key
        ]
        if len(matches) != 1:
            raise WebullProtectiveExitManagerError(
                "EXIT_REVIEW_REQUIRED"
            )
        parent = matches[0]
        latest = parent.attempts[-1]
        if (
            parent.status != "ACTIVE"
            or latest.status != "CANCELLED"
            or parent.bot_remaining_quantity <= 0
            or latest_completed_bar.symbol != parent.symbol
            or latest_completed_bar.ended_at > self._now()
        ):
            raise WebullProtectiveExitManagerError(
                "EXIT_REVIEW_REQUIRED"
            )
        snapshot = self._fresh_snapshot()
        if self._has_open_sell(snapshot, symbol=parent.symbol):
            raise WebullProtectiveExitManagerError(
                "ACTIVE_SELL_ALREADY_EXISTS"
            )
        ownership = self._ownership(
            reconciliation=reconciliation,
            bot_position_id=parent.bot_position_id,
            snapshot=snapshot,
        )
        if (
            abs(
                ownership.bot_remaining_quantity
                - parent.bot_remaining_quantity
            )
            > 0.000001
        ):
            raise WebullProtectiveExitManagerError(
                "EXIT_POSITION_MISMATCH"
            )
        quantity = math.floor(min(
            parent.bot_remaining_quantity,
            ownership.safe_exit_quantity,
        ))
        if quantity <= 0:
            raise WebullProtectiveExitManagerError(
                "EXIT_POSITION_MISMATCH"
            )
        intent = build_webull_protective_exit_residual_intent(
            original_intent=parent.attempts[0].intent,
            ownership=ownership,
            pricing_bar=latest_completed_bar,
            attempt_index=parent.current_attempt_index + 1,
            cumulative_filled_quantity=(
                parent.cumulative_filled_quantity
            ),
            quantity=quantity,
            created_at=self._now(),
        )
        try:
            attempt = self.ledger.add_residual_attempt(
                intent,
                expected_generation=state.generation,
            )
        except WebullProtectiveExitLedgerError as error:
            raise WebullProtectiveExitManagerError(
                str(error)
            ) from None
        return self._submit_prepared(
            attempt=attempt,
            reconciliation=reconciliation,
            bot_position_id=parent.bot_position_id,
            success_code="EXIT_RESIDUAL_SUBMITTED",
        )

    def process(
        self,
        *,
        reconciliation: WebullPnlReconciliationResult,
        bot_position_id: str,
        completed_bar: CompletedBar,
    ) -> WebullProtectiveExitOutcome:
        self._require_armed()
        reconciled = self.reconcile_all()
        if reconciled:
            for outcome in reconciled:
                if (
                    outcome.changed
                    and outcome.attempt_status != "CANCELLED"
                ):
                    return outcome
            refreshed = self.ledger.load()
            cancelled_parent = next(
                (
                    parent
                    for parent in refreshed.parents
                    if parent.status == "ACTIVE"
                    and parent.attempts[-1].status == "CANCELLED"
                    and parent.bot_remaining_quantity > 0
                ),
                None,
            )
            if cancelled_parent is not None:
                return self.prepare_residual(
                    parent_key=cancelled_parent.parent_key,
                    reconciliation=reconciliation,
                    latest_completed_bar=completed_bar,
                )
            prepared_parent = next(
                (
                    parent
                    for parent in refreshed.parents
                    if parent.status == "ACTIVE"
                    and parent.attempts[-1].status == "PREPARED"
                ),
                None,
            )
            if prepared_parent is not None:
                return self._submit_prepared(
                    attempt=prepared_parent.attempts[-1],
                    reconciliation=reconciliation,
                    bot_position_id=(
                        prepared_parent.bot_position_id
                    ),
                    success_code="EXIT_SUBMITTED",
                )
            return reconciled[0]
        snapshot = self._fresh_snapshot()
        selected_id = str(bot_position_id).strip()
        ownership = self._ownership(
            reconciliation=reconciliation,
            bot_position_id=selected_id,
            snapshot=snapshot,
        )
        if self._has_open_sell(snapshot, symbol=ownership.symbol):
            raise WebullProtectiveExitManagerError(
                "ACTIVE_SELL_ALREADY_EXISTS"
            )
        ledger_state = self.ledger.load()
        watermark = next(
            (
                item.last_evaluated_bar_end
                for item in ledger_state.watermarks
                if item.bot_position_id == selected_id
            ),
            None,
        )
        try:
            trigger = evaluate_protective_exit(
                symbol=ownership.symbol,
                levels=self._levels(
                    reconciliation,
                    bot_position_id=selected_id,
                ),
                bar=completed_bar,
                last_evaluated_bar_end=watermark,
                now=self._now(),
            )
        except WebullProtectiveExitTriggerError as error:
            raise WebullProtectiveExitManagerError(
                str(error)
            ) from None
        if trigger.reason == "NO_EXIT":
            try:
                self.ledger.record_no_exit_bar(
                    bot_position_id=selected_id,
                    symbol=ownership.symbol,
                    bar_ended_at=completed_bar.ended_at,
                    expected_generation=ledger_state.generation,
                )
            except WebullProtectiveExitLedgerError as error:
                raise WebullProtectiveExitManagerError(
                    str(error)
                ) from None
            return WebullProtectiveExitOutcome(
                code="NO_EXIT",
                changed=True,
            )
        intent = build_webull_protective_exit_intent(
            ownership=ownership,
            trigger=trigger,
            attempt_index=0,
            cumulative_filled_quantity=0,
            created_at=self._now(),
        )
        try:
            _, attempt = self.ledger.create_parent_and_attempt(
                intent,
                expected_generation=ledger_state.generation,
            )
        except WebullProtectiveExitLedgerError as error:
            raise WebullProtectiveExitManagerError(
                str(error)
            ) from None
        return self._submit_prepared(
            attempt=attempt,
            reconciliation=reconciliation,
            bot_position_id=selected_id,
            success_code="EXIT_SUBMITTED",
        )
