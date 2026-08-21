# Paper Lifecycle Readiness Design

Date: 2026-08-21

Status: Approved for specification review

## Purpose

Add a deterministic local paper-order lifecycle engine so the bot can prove the complete path from an approved preview through simulated execution and realized P&L before any real-order capability is considered.

The engine is a readiness and research component. It never places, replaces, modifies, or cancels a broker order and never treats Google Sheets as an executable input.

## Safety Invariants

- `WEBULL_ORDER_SUBMISSION_ENABLED` remains hard-coded to `False`.
- `WEBULL_TRADING_KILL_SWITCH` remains hard-coded to `True`.
- Only completed market bars may change lifecycle state.
- Every transition is validated and persisted atomically before later processing.
- Reprocessing the same bars or restarting the process cannot duplicate an entry or exit.
- Runtime state, credentials, account identifiers, approval tokens, and raw broker payloads are never committed.

## Existing Context

The repository already provides preview persistence, one-time approval, local paper-order creation, a validated atomic paper-order store, portfolio reporting, daily performance, analytics, and P&L calculations. It also stores lifecycle fields for `ENTRY PENDING`, `OPEN`, and `CLOSED` records.

The missing component is production code that applies market observations to those lifecycle states. Current tests create filled and closed records directly, so they do not prove that a submitted paper order can progress safely through its real local workflow.

## Chosen Approach

Add a focused `WebullPaperLifecycleTracker` that accepts already-completed normalized bars and updates existing paper-order records. It owns transition decisions but delegates validation and durable persistence to `WebullPaperOrderStore`.

This keeps simulated execution separate from strategy selection, approvals, broker APIs, and reporting. It also makes lifecycle behavior deterministic and testable without a network connection.

Rejected alternatives:

1. Updating lifecycle fields directly inside `TradingBot` would mix orchestration, market-data rules, and persistence.
2. Deriving paper fills from broker order status would blur the boundary between local simulation and real broker state.
3. Letting reports infer fills from price history would make lifecycle state non-durable and could change historical results after restart.

## Components

### Completed Bar

Add a small immutable normalized bar value containing:

- symbol;
- start and end timestamps in UTC;
- open, high, low, and close prices.

Validation requires timezone-aware timestamps, `end > start`, finite positive prices, `high >= max(open, close)`, and `low <= min(open, close)`. The tracker rejects incomplete or malformed bars before loading or changing order state.

### Lifecycle Tracker

Add `trading_bot/webull_paper_lifecycle.py` with a public operation that processes a deterministic sequence of completed bars for one or more persisted paper orders.

The tracker:

- loads the current store once per processing batch;
- sorts bars by end time and symbol;
- ignores bars ending before an order was submitted;
- applies only allowed forward transitions;
- persists each changed record through the existing validated store;
- returns structured transition results for logging and readiness checks;
- performs no account, approval, preview, or broker mutation calls.

### State Transitions

`ENTRY PENDING → OPEN` occurs when a completed bar trades at or below the BUY limit price. The simulated fill price is the limit price. Using the requested limit avoids optimistic price improvement in readiness evidence.

`OPEN → CLOSED` occurs for one of three reasons:

- `STOP`: the completed bar trades at or below the stored stop price;
- `TARGET`: the completed bar trades at or above the stored target price;
- `TIME EXIT`: the configured final completed bar for the New York session is reached without a target or stop.

The stop and target are evaluated only on bars after the bar that created the entry. This prevents assuming an unknowable intrabar sequence on the entry bar.

If a later bar touches both stop and target, `STOP` wins. This conservative rule avoids optimistic results when OHLC data cannot reveal which level traded first.

The simulated exit price is the stored stop for `STOP`, the stored target for `TARGET`, and the completed bar close for `TIME EXIT`.

`CLOSED` is terminal. Reprocessing any bar leaves it unchanged.

### Performance Values

On entry, the tracker persists:

- `filled_at` as the completed bar end time;
- `fill_price`;
- initial highest and lowest observed prices;
- lifecycle status `OPEN`.

