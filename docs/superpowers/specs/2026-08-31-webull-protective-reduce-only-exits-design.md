# Webull Protective Reduce-Only Exit Design

## Goal

Build a sandbox-only protective-exit readiness path that detects a bot-owned long position reaching its Fibonacci target or stop on a completed market bar and manages a durable reduce-only SELL lifecycle without touching the live Webull account.

This increment proves the full safety path—ownership, trigger evaluation, durable intent, sandbox submission, reconciliation, partial fills, restart recovery, and residual exits—before any future request to enable live order submission. It is deliberately unscheduled and cannot be reached by today's production workflow.

## Binding Safety Boundary

- No live Webull order may be placed, replaced, cancelled, or modified.
- The only mutating broker boundary is an injected fake/sandbox broker used by tests and an explicit readiness command.
- `WEBULL_ORDER_SUBMISSION_ENABLED` remains `False` and `WEBULL_TRADING_KILL_SWITCH` remains `True`.
- Protective-exit sandbox management has its own arm, `WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED`, defaulting to `False`. An invalid value fails closed.
- The readiness entry point requires execution mode `SANDBOX`, the separate management arm, and a sandbox-broker implementation. It rejects production/live modes and clients.
- The feature is not registered with the production scheduler, market-open workflow, or automated bot loop.
- The existing broker daily-loss gate and entry exposure gates do not block a valid reduce-only exit. Entry risk must not be reused as exit authority.

## Scope Decisions

- Only verified bot-owned shares may be selected. Protected personal holdings are never automatically sold.
- Trigger evaluation uses completed, timezone-aware market bars only.
- A stop wins when one completed bar touches both stop and target.
- A target produces a reduce-only DAY limit SELL at the Fibonacci target.
- A stop produces a reduce-only DAY limit SELL at `min(stop_price, completed_bar.open_price)` so a gap below the stop is represented conservatively.
- At most one active protective SELL exists per symbol across local state and the sandbox broker.
- Existing SELL orders and the current position are reconciled before evaluating a new bar.
- Ambiguous submission, broker mismatch, ownership uncertainty, corrupt state, stale truth, or concurrency conflict blocks automatic action and requires review.
- A partially filled active order remains the only active exit. It is never duplicated.
- A cancelled or expired order with verified bot shares remaining may produce one deterministic residual attempt.
- The design is a narrow audited port from `feature/webull-execution-foundation`, not a branch merge.

## Reused and New Components

Port and adapt only the sandbox-safe portions of:

- `webull_reduce_only_close.py`: validated SELL intent and durable ledger concepts;
- `webull_reduce_only_close_manager.py`: intent-before-network, submission state machine, broker reconciliation, and mismatch handling;
- `webull_sandbox_broker.py`: the sandbox broker protocol and fake implementation boundary;
- the minimum sandbox configuration/preflight helpers required by those units.

Do not port unrelated live execution, BUY submission, manual-close UI, scheduler wiring, or branch-wide configuration changes.

Add or adapt these public responsibilities:

1. `WebullProtectiveExitTriggerEvaluator`
   - Purely evaluates one verified bot position against one newly completed bar.
   - Emits `NO_EXIT`, `STOP`, or `TARGET` plus the selected limit price and trigger bar identity.

2. `WebullProtectiveExitOwnership`
   - Resolves the bot-owned remaining quantity from durable bot entry/fill identity and verified closing fills.
   - Separately receives fresh broker quantity and protected quantity.
   - Returns a safe quantity or a stable blocked reason; missing values are never treated as zero.

3. `WebullProtectiveExitIntent`
   - A validated, immutable, reduce-only SELL instruction that includes ownership and trigger evidence.

4. `WebullProtectiveExitLedger`
   - A versioned, lock-protected, atomic durable ledger for parent exit lifecycles and attempts.

