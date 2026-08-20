# Webull Order Idempotency and Reconciliation Design

Date: 2026-08-20

Status: Approved for implementation planning

## Purpose

Prepare the trading bot for safe future Webull order submission by adding durable duplicate-order prevention and read-only broker-status reconciliation.

This increment does not place, replace, modify, or cancel broker orders. It does not connect order submission to production routing. Google Sheets remains a reporting surface rather than an executable order source.

## Safety Invariants

The following settings and behavior remain unchanged:

- `WEBULL_ORDER_SUBMISSION_ENABLED` is hard-coded to `False`.
- `WEBULL_TRADING_KILL_SWITCH` is hard-coded to `True`.
- `WEBULL_CAPITAL_DEPLOYMENT_FRACTION` remains `0.9`.
- Quick Flip remains retired from production routing, while its research and history remain intact.
- No file under `runtime/` is committed.
- No new component exposes broker place, replace, modify, or cancel operations.

## Existing Context

The repository already has:

- duplicate suppression for approval proposals;
- idempotency and durable lifecycle storage for local paper orders;
- a read-only Webull account snapshot client;
- Webull preview support;
- strict safety-gate validation;
- secure Webull SDK construction;
- local runtime stores written atomically with owner-only permissions.

Those pieces do not provide a durable ledger for future real-order intents, nor do they reconcile a tracked client order ID against Webull Order Detail. Paper and real-order records must remain separate.

## Chosen Approach

Add a separate live-order intent ledger, a strictly read-only Webull order-status client, and a reconciler. This keeps simulated and broker-observed state distinct and makes uncertain submission outcomes duplicate-blocking until Webull resolves them.

Rejected alternatives:

1. Extending the paper-order store with a live mode would risk confusing simulated and real lifecycle data.
2. Depending only on Webull open-order or history queries would not provide durable local idempotency and can observe delayed state.

## Components

### Live Order Intent Store

Add `trading_bot/webull_live_order_store.py` with a versioned, durable record format and an owner-only lock/store pair.

The default store path is `runtime/webull_live_order_intents.json`. Tests always inject a temporary path. Creating or updating the store must:

- acquire an exclusive file lock before reading or writing;
- validate the complete existing document before mutation;
- write a complete temporary document;
- set temporary and final files to mode `0600`;
- atomically replace the prior document;
- reject corrupt, incomplete, duplicate, or unsupported-version data without overwriting it.

The store contains no credentials, access tokens, approval tokens, account IDs, or raw broker responses.

### Order Intent Identity

An order intent is identified from these normalized fields:

- strategy name;
- New York trading date;
- symbol;
- side;
- integer quantity;
- four-decimal limit price.

The canonical payload is hashed to create:

- an idempotency key stored locally; and
- a deterministic Webull `client_order_id` prefixed with `ctd` and limited to 32 characters.

Identical canonical payloads produce identical IDs across retries and process restarts. Any attempted second reservation of the same idempotency key or client order ID is rejected with `DUPLICATE_ORDER_INTENT`.

For the current Manipulation workflow, a canonical strategy entry may occur only once per symbol and trading date. A terminal `FILLED`, `CANCELLED`, or `FAILED` record does not silently authorize another placement. A later retry or replacement requires a future explicit workflow and is outside this increment.

### Live Order Intent Record

Each record contains only normalized operational metadata:

- idempotency key;
- client order ID;
- strategy name;
- trading date;
- symbol;
- side;
- quantity;
- limit price;
- proposed exposure;
- local lifecycle state;
- created and updated UTC timestamps;
- optional broker order ID;
- optional filled quantity and average fill price;
- optional last reconciliation timestamp and sanitized failure reason.

Numeric values must be finite and internally consistent. Proposed exposure must equal quantity multiplied by limit price after the repository's normal rounding rule.

### Read-Only Webull Order Status Client

Add `trading_bot/webull_order_status_client.py` using the existing secure SDK builder. Its public API performs only:

- single-account lookup; and
- `order_v3.get_order_detail(account_id, client_order_id)`.

It must not expose place, replace, modify, cancel, preview, batch, or generic raw-client methods.

The client strictly parses the response into a small immutable status object. It accepts only the tracked client order ID and expected simple equity limit-order shape. Broker responses are rejected when required fields are absent, malformed, non-finite, duplicated, or contradictory.

The following Webull statuses are recognized:

- `PENDING` and `SUBMITTED` map to local `SUBMITTED`;
- `PARTIAL_FILLED` maps to local `PARTIAL_FILLED`;
- `FILLED` maps to local `FILLED`;
- `CANCELLED` maps to local `CANCELLED`;
- `FAILED` maps to local `FAILED`.

Any other status is unresolved and must not change the lifecycle state.

### Reconciler

Add `trading_bot/webull_order_reconciler.py`.

The reconciler loads an already-tracked local intent, queries Webull by its client order ID, validates identity, and applies only an allowed forward transition. It never creates a local intent from untrusted broker data.

Before an update, it verifies:

- client order ID;
- normalized symbol;
- side;
- quantity;
- equity instrument type;
- limit order type;
- limit price when Webull supplies it.

A mismatch leaves the prior lifecycle state unchanged, records a sanitized reconciliation failure, and reports that manual review is required.

## State Model

Local states are:

- `RESERVED`: durable duplicate barrier created before any future broker call;
- `SUBMISSION_UNKNOWN`: a future submission attempt may have reached Webull, but no authoritative result is known;
- `SUBMITTED`: Webull reports `PENDING` or `SUBMITTED`;
- `PARTIAL_FILLED`: Webull reports a partial fill;
- `FILLED`: terminal full fill;
- `CANCELLED`: terminal cancellation;
- `FAILED`: terminal broker failure.

This increment implements reservation and reconciliation infrastructure only. It may expose a store transition from `RESERVED` to `SUBMISSION_UNKNOWN` for future submission code, but production code does not call that transition in this increment.

Allowed broker-driven transitions are:

- `SUBMISSION_UNKNOWN` to `SUBMITTED`, `PARTIAL_FILLED`, `FILLED`, `CANCELLED`, or `FAILED`;
- `SUBMITTED` to `SUBMITTED`, `PARTIAL_FILLED`, `FILLED`, `CANCELLED`, or `FAILED`;
- `PARTIAL_FILLED` to `PARTIAL_FILLED`, `FILLED`, `CANCELLED`, or `FAILED`;
- terminal states to the same terminal state only.

`RESERVED` is not broker-reconciled because no submission attempt is recorded. State regressions, terminal-state changes, and unknown transitions are rejected without replacing the stored record.

Filled quantity must never decrease. It must be between zero and the intended quantity. A `FILLED` order must report the full intended quantity. Any supplied fill price must be positive and finite.

## Read-Only Diagnostic Mode

Add a CLI mode named `webull-order-reconcile` with an optional tracked client order ID:

```text
python main.py webull-order-reconcile [CLIENT_ORDER_ID]
```

With an ID, the command reconciles that local record. Without an ID, it reconciles every nonterminal broker-eligible record in deterministic order.

An untracked ID is rejected locally before a Webull request. The command prints only the client order ID, symbol, previous local state, resulting local state, and a sanitized outcome. It never prints credentials, account IDs, approval data, or raw Webull payloads.

The diagnostic command is not invoked by `production`, `live`, or scheduled routing in this increment.

## Failure Handling

- Network, authentication, non-200, and invalid-JSON failures preserve the current lifecycle state.
- Missing orders and unknown Webull statuses preserve the current lifecycle state and remain duplicate-blocking.
- Broker/local identity mismatches preserve the current lifecycle state.
- Store corruption or lock/persistence failure stops reconciliation and never writes a replacement document.
- A repeated reconciliation of the same broker state is idempotent.
- A timeout or unresolved state never causes an automatic retry submission.
- All surfaced error reasons are stable, sanitized codes rather than raw SDK responses.

## Testing Strategy

Implementation uses strict red-green-refactor TDD. Tests cover real component behavior and fake only the external Webull SDK boundary.

### Store and Identity Tests

- deterministic IDs are stable across restart;
- IDs differ when any canonical order field changes;
- client order IDs are at most 32 characters;
- duplicate idempotency keys and client order IDs fail closed;
- concurrent reservations allow exactly one winner;
- corrupt, malformed, duplicated, or unsupported store data is rejected without overwrite;
- writes are atomic and store/lock files are mode `0600`;
- records reject invalid timestamps, states, quantities, prices, exposure, and non-finite numbers.

### Status Client Tests

- the selected account is used for Order Detail;
- every documented status maps correctly;
- malformed, multiple, contradictory, or mismatched records fail closed;
- non-200 and invalid JSON become sanitized errors;
- no broker mutation methods are exposed.

### Reconciler Tests

- every allowed state transition succeeds;
- forbidden regressions and terminal changes fail closed;
- filled quantity cannot decrease or exceed intended quantity;
- unknown status, network failure, missing order, and identity mismatch preserve the prior lifecycle state;
- repeated reconciliation is idempotent;
- untracked IDs cause no Webull call;
- batch reconciliation is deterministic and isolates failures between records.

### Routing and Safety Tests

- the diagnostic CLI routes only to the read-only reconciler;
- production, live, and scheduled flows do not call reconciliation or submission;
- `WEBULL_ORDER_SUBMISSION_ENABLED` remains `False`;
- `WEBULL_TRADING_KILL_SWITCH` remains `True`;
- `WEBULL_CAPITAL_DEPLOYMENT_FRACTION` remains `0.9`;
- no runtime file is added to version control;
- affected Webull, approval, paper, parallel, live, and full test suites pass.

## Acceptance Criteria

The increment is complete when:

1. A future order intent can be durably reserved exactly once across retries and concurrent processes.
2. A tracked broker-eligible record can be reconciled through the read-only Webull Order Detail endpoint.
3. Unknown, failed, or contradictory broker results never authorize another order or regress state.
4. The read-only adapter exposes no broker mutation operations.
5. The diagnostic command is isolated from production routing.
6. All three safety settings remain unchanged.
7. TDD RED and GREEN evidence, affected tests, and the complete suite are recorded before the implementation commit.

## Explicit Non-Goals

- Placing, replacing, modifying, or cancelling Webull orders.
- Enabling automatic or manual live submission.
- Consuming approvals for real submission.
- Reading order instructions from Google Sheets.
- Writing broker order state to Google Sheets.
- Adding real-time Webull event streaming.
- Automatically retrying a failed, cancelled, or unresolved order.
- Deleting Quick Flip research, backtests, tests, or historical evidence.
