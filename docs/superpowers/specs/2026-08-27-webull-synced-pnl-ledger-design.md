# Webull-Synced P&L Ledger Design

Date: 2026-08-27

Status: Approved in conversation for specification review

## Purpose

Build a durable, read-only Webull P&L ledger that follows real broker fills across trading days. A trade that does not reach its Fibonacci target by the end of the session remains open, receives an end-of-day unrealized P&L mark, and continues into later sessions. Realized P&L is recorded only after Webull reports an actual SELL fill.

This increment prepares accurate broker truth for later automated trading but cannot submit, replace, cancel, or close an order.

## Existing Gap

The current end-of-day workflow requests recent Webull order history, filters fills to one New York trading date, matches same-day BUY and SELL inventory FIFO, and writes realized P&L at 16:05. That works for a round trip completed on one date but cannot match a later SELL to a BUY from a prior date. The existing reader also requests one page of up to 100 history records, and the parsed fill does not retain a stable broker order identity for durable deduplication.

The repository already has useful read-only account, position, order-history, Sheets, preview, and reconciliation components. A separate execution-foundation branch also contains strict overnight FIFO and paginated-history patterns. This work may port narrowly scoped, reviewed read-only ideas from that branch, but it does not merge or enable its execution runtime.

## Safety Invariants

- `WEBULL_ORDER_SUBMISSION_ENABLED` remains hard-coded to `False`.
- `WEBULL_TRADING_KILL_SWITCH` remains hard-coded to `True`.
- The new Webull adapters expose no place, submit, replace, cancel, close, preview, or raw-client operation.
- The broker ledger is the executable source of P&L truth. Google Sheets is display-only.
- Broker data is validated strictly. Missing pages, malformed records, non-finite numbers, conflicting identities, unmatched SELL inventory, or broker-position mismatches fail closed.
- A failed reconciliation never replaces the last verified durable ledger or a verified daily snapshot.
- Credentials, account identifiers, approval tokens, raw broker payloads, and SDK objects are never persisted or written to Sheets.
- All persisted numeric values are finite, JSON uses standard finite numbers only, and writes are locked, validated, and atomic.
- Protected-symbol configuration remains effective for future order safety. Read-only P&L reporting may include every verified long Webull equity position because reporting cannot mutate a holding.
- Short inventory is unsupported. A SELL exceeding verified long FIFO inventory produces `REVIEW REQUIRED`.

## Chosen Approach

Add a durable broker-synced ledger that stores normalized cumulative order-fill snapshots keyed by stable Webull order identity. Each reconciliation rebuilds FIFO inventory and realized trades deterministically from the complete verified snapshot set rather than incrementally trusting prior calculations.

This approach is preferred over a small same-day FIFO patch because it supports restart safety, overnight positions, duplicate history, partial closures through multiple SELL orders, and future live-order reconciliation. It is preferred over integrating the entire execution-foundation branch because today’s scope is deliberately read-only.

## Components

### Strict Paginated History Reader

Extend or replace the current one-page history read with a read-only adapter that:

- discovers exactly one validated Webull account without exposing its identifier;
- requests every history page needed from an explicit configured history start date through the target date plus one day;
- validates pagination tokens, page ordering, and termination;
- returns normalized order snapshots, not raw payloads;
- includes filled quantity from terminal orders with partial executions, including a cancelled order whose filled quantity is positive;
- rejects missing stable order identity, symbol, side, status, quantity, price, or aware fill timestamp;
- rejects duplicated identities with contradictory content;
- never silently truncates history.

The normalized value contains only stable order identity, symbol, side, broker status, total quantity, limit price when present, cumulative filled quantity, average fill price, and fill timestamp. All strings are normalized and all numbers are finite and positive where required.

If Webull exposes only cumulative order-level fill data, the ledger treats that order snapshot as the broker truth. A single order whose cumulative fills span more than one New York trading date cannot be attributed safely without execution-level events and is marked `REVIEW REQUIRED` rather than guessed.

### Read-Only Position Reader

Use the existing strictly validated Webull positions endpoint to obtain symbol, long quantity, market price, and market value. The reader returns an aware observation time so same-day unrealized marks can reject stale position data.

No broker-reported cost basis is required. FIFO cost basis comes from verified BUY fills; current positions are an independent quantity and market-price check.

### Durable P&L Ledger Store

Add a versioned JSON-backed store following the repository’s validated atomic-store pattern. The durable model contains:

- normalized broker order snapshots keyed by stable order identity;
- deterministic FIFO BUY lots with original fill date, remaining quantity, and cost;
- realized lot matches with BUY identity, SELL identity, matched quantity, prices, timestamps, gross P&L, and return percentage;
- current trade status by symbol: `OPEN`, `PARTIALLY CLOSED`, `CLOSED`, or `REVIEW REQUIRED`;
- optional strict preview linkage and strategy metadata;
- reconciliation generation, verified-at timestamp, history range, and non-sensitive diagnostic code;
- end-of-day snapshots keyed by New York trading date.