While open, each later completed bar updates highest price, lowest price, MFE, and MAE. On exit, it also persists:

- `closed_at` as the completed bar end time;
- exit price and reason;
- realized P&L as `(exit price - fill price) × quantity`;
- return percentage from fill price to exit price;
- lifecycle status `CLOSED`.

All stored numeric values follow the existing store's rounding and validation rules. Fees remain excluded unless a later separately approved design adds a shared fee model.

## Restart and Idempotency

The paper-order store remains the source of truth. A restarted tracker reconstructs no hidden in-memory state; it loads the persisted lifecycle record and continues from it.

The tracker records the latest lifecycle timestamps already supported by the store and ignores observations that cannot move the current state forward. Reprocessing the entry bar cannot create a second fill, and reprocessing an exit bar cannot alter a closed trade.

Paper submission's existing idempotency key continues to block a second order created from the same approved proposal. The lifecycle tracker cannot create orders and therefore cannot bypass that barrier.

## Failure Handling

- Invalid or incomplete bars fail before any store mutation.
- Missing target or stop data leaves the order unchanged and returns a stable diagnostic code.
- Store read, validation, lock, or write failures stop the affected transition and preserve the previously durable record.
- A malformed existing record is never replaced.
- Out-of-order or stale bars cannot regress state.
- One order's invalid lifecycle data does not authorize changes to another order.
- Diagnostics contain stable codes and non-sensitive order metadata only.

## End-to-End Readiness Test

Add an integration test that uses real temporary preview and paper-order stores plus the real approval queue, paper-order service, lifecycle tracker, and daily performance builder. Only account snapshot data is supplied through a deterministic local fake; no broker SDK or network call is made.

The test proves:

1. A `PREVIEW READY` proposal is persisted.
2. A matching approval is created and confirmed.
3. Exactly one local paper order is created.
4. A second submission of the same approval is rejected.
5. A new tracker instance loads the order after a simulated restart.
6. Completed bars transition the order from `ENTRY PENDING` to `OPEN` and then `CLOSED`.
7. The persisted fill, exit, MFE, MAE, realized P&L, and return are correct.
8. Daily performance includes the closed trade exactly once.
9. Reprocessing the bars changes nothing.
10. Persisted files contain no approval token, credential, app secret, account ID, or raw broker response.
11. Live submission remains disabled and the kill switch remains active.

## Additional Tests

Strict red-green-refactor TDD covers:

- bar validation and deterministic ordering;
- no fill when the limit is not reached;
- entry at the requested limit;
- no same-bar exit after entry;
- target, stop, and time exits;
- conservative stop precedence when both levels are touched;
- MFE, MAE, realized P&L, and return calculations;
- stale and repeated bar idempotency;
- restart continuation from `ENTRY PENDING`, `OPEN`, and `CLOSED`;
- missing lifecycle prices and persistence failures;
- unchanged live-order safety constants;
- the affected paper, approval, reporting, production, and full test suites.

## Acceptance Criteria

The increment is complete when:

1. A real locally persisted paper order can progress deterministically from pending entry to closed trade using completed bars.
2. Restart and bar replay do not duplicate or alter completed lifecycle events.
3. Performance reporting consumes the tracker-produced record without test-only record construction.
4. Failure paths preserve the last durable state and expose sanitized diagnostic codes.
5. The end-to-end readiness test proves the entire local path and no external broker mutation is possible.
6. `WEBULL_ORDER_SUBMISSION_ENABLED` remains `False` and `WEBULL_TRADING_KILL_SWITCH` remains `True`.
7. All affected and full test suites pass.

## Explicit Non-Goals

- Real or paper broker order submission through Webull.
- Broker order replacement, modification, or cancellation.
- Partial fills or multiple execution lots.
- Tick-level or intrabar sequence reconstruction.
- Slippage, spread, commissions, or fee simulation.
- Short selling or non-BUY entries.
- Automatic production scheduling of the tracker.
- Enabling real-order submission or weakening any safety limit.