5. `WebullSandboxProtectiveExitManager`
   - Reconciles nonterminal work first, evaluates triggers, persists attempts before network calls, invokes only the sandbox broker, and applies fill/restart/residual rules.

6. An explicit readiness entry point
   - Exercises the real local components with fake broker/account/bar boundaries.
   - Is not imported or called by the production trading workflow.

## Verified Bot Ownership

Symbol alone is not proof of ownership. Every exit parent must reference one durable bot position identity derived from the approved bot entry and its verified fill. The minimum ownership record contains:

- `bot_position_id`;
- entry proposal/approval identity and broker BUY order identity when available;
- normalized symbol;
- verified bot-filled quantity;
- cumulative verified bot quantity already sold;
- remaining bot-owned quantity;
- protected quantity for the same symbol;
- latest broker position quantity and observation time;
- ownership verification status.

The selectable quantity is:

```text
bot_remaining = bot_filled_quantity - verified_bot_sold_quantity
broker_unprotected_available = broker_position_quantity - protected_quantity
safe_exit_quantity = floor(min(bot_remaining, broker_unprotected_available))
```

All inputs must be finite, nonnegative, internally consistent, and drawn from the same fresh verified account observation. The broker position and protected allocation are not inferred from preview symbols or the current market value. Fractional availability is rounded down because the initial readiness path submits whole-share quantities only.

The manager blocks with review required when:

- the bot position identity is absent, duplicated, or not linked to a verified bot fill;
- protected quantity is unknown or exceeds broker quantity;
- bot-filled or previously sold quantities are inconsistent;
- the fresh broker observation is absent, stale, duplicated, or symbol-mismatched;
- the computed safe quantity is zero while the bot ledger claims shares remain;
- an unrecognized SELL fill could have consumed bot-owned shares;
- multiple bot positions in the same symbol cannot be allocated deterministically.

A symbol listed as wholly protected has zero selectable quantity. If personal and bot shares coexist in one symbol, only the quantity above the explicit protected allocation may be selected. The feature never reduces the protected allocation to make an exit possible.

## Completed-Bar Contract and Trigger Rules

The evaluator accepts a `CompletedBar` with normalized symbol, timezone-aware start/end, and finite positive open/high/low/close values. It rejects malformed bars, `end <= start`, `high < low`, prices outside the high/low range, future bars, incomplete bars, symbol mismatches, and bars not newer than the position's durable `last_evaluated_bar_end`.

The bot position must have finite positive stop and Fibonacci target values with `stop < entry < target`. Positions without both levels remain open and are reported as not eligible for automatic protective exit; no arbitrary price is invented.

Evaluation order is exact:

1. If `bar.low <= stop_price`, emit `STOP` at `min(stop_price, bar.open)`.
2. Else if `bar.high >= fibonacci_target`, emit `TARGET` at `fibonacci_target`.
3. Else emit `NO_EXIT`.

The completed bar end is durably advanced after a successful no-exit evaluation using compare-and-swap. A trigger bar is recorded on the parent exit before its first attempt is prepared. Replaying the same bar therefore cannot create a second parent or attempt.

## Deterministic Identity

The parent exit key is a stable digest of:

```text
schema version | bot_position_id | symbol | trigger reason | trigger bar end
```

Attempt zero uses the parent key plus attempt index `0`. Each permitted residual attempt increments the durable attempt index and derives its client order ID from:

```text
parent exit key | attempt index | verified cumulative filled quantity | remaining quantity
```

IDs are deterministic, length-bounded, contain no account identifier, and are recomputed during ledger validation. A mismatched stored ID is corruption and requires review. The same economic event can never obtain a fresh random identity after restart or timeout.

## Intent Contract

Every `WebullProtectiveExitIntent` includes:

- parent exit key, deterministic client order ID, and attempt index;
- bot position ID and normalized symbol;
- side fixed to `SELL` and strategy fixed to `PROTECTIVE_REDUCE_ONLY_EXIT`;
- positive whole-share quantity;
- finite positive limit price;
- trigger reason `STOP` or `TARGET`;
- completed trigger bar start/end and the relevant stop/target evidence;
- verified bot remaining quantity, protected quantity, broker position quantity, and observation time;
- creation time, `LIMIT`, `DAY`, and core-session policy.

Construction rejects a quantity greater than either verified bot remaining quantity or broker-unprotected availability. The broker payload contains no SHORT instruction and cannot express a quantity greater than the intent. Unsupported fields or an attempt to change side, symbol, quantity, or price after preparation fail closed.

## Durable Ledger and State Machine

Use a versioned JSON ledger with atomic replace, restrictive file permissions, process locking, and compare-and-swap generation checks. State is written before every broker side effect. Runtime ledger files remain ignored and are never committed.

Each parent records ownership evidence, trigger evidence, cumulative verified fills, remaining bot quantity, current attempt index, terminal/review state, and the latest completed bar applied. Each attempt records immutable intent fields plus broker identity, broker status, filled quantity, average fill price, reconciliation times, and a stable error code.

Attempt states are:

- `PREPARED`: intent durably written, no broker call started;
- `SUBMITTING`: submission may be in flight;
- `SUBMITTED`: broker confirmed a working order;
- `PARTIALLY_FILLED`: broker confirms a fill with shares still working;
- `CANCEL_PENDING`: cancellation requested and not terminal;
- `FILLED`: verified terminal fill;
- `CANCELLED`: verified cancelled or expired terminal order;
- `REJECTED`: broker or preflight rejected before an ambiguous side effect;
- `SUBMISSION_UNKNOWN`: a submission call may have succeeded but identity/status is not verified;
- `BROKER_STATE_UNKNOWN`: broker order data is missing, contradictory, or mismatched;
- `POSITION_STATE_UNKNOWN`: broker position cannot validate the inferred fills/remaining quantity;
- `REVIEW_REQUIRED`: corrupt, ambiguous, or unsafe parent state blocks automation.

`PREPARED`, `SUBMITTING`, `SUBMITTED`, `PARTIALLY_FILLED`, `CANCEL_PENDING`, and every unknown/review state are active for uniqueness purposes. `FILLED`, `CANCELLED`, and `REJECTED` are terminal attempts, but the parent is terminal only when verified bot remaining quantity is zero or review has explicitly stopped automation.

## Exact Processing Order

For each explicit readiness invocation:

1. Require sandbox mode and the separate sandbox-exit management arm.
2. Acquire the exit ledger lock and validate the complete ledger.
3. Refresh a complete, fresh sandbox account/order snapshot.
4. Reconcile every nonterminal attempt before reading any new bar.
5. Validate symbol/side/order ID/quantity/price/fills and recompute ownership.
6. If any active SELL, unknown submission, mismatch, corruption, or ownership ambiguity remains, stop with review required.
7. If a cancelled/expired attempt has verified shares remaining, prepare at most one deterministic residual attempt; do not evaluate a newer trigger first.
8. Otherwise obtain one newly completed aware bar and evaluate it.
9. For `NO_EXIT`, durably advance the bar watermark and stop.
10. For `STOP` or `TARGET`, create the parent and `PREPARED` attempt atomically.
11. Revalidate fresh ownership and absence of another SELL immediately before submission.
12. Mark `SUBMITTING`, call only the injected sandbox broker once, and persist the result.
13. Reconcile the returned broker identity/status before reporting success.

No automatic retry occurs inside a processing pass. A later pass begins with reconciliation, never blind resubmission.

## Partial Fill, Cancellation, and Restart Semantics