The store uses a dedicated lock file, validates the complete next state while holding the lock, rejects stale-generation replacement, writes a mode-0600 temporary file, fsyncs it, and atomically replaces the prior file. JSON parsing rejects `NaN` and `Infinity`; serialization uses `allow_nan=False`.

### Broker P&L Reconciler

The reconciler accepts normalized history and positions explicitly. It has no access to an order-mutating client.

For each run it:

1. Loads the last verified ledger.
2. Validates the complete paginated broker history.
3. Upserts only forward-moving cumulative order snapshots.
4. Sorts all verified fills deterministically by aware fill time and stable identity.
5. Rebuilds long FIFO lots from the configured history start.
6. Matches SELL quantities to the oldest remaining BUY lots.
7. Derives realized lot matches and remaining open inventory.
8. Compares remaining quantity per symbol to the current Webull position quantity.
9. Commits a new verified generation only when every required check succeeds.

P&L calculation is independent of preview matching. This ensures a valid manual Webull execution is not omitted merely because its strategy metadata cannot be matched confidently.

### Preview and Fibonacci Metadata Link

The reconciler may link a BUY to a persisted bot preview using strict, deterministic evidence: exact normalized symbol, trading date, side, quantity, and proposed limit price. An exact stored preview identifier is preferred when available. No fuzzy price tolerance or best-guess matching is allowed.

An ambiguous or missing preview link leaves strategy, Fibonacci target, and stop metadata blank or marked `UNMATCHED`; it does not change broker-derived quantity or P&L. Future bot-submitted orders will carry an exact durable preview/client-order link.

The Fibonacci target is descriptive in this increment. It never creates a simulated closure. If no target SELL occurs, the broker position remains open.

## Trade Status and Cross-Day P&L

- `OPEN`: verified long quantity remains and no matched SELL has reduced the original quantity.
- `PARTIALLY CLOSED`: one or more matched SELL fills realized part of the inventory while verified long quantity remains.
- `CLOSED`: the verified FIFO quantity reaches zero after one or more SELL fills and Webull reports no remaining position.
- `REVIEW REQUIRED`: history, identity, quantity, temporal, pagination, or position checks cannot establish a safe result.

Daily realized P&L is assigned to the New York date of the actual SELL fill, even when its matched BUY came from an earlier date. Daily unrealized P&L is `(fresh market price - FIFO lot cost) × remaining quantity`, summed across open lots.

At 16:05 New York time, a successful same-day reconciliation stores a versioned daily snapshot containing realized P&L, unrealized P&L, gross marked P&L, counts of open/partial/closed/review trades, and the exact verified generation. If the same date is rerun from identical broker truth, the snapshot is byte-stable. If later broker history changes a prior result, a fully verified generation appends a corrected snapshot that supersedes the earlier version and records the prior generation plus a stable audit reason; history is never silently overwritten.

The final same-day unrealized mark is accepted only from a successful positions read completed on the target New York date at or after 16:00. If that mark was missed, realized P&L can be backfilled from actual fills. Historical unrealized P&L is reported unavailable unless a separately validated historical market mark exists; the system never substitutes a later price.

Fees and regulatory charges are excluded unless Webull supplies explicit, attributable finite fee data. Every output labels the result `gross P&L` so it is not mistaken for after-fee net P&L.

## Scheduling

The initial integration reconciles at two existing low-risk checkpoints:

1. bot startup, to detect fills or closures that occurred since the prior run;
2. the existing 16:05 New York end-of-day P&L step, to persist the daily snapshot and update reporting.

There is no continuous polling process in this increment. A position closed during the session is recognized by the 16:05 run; a closure that occurred while the bot was offline is recognized on the next startup and assigned to its actual broker fill date.

The startup and end-of-day orchestration catch and surface sanitized reconciliation errors without changing broker state. They do not overwrite verified Sheets rows with incomplete data.

## Configuration

- `WEBULL_PNL_LEDGER_ENABLED` defaults to `False` until the operator explicitly enables the read-only projection.
- `WEBULL_PNL_HISTORY_START_DATE` is a required ISO date when the feature is enabled. It must be on or before the earliest BUY inventory that can still affect P&L; invalid or later-than-target dates fail closed.
- `WEBULL_PNL_LEDGER_FILE` defaults under the ignored `runtime/` directory and must not point inside the repository’s tracked source or documentation paths.
- Existing Webull credentials are read from the current secured environment path and are never copied into the ledger.

