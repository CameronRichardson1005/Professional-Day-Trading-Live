# Webull Broker Daily-Loss Gate Design

## Goal

Add a fail-closed, read-only Webull risk gate that refreshes broker truth immediately before an approved proposal can become a paper order or reach the future live-order submission boundary. The gate counts realized and current unrealized profit and loss across the entire verified Webull account and blocks new entries at a configurable daily-loss limit.

This increment does not place, replace, modify, or cancel a broker order. Real Webull submission remains disabled and the trading kill switch remains active.

## Scope Decisions

- The default maximum daily loss is `$50.00` per New York trading date.
- `WEBULL_MAX_DAILY_LOSS` may override the limit with a finite positive dollar value.
- Daily risk equals today's whole-account gross realized P&L plus current whole-account gross unrealized P&L.
- Protected personal holdings count toward the gate because the selected policy covers the entire Webull account.
- A broker snapshot must be no more than 60 seconds old when evaluated.
- Informational previews and approval-ticket creation/confirmation remain available while blocked.
- Approval consumption, local paper-order creation, and any future live-order submission require an allowed broker-risk decision.
- The gate is entry-only. It must never prevent a protective reduce-only exit.

## Existing Components

`WebullPnlReconciler` already acquires complete read-only Webull order and position truth, validates pagination and broker identities, reconstructs FIFO lots, compares calculated inventory with broker positions, and commits only a verified ledger generation. A failed reconciliation preserves the last verified ledger but returns `verified=False`. Extend `WebullPnlReconciliationResult` with optional `observed_at`: every successful reconciliation sets it to the current broker snapshot time, even when unchanged economic state reuses the prior durable generation; failed reconciliation sets it to `None`.

`WebullApprovalQueue` already performs the final proposal fingerprint, kill-switch, submission-enabled, account, and exposure checks before consuming an approval. `WebullPaperOrderService` already checks local paper cash and daily risk before calling the paper-approval claim.

The new gate composes these existing boundaries. It does not create another P&L ledger, broker client, approval store, or order source.

## Architecture

Create `trading_bot/webull_broker_risk.py` with three public units:

1. `configured_webull_max_daily_loss() -> float`
   - Reads `WEBULL_MAX_DAILY_LOSS`, defaulting to `50.00`.
   - Accepts only a finite positive value and rounds to two decimals.
   - Raises `WebullBrokerRiskError("INVALID_WEBULL_MAX_DAILY_LOSS")` for malformed, infinite, zero, or negative configured values. An unset variable uses the default. The caller converts invalid configuration to a blocked decision; it never falls back to zero or infinity.

2. `WebullBrokerRiskDecision`
   - Immutable fields: `allowed`, `reason`, `trading_date`, `verified_at`, `generation`, `daily_realized_pnl`, `current_unrealized_pnl`, `marked_pnl`, `max_daily_loss`, and `remaining_daily_loss`.
   - A blocked decision may omit unverified numeric or generation fields with `None`; missing truth is never represented as zero.
   - It carries no account identifier, credentials, approval token, broker payload, or raw exception text.

3. `WebullBrokerDailyLossGate`
   - Constructed with a `WebullPnlReconciler`, a timezone-aware clock, maximum snapshot age defaulting to exactly 60 seconds, and an optional explicit maximum loss for tests.
   - Exposes `evaluate(*, target_date: str) -> WebullBrokerRiskDecision`.
   - Calls `reconciler.reconcile(target_date=target_date, final_mark=False)` on every evaluation. No prior allowed decision is cached or reused.
   - Converts all acquisition, calculation, ledger, and configuration failures to stable blocked reasons.

## P&L Calculation

The trading date is parsed from `target_date` and evaluated in `America/New_York`. The caller's clock must be timezone-aware, and its New York date must equal `target_date`.

An evaluation is eligible only when reconciliation returns `verified=True`, `outcome="VERIFIED"`, a non-`None` state, and a non-`None` broker-derived `result.observed_at`. The state generation must be positive. Durable `state.verified_at` continues to identify the generation's last economic change and is not used as proof of the current read's freshness.

Freshness is computed as `now_utc - result.observed_at`:

- negative age blocks with `BROKER_RISK_TIMESTAMP_FUTURE`;
- age greater than 60 seconds blocks with `BROKER_RISK_STALE`;
- age from zero through exactly 60 seconds is eligible.

Today's realized P&L is the sum of `gross_realized_pnl` from every verified realized match whose `sell_time`, converted to New York, falls on `target_date`. This includes gains and losses from positions opened on prior dates.

Current unrealized P&L is the sum of `gross_unrealized_pnl` for every `OPEN` or `PARTIALLY CLOSED` trade in the complete verified state. Any open/partial trade with missing market price or missing unrealized P&L blocks with `BROKER_RISK_UNREALIZED_PNL_MISSING`; it is never treated as zero. Closed trades contribute no unrealized P&L.

Values must be finite. Realized, unrealized, and marked totals are rounded to two decimals:

```text
marked_pnl = daily_realized_pnl + current_unrealized_pnl
remaining_daily_loss = max(max_daily_loss + marked_pnl, 0.00)
```

The decision is blocked with `BROKER_DAILY_LOSS_LIMIT_REACHED` when `marked_pnl <= -max_daily_loss`. Otherwise it is allowed with `BROKER_RISK_APPROVED`.

The calculation intentionally covers every Webull order and position accepted by the existing reconciler, including protected personal holdings. A broker-position mismatch, unmatched sell inventory, ambiguous fill, or incomplete history prevents a verified result and therefore blocks execution.

## Fail-Closed Outcomes

The public decision reasons are an allowlist:

- `BROKER_RISK_APPROVED`
- `BROKER_DAILY_LOSS_LIMIT_REACHED`
- `BROKER_RISK_RECONCILIATION_FAILED`
- `BROKER_RISK_RESULT_INVALID`
- `BROKER_RISK_STATE_MISSING`
- `BROKER_RISK_DATE_MISMATCH`
- `BROKER_RISK_CLOCK_INVALID`
- `BROKER_RISK_TIMESTAMP_FUTURE`
- `BROKER_RISK_STALE`
- `BROKER_RISK_UNREALIZED_PNL_MISSING`
- `BROKER_RISK_NUMERIC_INVALID`
- `INVALID_WEBULL_MAX_DAILY_LOSS`

Raw broker, ledger, HTTP, account, or exception text is never embedded in the decision. The existing reconciliation status may continue reporting its own sanitized diagnostic code.

The last verified ledger remains available for reporting after a failure, but a failed or stale evaluation cannot authorize an approval claim. Restart does not weaken this rule because the first post-restart claim performs a new reconciliation.

## Approval and Paper-Order Integration

Add a small protocol or explicit decision parameter at the approval boundary so `claim_for_submission` and `claim_for_paper_submission` require a `WebullBrokerRiskDecision` with `allowed=True` and `reason="BROKER_RISK_APPROVED"`. Missing, malformed, stale, or blocked decisions raise `WebullApprovalError("BROKER_RISK_CHECK_FAILED:<reason>")` before the approval record is consumed.

`WebullPaperOrderService` receives a broker-risk gate dependency. Its order is exact:

1. Load and validate preview, approval inputs, duplicate idempotency state, and current paper ledger.
2. Evaluate existing local paper cash/risk rules.
3. Evaluate the fresh broker daily-loss gate for the submitted New York date.
4. Read the current account snapshot.
5. Claim the approval with the allowed broker-risk decision.
6. Persist the paper order using the existing rollback behavior.

If step 3 blocks or errors, no account mutation occurs, the approval remains approved and unconsumed, and no paper-order record is written.

`TradingBot.submit_webull_paper_order` builds the gate from the existing read-only P&L reconciler and injects it into the paper service. Tests may inject a deterministic gate. The future live-order service must call the same gate and pass its allowed decision to `claim_for_submission`; the approval queue alone cannot synthesize or bypass a decision.

Preview generation, `request_webull_approval`, and `confirm_webull_approval` do not invoke the gate. This preserves informational signals and lets the operator approve intent while still preventing execution against unsafe broker truth.

## Protective Exit Separation