- A working partial fill remains `PARTIALLY_FILLED`; its unfilled remainder stays attached to the same broker order. No residual is created while that order is active.
- Filled quantity must be monotonic, finite, nonnegative, and no greater than the attempt quantity. Regression or overflow requires review.
- A terminal `FILLED` attempt updates cumulative verified bot shares sold from broker truth, not from the requested quantity.
- A `CANCELLED`/expired attempt first reconciles both terminal filled quantity and the fresh broker position.
- If the parent still owns shares and no SELL remains open, exactly one residual attempt is prepared for `floor(min(verified bot remaining, broker-unprotected available))`.
- The residual keeps the parent's original trigger reason. A target residual keeps the target limit. A stop residual recomputes a conservative limit from the latest completed bar as `min(stop_price, latest_bar.open)` and records that bar as pricing evidence without changing the parent trigger identity.
- If ownership or position truth cannot prove the residual quantity, the parent becomes `REVIEW_REQUIRED`.
- Restart loads and validates the ledger, refreshes broker truth, and reconciles all nonterminal/unfinished parents before accepting new bars.
- `SUBMITTING` after restart is treated as `SUBMISSION_UNKNOWN` until the broker can confirm the deterministic client order ID. It is never resubmitted merely because no broker order ID was persisted.
- If broker lookup cannot distinguish not-found from unavailable/incomplete results, state remains unknown and no retry occurs.

## Broker Reconciliation Rules

Broker state must match the immutable local intent for client order ID, symbol, SELL side, original quantity, and limit price. Filled quantity and remaining quantity must sum consistently with original quantity within the supported whole-share model. The broker order ID, once learned, cannot change.

Before any new or residual attempt, a fresh snapshot must prove:

- exactly one current long position record for the symbol when shares remain;
- no other open SELL order for the symbol;
- current quantity is sufficient for the proposed reduce-only quantity after protected shares;
- ownership evidence and broker position movement are consistent with known BUY/SELL fills;
- the snapshot observation is timezone-aware and within the configured short freshness limit.

An active external or unrecognized SELL blocks the symbol even if local state has none. A missing position after verified complete fills may close the parent; a missing position while the bot ledger claims remaining shares requires review. Automatic shorting and excess SELL quantities are structurally impossible.

## Concurrency and Single-Active Enforcement

Ledger locking and generation compare-and-swap serialize local decisions. Active-exit uniqueness is checked twice: once after reconciliation and again immediately before sandbox submission using a newly refreshed snapshot.

Concurrent processes that evaluated the same bar converge on the same parent and attempt IDs. Only the process that commits the expected ledger generation may proceed. The loser reloads and reconciles; it does not submit. Separate bot positions sharing one symbol are blocked from simultaneous automatic exits unless a future design adds deterministic per-lot broker allocation.

## Failure Reporting

Public outcomes use stable sanitized reasons and never include credentials, account identifiers, approval tokens, raw broker bodies, or raw exception text. The minimum reasons include:

- `SANDBOX_EXIT_MANAGEMENT_DISABLED`
- `SANDBOX_MODE_REQUIRED`
- `LIVE_BROKER_NOT_ALLOWED`
- `EXIT_OWNERSHIP_UNVERIFIED`
- `PROTECTED_QUANTITY_UNVERIFIED`
- `NO_BOT_OWNED_SHARES_AVAILABLE`
- `EXIT_SNAPSHOT_STALE`
- `EXIT_BAR_INVALID`
- `EXIT_LEVELS_UNAVAILABLE`
- `ACTIVE_SELL_ALREADY_EXISTS`
- `EXIT_LEDGER_CONFLICT`
- `EXIT_LEDGER_CORRUPT`
- `EXIT_SUBMISSION_UNKNOWN`
- `EXIT_BROKER_MISMATCH`
- `EXIT_POSITION_MISMATCH`
- `EXIT_REVIEW_REQUIRED`

Unknown and mismatch outcomes are operator-review states, not retry advice. Diagnostic logs may identify the local parent/client order ID but must not reveal account data.

## Testing Strategy

Use strict red-green-refactor. Begin each behavior with a focused failing test.

Trigger tests prove:

- target-only, stop-only, gap-down stop pricing, and STOP precedence on a same-bar touch;
- no exit when neither level is reached;
- only completed, valid, aware, correctly ordered bars are accepted;
- replayed/older bars do not create another exit;
- missing Fibonacci/stop levels remain safely open without invented values.

Ownership and intent tests prove:

- only bot-filled remaining shares are selectable;
- protected personal quantities are preserved, including mixed ownership in one symbol;
- quantity is capped by both bot remaining and fresh broker-unprotected availability;
- missing, stale, duplicate, non-finite, inconsistent, or ambiguous ownership blocks;
- SELL-only payloads cannot short or exceed verified availability;
- deterministic parent/attempt IDs validate across restart.

Ledger and manager tests prove:

- intent is durable before the sandbox broker call;
- one active SELL per symbol under replay and concurrent invocations;
- ambiguous timeouts become `SUBMISSION_UNKNOWN` with no retry;
- broker symbol/side/quantity/price/fill/order-ID mismatches require review;
- active partial fills are never duplicated;
- cancelled/expired partial orders create exactly one deterministic residual when safe;
- restart reconciles unfinished exits before evaluating new bars;
- corruption, generation conflicts, stale snapshots, external SELLs, and position mismatches fail closed;
- entry daily-loss and exposure blocks are not consulted by the protective exit path;
- sandbox management remains disabled by default and live clients/modes are rejected.

The readiness test composes real local ownership, trigger, ledger, and manager components with fake sandbox broker/account/bar boundaries. It exercises:

```text
verified bot entry ownership
  -> completed target/stop trigger
  -> durable sandbox SELL
  -> partial fill
  -> process restart
  -> cancelled remainder
  -> one residual attempt
  -> verified full close of bot shares
  -> protected personal shares unchanged
```

It also proves no live broker mutation interface is reachable. Run focused suites, readiness tests, and the complete test suite. Finally assert:

```text
WEBULL_ORDER_SUBMISSION_ENABLED=False
WEBULL_TRADING_KILL_SWITCH=True
WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED=False
```

No runtime ledger, `.env`, credentials, account identifiers, logs, broker payload captures, or approval tokens may be staged or committed.

## Acceptance Criteria

The increment is complete when:

1. A completed bar deterministically selects STOP, TARGET, or NO EXIT with STOP precedence and conservative gap pricing.
2. Only verified bot-owned, non-protected whole shares can enter a reduce-only SELL intent.
3. At most one active SELL exists per symbol across local and sandbox broker state.
4. Every submission intent is durable before the sandbox call, and ambiguous outcomes never retry blindly.
5. Active partial fills are not duplicated; cancelled/expired remainders create at most one deterministic safe residual.
6. Restart reconciles orders, fills, positions, and ownership before evaluating a new bar.
7. Broker mismatch, ownership uncertainty, stale truth, corruption, and concurrency conflicts stop automation for review.
8. Protective exits bypass entry-only loss/exposure gates without weakening ownership and reduce-only checks.
9. The explicit readiness flow completes with fake sandbox boundaries and leaves protected personal shares unchanged.
10. The feature is unscheduled, sandbox management defaults off, live submission stays disabled, and the kill switch stays active.
11. Focused, integration, readiness, and full-suite tests pass without sensitive or runtime artifacts in the commit.

## Non-Goals

- Enabling or testing live Webull SELL submission.
- Automatically scheduling protective exits in the production bot.
- Market orders, stop-market orders, trailing stops, short sales, options, fractional-share exits, extended-hours exits, or multi-leg orders.
- Changing Fibonacci/stop calculation or creating fallback exit levels when they are absent.
- Automatically liquidating protected personal holdings.
- Resolving ambiguous mixed ownership without explicit durable allocation.
- Replacing the Webull-synced P&L ledger, entry approval queue, or daily-loss gate.
- Adding automatic retry, order chasing, price replacement, or cancellation policy beyond the deterministic residual behavior defined here.