The implementation exposes no argument or environment switch that can enable order mutation through this feature.

## Reporting

Google Sheets remains a replace-by-date projection of verified ledger data. The existing daily trade and summary sheets are extended or supplied with equivalent read-only rows containing:

- trading date and symbol;
- status;
- BUY and SELL timestamps, quantities, and prices where applicable;
- remaining quantity and FIFO cost basis;
- current market price for a same-day open mark;
- gross realized and unrealized P&L;
- preview/strategy/Fibonacci metadata when matched;
- verified-at timestamp and reconciliation status.

Writes are idempotent by stable trade identity and date. `REVIEW REQUIRED` is visible and cannot be presented as zero P&L or a closed trade.

## Failure Handling

- History or positions unavailable: keep the last verified ledger and return `BROKER_DATA_UNAVAILABLE`.
- Pagination incomplete or cyclic: return `BROKER_HISTORY_INCOMPLETE`.
- Invalid or non-finite record: return `BROKER_HISTORY_INVALID`.
- Contradictory duplicate identity or cumulative fill regression: return `BROKER_HISTORY_CONFLICT`.
- SELL exceeds verified long inventory: return `UNMATCHED_SELL_INVENTORY`.
- Calculated open quantity differs from Webull position quantity: return `BROKER_POSITION_MISMATCH`.
- Position mark is stale or historical mark is unavailable: preserve realized results but mark unrealized P&L unavailable; do not report zero.
- Store lock, validation, or atomic-write failure: preserve the previous durable generation and return `PNL_LEDGER_PERSISTENCE_FAILED`.
- Sheets failure: preserve the broker ledger and allow the projection to be retried without reclassifying trades.

Diagnostics contain stable codes and non-sensitive symbol/order-reference hashes only. Raw account IDs and payload fragments are excluded.

## Testing Strategy

Strict red-green-refactor tests cover:

- paginated history completion, empty pages, cyclic tokens, and contradictory duplicates;
- same-day round trips;
- BUY on one date and SELL on a later date;
- a Fibonacci target not reached, leaving the position open overnight;
- multiple FIFO BUY lots and one SELL;
- multiple SELL orders producing a partial and then complete closure;
- cancelled orders with positive partial fill quantity;
- unsupported cross-day partial execution of one broker order failing closed;
- duplicate reconciliation and restart byte stability;
- cumulative order-state progression and regression rejection;
- unmatched SELL inventory;
- calculated-versus-broker position mismatch;
- stale or missing position marks;
- malformed, non-finite, and non-standard JSON values;
- concurrent stale-generation store writes;
- preview match, ambiguous match, and missing match without changing P&L;
- same-day byte-stable snapshot and versioned audited correction;
- Sheets projection idempotency and visible review status;
- startup and 16:05 orchestration;
- credential/raw-payload exclusion;
- unchanged live-submission and kill-switch safety constants;
- affected and complete test suites.

## Acceptance Criteria

The increment is complete when:

1. A verified BUY can remain open across any number of trading dates without being falsely closed.
2. A later verified SELL closes FIFO inventory and assigns gross realized P&L to the actual SELL date.
3. Partial closures leave correct remaining quantity, cost basis, and unrealized P&L.
4. Current derived open quantities reconcile exactly with Webull positions.
5. Startup and 16:05 runs are restart-safe and idempotent.
6. Invalid, incomplete, conflicting, or stale broker data never becomes verified P&L.
7. Sheets displays open, partial, closed, and review-required states without acting as an input.
8. No broker mutation is reachable from the new components.
9. Live submission remains disabled and the kill switch remains active.
10. All affected and full test suites pass.

## Explicit Non-Goals

- Live, paper, or sandbox order submission.
- Broker order replacement, cancellation, or automated closing.
- Automatically selling at a Fibonacci target or stop.
- Continuous intraday polling or trade-event streaming.
- Short selling, options, or non-equity instruments.
- Intraday execution-lot reconstruction when Webull supplies only an ambiguous cumulative order summary.
- Historical unrealized-P&L backfill without a validated historical price.
- Commission, fee, or tax accounting without explicit attributable broker data.
- Enabling or weakening any live-trading safety control.

## Remaining Live-Trading Safety Roadmap

After this read-only increment, live trading still requires separately reviewed work to:

1. finish and merge lifecycle restart/concurrency hardening;
2. integrate broker P&L into a fail-closed daily-loss gate;
3. finish protective reduce-only exit handling for partial fills and restarts;
4. require broker reconciliation after unknown submission, disconnect, or restart;
5. enforce single-active-runtime ownership, heartbeat, stale-data shutdown, and alerts;
6. consolidate and review the execution-foundation branch against current main;
7. complete sustained shadow-mode evidence and a tiny manual-approval canary before autonomous activation.