This entry gate must not be reused to block SELL orders that only reduce an existing long position. Protective exit handling is a separate increment with its own durable state and review. No reduce-only exit capability is added here.

## Configuration and Reporting

Add `WEBULL_MAX_DAILY_LOSS` to configuration with a default of `50.00`. Do not reuse `WEBULL_PAPER_MAX_DAILY_LOSS`: the existing variable continues to govern local paper-portfolio simulation, while the new variable governs verified whole-account broker loss.

Operator output and dashboards may show the sanitized reason, verified time, realized P&L, unrealized P&L, marked P&L, configured limit, and remaining loss capacity. They must not expose account identifiers or imply that broker submission is enabled.

## Concurrency and Idempotency

Each execution attempt gets one gate evaluation and one resulting decision. The existing reconciliation ledger compare-and-swap protects concurrent refreshes. A reconciliation generation conflict blocks the affected attempt; it does not retry automatically or reuse another process's prior allowed decision.

An allowed decision is valid only for the immediate claim call that received it. It is not persisted as reusable authority. Existing proposal fingerprints, duplicate approval checks, paper idempotency keys, and approval-store locks remain unchanged.

## Testing Strategy

Use strict red-green-refactor. Every production behavior begins with a focused failing regression.

Focused gate tests prove:

- the default and configured `$50.00` limit;
- invalid configuration blocks without a numeric fallback;
- realized P&L uses the New York SELL date;
- prior-day buys closed today contribute today's realized P&L;
- all open and partial positions contribute current unrealized P&L;
- protected/unmatched account truth cannot be silently excluded;
- gains offset losses in the marked total;
- exactly `-$50.00` blocks and `-$49.99` allows;
- exactly 60 seconds old allows and more than 60 seconds blocks;
- future, naive, wrong-date, missing-state, invalid-result, non-finite, missing-price, mismatch, incomplete-history, and reconciliation failures block with stable codes;
- every call performs a new reconciliation and restart cannot reuse an allowed decision.

Approval and service tests prove:

- both approval claim methods reject a missing or blocked decision before consumption;
- a valid allowed decision does not weaken existing kill-switch, submission-enabled, fingerprint, account, or exposure checks;
- paper submission evaluates broker risk before consuming approval or writing the order;
- a blocked paper submission leaves the approval reusable and the paper ledger unchanged;
- informational previews and approval creation/confirmation still work while the execution gate would block.

The readiness test composes the real local P&L ledger, reconciler, approval queue, preview store, paper-order service, and paper-order store with fake read-only broker/account boundaries. It proves a fresh safe account permits exactly one local paper order, a whole-account loss at the boundary blocks another without consuming approval, and no broker mutation interface is reachable.

Run affected suites, then the complete suite. Explicitly assert:

```text
WEBULL_ORDER_SUBMISSION_ENABLED=False
WEBULL_TRADING_KILL_SWITCH=True
```

No runtime ledger, `.env`, credential, approval token, account identifier, log, or raw broker response may be staged or committed.

## Acceptance Criteria

The increment is complete when:

1. Every paper or future live approval claim requires a fresh allowed broker-risk decision.
2. The decision covers whole-account realized plus unrealized P&L for the New York date.
3. The default limit is `$50.00`, and equality blocks.
4. Broker truth older than 60 seconds, in the future, incomplete, mismatched, unavailable, or numerically invalid blocks execution.
5. A blocked attempt preserves the approval and writes no order.
6. Informational previews and approval creation/confirmation remain available.
7. Protective reduce-only exits are not blocked by this entry gate.
8. Restart and concurrent refreshes cannot reuse stale authorization.
9. Live submission stays disabled and the kill switch stays active.
10. Focused, integration, readiness, and full-suite verification pass without sensitive or runtime artifacts in the commit.

## Non-Goals

- Enabling live Webull submission.
- Placing, replacing, modifying, or cancelling broker orders.
- Implementing protective exits in this increment.
- Continuous polling, streaming, or a background risk daemon.
- Using Google Sheets as a risk input.
- Commission, fee, tax, short, option, or non-equity accounting without explicit verified broker data.
- Treating the last verified ledger as current authorization after a failed refresh.
