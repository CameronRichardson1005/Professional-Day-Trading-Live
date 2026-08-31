# Webull Protective Reduce-Only Exits Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build an unscheduled, sandbox-only protective-exit readiness path that closes verified bot-owned Webull shares at completed-bar stop or Fibonacci target triggers without selecting protected personal holdings.

**Architecture:** Reuse the verified Webull P&L state as ownership truth, evaluate completed bars in a pure trigger module, and persist deterministic parent/attempt records before calling a narrow sandbox broker protocol. A lock-protected manager reconciles every unfinished attempt before evaluating a new bar and creates one deterministic residual only after a cancelled or expired partial order has verified shares remaining.

**Tech Stack:** Python 3, frozen dataclasses, `pathlib`, `json`, `fcntl`, `hashlib`, existing Webull P&L models, and pytest.

**Spec:** `docs/superpowers/specs/2026-08-31-webull-protective-reduce-only-exits-design.md`

## Global Constraints

- No live Webull order may be placed, replaced, cancelled, or modified.
- The feature remains absent from `trading_bot/bot.py`, production schedulers, and the automated market workflow.
- `WEBULL_ORDER_SUBMISSION_ENABLED=False` and `WEBULL_TRADING_KILL_SWITCH=True` remain hard-coded.
- `WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED` defaults to `False` and malformed configuration fails closed.
- Only `SANDBOX` mode and an injected sandbox broker protocol are accepted.
- Entry daily-loss, exposure, cash, and approval gates are not imported into the exit manager.
- Every broker/account observation used to authorize an attempt is timezone-aware and no more than 60 seconds old.
- Only whole-share reduce-only `SELL LIMIT DAY CORE` intents are supported.
- Protected personal shares are never selected, including mixed personal/bot ownership in one symbol.
- Every implementation task follows red-green-refactor and ends with an isolated commit.
- Runtime ledgers, `.env`, credentials, account identifiers, logs, raw broker responses, and approval tokens are never staged.

## File Structure

- Create `trading_bot/webull_protective_exit_trigger.py`: completed-bar validation and STOP/TARGET/NO_EXIT evaluation.
- Create `trading_bot/webull_protective_exit_ownership.py`: bot ownership resolution from verified P&L state plus protected-share configuration and a fresh position observation.
- Create `trading_bot/webull_protective_exit.py`: deterministic parent/attempt identity, immutable SELL intent, parent/attempt records, and durable ledger.
- Create `trading_bot/webull_protective_exit_broker.py`: sandbox-only broker protocol, normalized order/snapshot models, and an in-memory readiness broker.
- Create `trading_bot/webull_protective_exit_manager.py`: reconcile-first orchestration, submission state machine, concurrency, partial-fill, restart, and residual rules.
- Create `trading_bot/webull_protective_exit_readiness.py`: explicit, unscheduled local readiness scenario.
- Modify `trading_bot/config.py`: management arm, ledger path, freshness, and explicit protected-share quantities.
- Modify `.gitignore`: ignore the protective-exit runtime ledger and lock artifacts.
- Create focused test modules matching each production module plus one end-to-end readiness test.

---

### Task 1: Fail-Closed Configuration and Protected-Share Quantities

**Files:**
- Modify: `trading_bot/config.py`
- Modify: `.gitignore`
- Create: `tests/test_webull_protective_exit_config.py`

**Interfaces:**
- Produces: `WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED: bool`
- Produces: `WEBULL_PROTECTIVE_EXIT_LEDGER_FILE: Path`
- Produces: `WEBULL_PROTECTIVE_EXIT_MAX_SNAPSHOT_AGE_SECONDS: int`
- Produces: `WEBULL_PERSONAL_HOLDING_QUANTITIES: dict[str, float]`
- Preserves: `WEBULL_PERSONAL_HOLDING_SYMBOLS` as whole-symbol protection; membership overrides any explicit quantity.

- [ ] **Step 1: Write failing subprocess tests for safe defaults and strict parsing**

```python
def test_exit_management_defaults_off_and_ledger_is_runtime(run_config):
    result = run_config({})
    assert result["management_enabled"] is False
    assert result["max_age"] == 60
    assert result["ledger"].endswith("runtime/webull_protective_exits.json")


def test_personal_holding_quantities_are_normalized(run_config):
    result = run_config({"WEBULL_PERSONAL_HOLDING_QUANTITIES": "soun:2, AAPL:3.5"})
    assert result["quantities"] == {"AAPL": 3.5, "SOUN": 2.0}


@pytest.mark.parametrize("value", ["SOUN", "SOUN:x", "SOUN:-1", "SOUN:inf", "SOUN:1,SOUN:2", ":1"])
def test_invalid_personal_holding_quantities_fail_closed(run_config_error, value):
    assert "WEBULL_PERSONAL_HOLDING_QUANTITIES" in run_config_error(value)
```

- [ ] **Step 2: Run the focused tests and verify the new names are absent**

Run: `pytest tests/test_webull_protective_exit_config.py -v`

Expected: FAIL because the protective-exit configuration values do not exist.

- [ ] **Step 3: Implement exact configuration parsing and runtime paths**

```python
WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED = (
    os.getenv("WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED", "false").strip().lower()
    in {"1", "true", "yes", "on"}
)
WEBULL_PROTECTIVE_EXIT_MAX_SNAPSHOT_AGE_SECONDS = int(
    os.getenv("WEBULL_PROTECTIVE_EXIT_MAX_SNAPSHOT_AGE_SECONDS", "60")
)
if WEBULL_PROTECTIVE_EXIT_MAX_SNAPSHOT_AGE_SECONDS <= 0:
    raise RuntimeError("WEBULL_PROTECTIVE_EXIT_MAX_SNAPSHOT_AGE_SECONDS must be positive.")

WEBULL_PROTECTIVE_EXIT_LEDGER_FILE = Path(
    os.getenv(
        "WEBULL_PROTECTIVE_EXIT_LEDGER_FILE",
        str(PROJECT_ROOT / "runtime" / "webull_protective_exits.json"),
    )
).resolve()

WEBULL_PERSONAL_HOLDING_QUANTITIES: dict[str, float] = {}
for item in os.getenv("WEBULL_PERSONAL_HOLDING_QUANTITIES", "").split(","):
    if not item.strip():
        continue
    parts = item.split(":")
    if len(parts) != 2:
        raise RuntimeError("WEBULL_PERSONAL_HOLDING_QUANTITIES must use SYMBOL:QUANTITY entries.")
    symbol, raw_quantity = parts[0].strip().upper(), parts[1].strip()
    if not symbol or re.fullmatch(r"[A-Z0-9.-]+", symbol) is None or symbol in WEBULL_PERSONAL_HOLDING_QUANTITIES:
        raise RuntimeError("WEBULL_PERSONAL_HOLDING_QUANTITIES contains an invalid or duplicate symbol.")
    quantity = float(raw_quantity)
    if not isfinite(quantity) or quantity < 0:
        raise RuntimeError("WEBULL_PERSONAL_HOLDING_QUANTITIES contains an invalid quantity.")
    WEBULL_PERSONAL_HOLDING_QUANTITIES[symbol] = quantity
```

Only the exact true tokens arm management; every other token, including malformed text, remains `False`. Keep the hard live submission and kill-switch constants unchanged.

- [ ] **Step 4: Ignore the exact ledger and lock artifacts**

Add these lines to `.gitignore` alongside existing runtime ignores:

```gitignore
runtime/webull_protective_exits.json
runtime/webull_protective_exits.json.lock
```

- [ ] **Step 5: Run configuration and existing account-safety tests**

Run: `pytest tests/test_webull_protective_exit_config.py tests/test_webull_account_snapshot.py tests/test_webull_safety.py -v`

Expected: PASS, including whole-symbol personal-holding behavior.

- [ ] **Step 6: Commit the configuration slice**

```bash
git add .gitignore trading_bot/config.py tests/test_webull_protective_exit_config.py
git commit -m "feat: configure sandbox protective exits"
```

---

### Task 2: Pure Completed-Bar Trigger Evaluation

**Files:**
- Create: `trading_bot/webull_protective_exit_trigger.py`
- Create: `tests/test_webull_protective_exit_trigger.py`

**Interfaces:**
- Consumes: `CompletedBar` from `trading_bot.webull_paper_lifecycle`
- Produces: `ProtectiveExitLevels(stop_price: float, target_price: float, entry_price: float)`
- Produces: `ProtectiveExitTrigger(reason: Literal["NO_EXIT", "STOP", "TARGET"], limit_price: float | None, bar_started_at: datetime, bar_ended_at: datetime)`
- Produces: `evaluate_protective_exit(*, symbol: str, levels: ProtectiveExitLevels, bar: CompletedBar, last_evaluated_bar_end: datetime | None, now: datetime) -> ProtectiveExitTrigger`
- Raises: `WebullProtectiveExitTriggerError` with a stable code.

- [ ] **Step 1: Write failing target, stop, same-bar, and gap tests**

```python
def test_target_touch_uses_fibonacci_limit(bar):
    result = evaluate_protective_exit(
        symbol="SOUN", levels=LEVELS,
        bar=replace(bar, high_price=8.0),
        last_evaluated_bar_end=None, now=NOW,
    )
    assert (result.reason, result.limit_price) == ("TARGET", 8.0)


def test_same_bar_touch_chooses_stop(bar):
    result = evaluate_protective_exit(
        symbol="SOUN", levels=LEVELS,
        bar=replace(bar, high_price=8.1, low_price=6.4),
        last_evaluated_bar_end=None, now=NOW,
    )
    assert (result.reason, result.limit_price) == ("STOP", 6.5)


def test_gap_below_stop_uses_bar_open(bar):
    result = evaluate_protective_exit(
        symbol="SOUN", levels=LEVELS,
        bar=replace(bar, open_price=6.0, high_price=6.4, low_price=5.8, close_price=6.1),
        last_evaluated_bar_end=None, now=NOW,
    )
    assert result.limit_price == 6.0
```

- [ ] **Step 2: Write failing validation/replay tests**

Cover `NO_EXIT`, missing/invalid levels, symbol mismatch, naive/future clock, future/incomplete bar, and `bar.ended_at <= last_evaluated_bar_end`. Assert stable codes `EXIT_LEVELS_UNAVAILABLE`, `EXIT_BAR_INVALID`, `EXIT_BAR_INCOMPLETE`, and `EXIT_BAR_ALREADY_APPLIED`.

```python
with pytest.raises(WebullProtectiveExitTriggerError, match="^EXIT_BAR_ALREADY_APPLIED$"):
    evaluate_protective_exit(
        symbol="SOUN", levels=LEVELS, bar=bar,
        last_evaluated_bar_end=bar.ended_at, now=NOW,
    )
```

- [ ] **Step 3: Run the trigger tests and verify import failure**

Run: `pytest tests/test_webull_protective_exit_trigger.py -v`

Expected: FAIL because the trigger module is absent.

- [ ] **Step 4: Implement frozen result types and STOP-first evaluation**

```python
def evaluate_protective_exit(*, symbol, levels, bar, last_evaluated_bar_end, now):
    _validate_clock_and_completed_bar(symbol=symbol, bar=bar, now=now)
    _validate_levels(levels)
    if last_evaluated_bar_end is not None and bar.ended_at <= last_evaluated_bar_end:
        raise WebullProtectiveExitTriggerError("EXIT_BAR_ALREADY_APPLIED")
    if bar.low_price <= levels.stop_price:
        reason, limit_price = "STOP", min(levels.stop_price, bar.open_price)
    elif bar.high_price >= levels.target_price:
        reason, limit_price = "TARGET", levels.target_price
    else:
        reason, limit_price = "NO_EXIT", None
    return ProtectiveExitTrigger(
        reason=reason,
        limit_price=None if limit_price is None else round(limit_price, 4),
        bar_started_at=bar.started_at.astimezone(UTC),
        bar_ended_at=bar.ended_at.astimezone(UTC),
    )
```

Require `stop_price < entry_price < target_price`; require `now` aware and `bar.ended_at <= now`; reuse `CompletedBar` OHLC validation and additionally reject `high < low`.

- [ ] **Step 5: Run focused and paper lifecycle regression tests**

Run: `pytest tests/test_webull_protective_exit_trigger.py tests/test_webull_paper_lifecycle.py -v`

Expected: PASS. The protective evaluator's gap rule must not alter paper lifecycle behavior.

- [ ] **Step 6: Commit the trigger slice**

```bash
git add trading_bot/webull_protective_exit_trigger.py tests/test_webull_protective_exit_trigger.py
git commit -m "feat: evaluate protective exit triggers"
```

---

### Task 3: Broker-Synced Bot Ownership Resolution

**Files:**
- Create: `trading_bot/webull_protective_exit_ownership.py`
- Create: `tests/test_webull_protective_exit_ownership.py`

**Interfaces:**
- Consumes: a verified `WebullPnlReconciliationResult` with `outcome="VERIFIED"`, positive state generation, and fresh `observed_at`
- Consumes: `bot_position_id` equal to `WebullPnlTrade.trade_key`
- Consumes: `broker_positions: tuple[ParsedWebullPosition, ...]`
- Consumes: `whole_symbol_protection: frozenset[str]` and `protected_quantities: Mapping[str, float]`
- Produces: `WebullProtectiveExitOwnership(bot_position_id, symbol, bot_filled_quantity, verified_bot_sold_quantity, bot_remaining_quantity, protected_quantity, broker_position_quantity, safe_exit_quantity, observed_at, pnl_generation)`
- Produces: `resolve_webull_protective_exit_ownership(...) -> WebullProtectiveExitOwnership`
- Raises: `WebullProtectiveExitOwnershipError` with a stable code.

- [ ] **Step 1: Write failing exact-match ownership tests**

```python
def test_matched_open_trade_resolves_bot_owned_quantity(verified_result):
    ownership = resolve_webull_protective_exit_ownership(
        reconciliation=verified_result,
        bot_position_id="buy-key-1",
        broker_positions=(position("SOUN", 5),),
        whole_symbol_protection=frozenset(),
        protected_quantities={},
        now=NOW,
        max_snapshot_age_seconds=60,
    )
    assert ownership.bot_filled_quantity == 5
    assert ownership.verified_bot_sold_quantity == 1
    assert ownership.bot_remaining_quantity == 4
    assert ownership.safe_exit_quantity == 4
```

The fixture trade must be `preview_match_status="MATCHED"`, status `PARTIALLY CLOSED`, initial quantity `5`, and remaining quantity `4`. Sold quantity is recomputed as `initial - remaining`, then checked against realized matches for the same BUY key.

- [ ] **Step 2: Write failing personal-holding and broker-cap tests**

```python
def test_mixed_personal_and_bot_shares_preserve_personal_quantity(verified_result):
    ownership = resolve_webull_protective_exit_ownership(
        reconciliation=verified_result,
        bot_position_id="buy-key-1",
        broker_positions=(position("SOUN", 7),),
        whole_symbol_protection=frozenset(),
        protected_quantities={"SOUN": 3},
        now=NOW,
        max_snapshot_age_seconds=60,
    )
    assert ownership.protected_quantity == 3
    assert ownership.safe_exit_quantity == 4


def test_whole_symbol_protection_selects_nothing(verified_result):
    with pytest.raises(WebullProtectiveExitOwnershipError, match="^NO_BOT_OWNED_SHARES_AVAILABLE$"):
        resolve_webull_protective_exit_ownership(
            reconciliation=verified_result, bot_position_id="buy-key-1",
            broker_positions=(position("SOUN", 7),),
            whole_symbol_protection=frozenset({"SOUN"}), protected_quantities={},
            now=NOW, max_snapshot_age_seconds=60,
        )
```

- [ ] **Step 3: Write failing uncertainty tests**

Parametrize unverified reconciliation, wrong outcome, absent state, nonpositive generation, missing/future/stale `observed_at`, unmatched preview, review-required/closed trade, duplicate trade identity, duplicate/missing broker position, multiple matched open trades in the same symbol, non-finite/inconsistent quantities, protected quantity above broker quantity, and realized-match disagreement. Assert only sanitized stable codes.

- [ ] **Step 4: Run ownership tests and verify import failure**

Run: `pytest tests/test_webull_protective_exit_ownership.py -v`

Expected: FAIL because the resolver module is absent.

- [ ] **Step 5: Implement strict ownership resolution**

```python
safe_quantity = math.floor(min(
    trade.remaining_quantity,
    broker_position.quantity - protected_quantity,
))
if safe_quantity <= 0:
    raise WebullProtectiveExitOwnershipError("NO_BOT_OWNED_SHARES_AVAILABLE")
return WebullProtectiveExitOwnership(
    bot_position_id=trade.trade_key,
    symbol=trade.symbol,
    bot_filled_quantity=round(trade.initial_quantity, 6),
    verified_bot_sold_quantity=round(trade.initial_quantity - trade.remaining_quantity, 6),
    bot_remaining_quantity=round(trade.remaining_quantity, 6),
    protected_quantity=round(protected_quantity, 6),
    broker_position_quantity=round(broker_position.quantity, 6),
    safe_exit_quantity=safe_quantity,
    observed_at=reconciliation.observed_at.astimezone(UTC),
    pnl_generation=reconciliation.state.generation,
)
```

Require exactly one selected trade and one broker position. A whole-symbol protected symbol forces available quantity to zero. Require every open matched trade in the symbol to be the selected identity so FIFO ambiguity cannot select the wrong lot.

- [ ] **Step 6: Run ownership and P&L regression suites**

Run: `pytest tests/test_webull_protective_exit_ownership.py tests/test_webull_pnl_reconciler.py tests/test_webull_pnl_ledger.py -v`

Expected: PASS.

- [ ] **Step 7: Commit the ownership slice**

```bash
git add trading_bot/webull_protective_exit_ownership.py tests/test_webull_protective_exit_ownership.py
git commit -m "feat: resolve bot-owned exit shares"
```

---

### Task 4: Deterministic Reduce-Only Intent and Identity

**Files:**
- Create: `trading_bot/webull_protective_exit.py`
- Create: `tests/test_webull_protective_exit_intent.py`

**Interfaces:**
- Consumes: `WebullProtectiveExitOwnership` and `ProtectiveExitTrigger`
- Produces: `protective_exit_parent_key(*, bot_position_id, symbol, trigger_reason, trigger_bar_end) -> str`
- Produces: `protective_exit_client_order_id(*, parent_key, attempt_index, cumulative_filled_quantity, quantity) -> str`
- Produces: frozen `WebullProtectiveExitIntent` with `broker_payload() -> dict[str, str]`
- Produces: `build_webull_protective_exit_intent(*, ownership, trigger, attempt_index, cumulative_filled_quantity, quantity=None, created_at) -> WebullProtectiveExitIntent`

- [ ] **Step 1: Write failing deterministic identity and payload tests**

```python
def test_intent_is_deterministic_reduce_only_sell(ownership, stop_trigger):
    first = build_webull_protective_exit_intent(
        ownership=ownership, trigger=stop_trigger, attempt_index=0,
        cumulative_filled_quantity=0, created_at=NOW,
    )
    second = build_webull_protective_exit_intent(
        ownership=ownership, trigger=stop_trigger, attempt_index=0,
        cumulative_filled_quantity=0, created_at=NOW,
    )
    assert first == second
    assert first.side == "SELL"
    assert first.quantity == ownership.safe_exit_quantity
    assert first.broker_payload()["side"] == "SELL"
    assert "SHORT" not in first.broker_payload().values()
```

- [ ] **Step 2: Write failing quantity and tamper tests**

Reject zero/fractional/bool quantities, quantity above safe availability, non-STOP/TARGET triggers, invalid prices, naive timestamps, negative attempt indexes, non-monotonic cumulative fills, and field replacement that conflicts with deterministic ID recomputation. Assert `EXIT_INTENT_INVALID`, `EXIT_QUANTITY_EXCEEDS_OWNERSHIP`, or `EXIT_IDENTITY_INVALID`.

- [ ] **Step 3: Run intent tests and verify import failure**

Run: `pytest tests/test_webull_protective_exit_intent.py -v`

Expected: FAIL because the intent module is absent.

- [ ] **Step 4: Implement length-bounded digest identities**

```python
def protective_exit_parent_key(*, bot_position_id, symbol, trigger_reason, trigger_bar_end):
    material = "|".join(("1", bot_position_id, symbol.upper(), trigger_reason, trigger_bar_end.astimezone(UTC).isoformat()))
    return "wpx-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]


def protective_exit_client_order_id(*, parent_key, attempt_index, cumulative_filled_quantity, quantity):
    material = f"{parent_key}|{attempt_index}|{cumulative_filled_quantity:.6f}|{quantity}"
    return "wpxa-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]
```

- [ ] **Step 5: Implement immutable intent validation and exact payload**

```python
def broker_payload(self) -> dict[str, str]:
    return {
        "combo_type": "NORMAL",
        "client_order_id": self.client_order_id,
        "symbol": self.symbol,
        "instrument_type": "EQUITY",
        "market": "US",
        "order_type": "LIMIT",
        "limit_price": f"{self.limit_price:.4f}",
        "quantity": str(self.quantity),
        "support_trading_session": "CORE",
        "side": "SELL",
        "time_in_force": "DAY",
        "entrust_type": "QTY",
    }
```

Store the ownership observation/generation and trigger bar evidence in the intent; recompute both IDs in `__post_init__` and reject disagreement.

- [ ] **Step 6: Run focused tests**

Run: `pytest tests/test_webull_protective_exit_intent.py tests/test_webull_protective_exit_trigger.py tests/test_webull_protective_exit_ownership.py -v`

Expected: PASS.

- [ ] **Step 7: Commit the intent slice**

```bash
git add trading_bot/webull_protective_exit.py tests/test_webull_protective_exit_intent.py
git commit -m "feat: build deterministic protective exit intents"
```

---

### Task 5: Versioned Atomic Protective-Exit Ledger

**Files:**
- Modify: `trading_bot/webull_protective_exit.py`
- Create: `tests/test_webull_protective_exit_ledger.py`

**Interfaces:**
- Produces: frozen `WebullProtectiveExitAttemptRecord`
- Produces: frozen `WebullProtectiveExitParentRecord`
- Produces: frozen `WebullProtectiveExitLedgerState(version: int, generation: int, parents: tuple[...])`
- Produces: `WebullProtectiveExitLedger(path: Path, clock: Callable[[], datetime])`
- Methods: `load()`, `create_parent_and_attempt(...)`, `record_no_exit_bar(...)`, `transition_attempt(...)`, and `compare_and_swap(expected_generation, state)`
- Raises: `WebullProtectiveExitLedgerError` or `WebullProtectiveExitLedgerConflictError`.

- [ ] **Step 1: Write failing round-trip, permissions, and intent-before-network state tests**

```python
def test_create_parent_and_attempt_is_atomic_and_mode_0600(tmp_path, intent):
    ledger = WebullProtectiveExitLedger(tmp_path / "exits.json", clock=lambda: NOW)
    parent, attempt = ledger.create_parent_and_attempt(intent, expected_generation=0)
    assert attempt.status == "PREPARED"
    assert ledger.load().generation == 1
    assert stat.S_IMODE((tmp_path / "exits.json").stat().st_mode) == 0o600
```

- [ ] **Step 2: Write failing corruption, transition, monotonic-fill, and CAS tests**

Test unknown top-level/parent/attempt fields, wrong version, digest mismatch, duplicate parent/attempt/client IDs, invalid enum, broker ID change, filled-quantity regression/overflow, average-price inconsistency, non-aware timestamps, and stale expected generation. Verify rejected writes leave the previous bytes unchanged.

```python
with pytest.raises(WebullProtectiveExitLedgerConflictError, match="^EXIT_LEDGER_CONFLICT$"):
    ledger.create_parent_and_attempt(intent, expected_generation=0)
```

- [ ] **Step 3: Run ledger tests and verify missing records**

Run: `pytest tests/test_webull_protective_exit_ledger.py -v`

Expected: FAIL because record and ledger APIs are absent.

- [ ] **Step 4: Implement strict schema and legal transitions**

```python
ACTIVE_ATTEMPT_STATUSES = frozenset({
    "PREPARED", "SUBMITTING", "SUBMITTED", "PARTIALLY_FILLED",
    "CANCEL_PENDING", "SUBMISSION_UNKNOWN", "BROKER_STATE_UNKNOWN",
    "POSITION_STATE_UNKNOWN", "REVIEW_REQUIRED",
})
TERMINAL_ATTEMPT_STATUSES = frozenset({"FILLED", "CANCELLED", "REJECTED"})
LEGAL_TRANSITIONS = {
    "PREPARED": {"SUBMITTING", "REJECTED", "REVIEW_REQUIRED"},
    "SUBMITTING": {"SUBMITTED", "PARTIALLY_FILLED", "FILLED", "REJECTED", "SUBMISSION_UNKNOWN", "BROKER_STATE_UNKNOWN"},
    "SUBMITTED": {"SUBMITTED", "PARTIALLY_FILLED", "FILLED", "CANCEL_PENDING", "CANCELLED", "BROKER_STATE_UNKNOWN", "POSITION_STATE_UNKNOWN"},
    "PARTIALLY_FILLED": {"PARTIALLY_FILLED", "FILLED", "CANCEL_PENDING", "CANCELLED", "BROKER_STATE_UNKNOWN", "POSITION_STATE_UNKNOWN"},
    "CANCEL_PENDING": {"CANCEL_PENDING", "CANCELLED", "FILLED", "BROKER_STATE_UNKNOWN"},
    "SUBMISSION_UNKNOWN": {"SUBMITTED", "PARTIALLY_FILLED", "FILLED", "BROKER_STATE_UNKNOWN", "REVIEW_REQUIRED"},
}
```

- [ ] **Step 5: Implement lock, atomic replace, and generation CAS**

Use the established ledger pattern: sibling `.lock`, `fcntl.flock(..., LOCK_EX)`, write canonical JSON to a temporary file in the same directory, `chmod(0o600)`, flush and `os.fsync`, then `os.replace`. Validate the entire decoded state before returning it or replacing disk state.

```python
if current.generation != expected_generation:
    raise WebullProtectiveExitLedgerConflictError("EXIT_LEDGER_CONFLICT")
next_state = replace(candidate, generation=current.generation + 1)
self._atomic_write(next_state)
```

- [ ] **Step 6: Run focused ledger and existing persistence tests**

Run: `pytest tests/test_webull_protective_exit_ledger.py tests/test_webull_pnl_ledger.py tests/test_webull_approval_store.py tests/test_webull_paper_order_store.py -v`

Expected: PASS.

- [ ] **Step 7: Commit the ledger slice**

```bash
git add trading_bot/webull_protective_exit.py tests/test_webull_protective_exit_ledger.py
git commit -m "feat: persist protective exit lifecycles"
```

---

### Task 6: Sandbox-Only Broker Boundary

**Files:**
- Create: `trading_bot/webull_protective_exit_broker.py`
- Create: `tests/test_webull_protective_exit_broker.py`

**Interfaces:**
- Produces: `WebullProtectiveExitBrokerError(code: str, ambiguous: bool = False)`
- Produces: frozen `WebullProtectiveBrokerOrderState(client_order_id, broker_order_id, symbol, side, quantity, limit_price, filled_quantity, average_fill_price, status)`
- Produces: frozen `WebullProtectiveBrokerSnapshot(observed_at, positions, open_orders, orders_by_client_id)`
- Produces: `WebullProtectiveExitSandboxBroker` protocol with `snapshot()`, `place(intent)`, and `lookup(client_order_id)`
- Produces: `InMemoryWebullProtectiveExitSandboxBroker` for explicit readiness and tests only.

- [ ] **Step 1: Write failing mode/arm and no-live-client tests**

```python
def test_in_memory_broker_requires_sandbox_and_management_arm():
    with pytest.raises(WebullProtectiveExitBrokerError, match="^SANDBOX_MODE_REQUIRED$"):
        InMemoryWebullProtectiveExitSandboxBroker(execution_mode="LIVE", management_enabled=True, clock=lambda: NOW)
    broker = InMemoryWebullProtectiveExitSandboxBroker(execution_mode="SANDBOX", management_enabled=False, clock=lambda: NOW)
    with pytest.raises(WebullProtectiveExitBrokerError, match="^SANDBOX_EXIT_MANAGEMENT_DISABLED$"):
        broker.place(INTENT)
```

Assert the module does not import `webull`, `TradeClient`, account credentials, the live order service, or entry submission flags.

- [ ] **Step 2: Write failing order lifecycle tests**

Prove one place call per client ID, strict duplicate rejection, lookup by deterministic ID, partial-fill monotonicity, cancellation/expiration simulation, exact position reduction, and rejection before shorting.

```python
broker.seed_position(symbol="SOUN", quantity=5)
placed = broker.place(INTENT)
broker.simulate_fill(client_order_id=INTENT.client_order_id, cumulative_filled_quantity=2, average_fill_price=6.5)
state = broker.lookup(INTENT.client_order_id)
assert state.status == "PARTIALLY_FILLED"
assert broker.snapshot().positions[0].quantity == 3
```

- [ ] **Step 3: Run broker tests and verify import failure**

Run: `pytest tests/test_webull_protective_exit_broker.py -v`

Expected: FAIL because the sandbox broker module is absent.

- [ ] **Step 4: Implement the protocol and normalized immutable models**

```python
class WebullProtectiveExitSandboxBroker(Protocol):
    execution_mode: str
    management_enabled: bool
    def snapshot(self) -> WebullProtectiveBrokerSnapshot: ...
    def place(self, intent: WebullProtectiveExitIntent) -> WebullProtectiveBrokerOrderState: ...
    def lookup(self, client_order_id: str) -> WebullProtectiveBrokerOrderState | None: ...
```

The in-memory implementation stores no account ID or credentials, accepts only `SANDBOX`, and checks both the arm and current long position before every place operation.

- [ ] **Step 5: Implement deterministic fake fill/cancel controls**

`simulate_fill` updates cumulative fills and the held position atomically; `simulate_cancel` maps zero fill to `CANCELLED` and nonzero incomplete fill to `CANCELLED` with the verified cumulative fill retained. Reject fill regression, fill overflow, negative positions, and unknown IDs with stable codes.

- [ ] **Step 6: Run focused tests and security import scan**

Run: `pytest tests/test_webull_protective_exit_broker.py -v`

Run: `rg -n "TradeClient|WEBULL_APP_KEY|WEBULL_APP_SECRET|WEBULL_ORDER_SUBMISSION_ENABLED" trading_bot/webull_protective_exit_broker.py`

Expected: tests PASS and `rg` returns no matches.

- [ ] **Step 7: Commit the broker boundary slice**

```bash
git add trading_bot/webull_protective_exit_broker.py tests/test_webull_protective_exit_broker.py
git commit -m "feat: add protective exit sandbox boundary"
```

---

### Task 7: Reconcile-First Submission Manager

**Files:**
- Create: `trading_bot/webull_protective_exit_manager.py`
- Create: `tests/test_webull_protective_exit_manager.py`

**Interfaces:**
- Consumes: `WebullProtectiveExitLedger`, `WebullProtectiveExitSandboxBroker`, ownership resolver callable, trigger evaluator callable, and aware clock.
- Produces: `WebullSandboxProtectiveExitManager(*, broker, ledger, clock, whole_symbol_protection, protected_quantities, max_snapshot_age_seconds=60)`.
- Produces: frozen `WebullProtectiveExitOutcome(code, changed, parent_key, client_order_id, attempt_status)`
- Produces: `WebullSandboxProtectiveExitManager.process(*, reconciliation, bot_position_id, completed_bar) -> WebullProtectiveExitOutcome`
- Produces: `reconcile_all() -> tuple[WebullProtectiveExitOutcome, ...]`
- Raises: `WebullProtectiveExitManagerError` with sanitized stable codes.

- [ ] **Step 1: Write failing arm/mode/reconcile-before-trigger tests**

```python
def test_process_reconciles_nonterminal_attempt_before_evaluating_bar(manager, ledger, broker):
    seed_submitted_attempt(ledger)
    broker.simulate_fill(client_order_id=CLIENT_ID, cumulative_filled_quantity=1, average_fill_price=6.5)
    outcome = manager.process(
        reconciliation=verified_result(), bot_position_id="buy-key-1", completed_bar=NEW_TARGET_BAR,
    )
    assert outcome.code == "EXIT_RECONCILED"
    assert broker.place_calls == []
```

Assert disabled arm, non-sandbox broker, stale snapshot, active external SELL, and existing unknown/review state stop before trigger evaluation.

- [ ] **Step 2: Write failing no-exit watermark and intent-before-network tests**

```python
def test_no_exit_bar_advances_watermark_once(manager, ledger):
    first = manager.process(reconciliation=verified_result(), bot_position_id="buy-key-1", completed_bar=NO_EXIT_BAR)
    second = manager.process(reconciliation=verified_result(), bot_position_id="buy-key-1", completed_bar=NO_EXIT_BAR)
    assert first.code == "NO_EXIT"
    assert second.code == "EXIT_BAR_ALREADY_APPLIED"


def test_intent_is_submitting_before_place_call(manager, ledger, broker):
    broker.before_place = lambda intent: assert_status(ledger, intent.client_order_id, "SUBMITTING")
    manager.process(reconciliation=verified_result(), bot_position_id="buy-key-1", completed_bar=STOP_BAR)
```

- [ ] **Step 3: Write failing submission and mismatch tests**

Cover successful `SUBMITTED`, immediate `PARTIALLY_FILLED`, immediate `FILLED`, explicit pre-side-effect rejection, ambiguous timeout to `SUBMISSION_UNKNOWN`, symbol/side/quantity/price/order-ID/fill mismatch to review, and no retry after another `process` call.

- [ ] **Step 4: Run manager tests and verify import failure**

Run: `pytest tests/test_webull_protective_exit_manager.py -v`

Expected: FAIL because the manager module is absent.

- [ ] **Step 5: Implement initialization and fresh snapshot checks**

```python
if broker.execution_mode != "SANDBOX":
    raise WebullProtectiveExitManagerError("SANDBOX_MODE_REQUIRED")
if not broker.management_enabled:
    raise WebullProtectiveExitManagerError("SANDBOX_EXIT_MANAGEMENT_DISABLED")
snapshot = broker.snapshot()
age = now.astimezone(UTC) - snapshot.observed_at.astimezone(UTC)
if age.total_seconds() < 0 or age.total_seconds() > self.max_snapshot_age_seconds:
    raise WebullProtectiveExitManagerError("EXIT_SNAPSHOT_STALE")
```

- [ ] **Step 6: Implement reconcile-first processing and single-active checks**

Load/validate under the ledger lock, reconcile all active attempts, and return without reading the new bar when reconciliation changes or blocks state. Check active local attempts and broker open SELLs by normalized symbol before parent creation and again against a new snapshot immediately before place.

```python
generation = self.ledger.load().generation
parent, attempt = self.ledger.create_parent_and_attempt(intent, expected_generation=generation)
self.ledger.transition_attempt(
    client_order_id=attempt.client_order_id,
    expected_status="PREPARED", resulting_status="SUBMITTING",
)
```

- [ ] **Step 7: Implement exactly-once sandbox submission and broker-state validation**

Call `broker.place(intent)` exactly once. An error with `ambiguous=True` transitions to `SUBMISSION_UNKNOWN`; an explicit rejection transitions to `REJECTED`. Validate the returned state against every immutable intent field before recording broker identity/status/fill.

- [ ] **Step 8: Run manager and component tests**

Run: `pytest tests/test_webull_protective_exit_manager.py tests/test_webull_protective_exit_ledger.py tests/test_webull_protective_exit_broker.py -v`

Expected: PASS.

- [ ] **Step 9: Commit the manager slice**

```bash
git add trading_bot/webull_protective_exit_manager.py tests/test_webull_protective_exit_manager.py
git commit -m "feat: submit sandbox protective exits safely"
```

---

### Task 8: Partial Fill, Restart, and Deterministic Residual Attempts

**Files:**
- Modify: `trading_bot/webull_protective_exit_manager.py`
- Modify: `trading_bot/webull_protective_exit.py`
- Create: `tests/test_webull_protective_exit_recovery.py`

**Interfaces:**
- Extends: `reconcile_all()` to recover `SUBMITTING`, `SUBMISSION_UNKNOWN`, active, partial, and cancellation states.
- Produces: `prepare_residual(*, parent_key, reconciliation, latest_completed_bar) -> WebullProtectiveExitOutcome`
- Preserves: original parent trigger identity and increments `attempt_index` exactly once.

- [ ] **Step 1: Write failing active partial-fill and restart tests**

```python
def test_restart_reconciles_partial_fill_without_duplicate(tmp_path, broker):
    first = build_manager(tmp_path, broker)
    first.process(reconciliation=verified_result(remaining=4), bot_position_id="buy-key-1", completed_bar=STOP_BAR)
    broker.simulate_fill(client_order_id=CLIENT_ID, cumulative_filled_quantity=2, average_fill_price=6.5)
    restarted = build_manager(tmp_path, broker)
    outcomes = restarted.reconcile_all()
    assert outcomes[0].attempt_status == "PARTIALLY_FILLED"
    assert len(broker.place_calls) == 1
```

- [ ] **Step 2: Write failing cancelled-partial residual tests**

```python
def test_cancelled_partial_creates_one_residual_with_next_attempt_id(manager, broker, ledger):
    submit_stop_for_four_shares(manager)
    broker.simulate_fill(client_order_id=CLIENT_ID, cumulative_filled_quantity=2, average_fill_price=6.5)
    broker.simulate_cancel(client_order_id=CLIENT_ID)
    first = manager.process(reconciliation=verified_result(remaining=2), bot_position_id="buy-key-1", completed_bar=LATER_BAR)
    second = manager.process(reconciliation=verified_result(remaining=2), bot_position_id="buy-key-1", completed_bar=LATER_BAR)
    assert first.code == "EXIT_RESIDUAL_SUBMITTED"
    assert second.code in {"EXIT_RECONCILED", "ACTIVE_SELL_ALREADY_EXISTS"}
    assert [call.intent.attempt_index for call in broker.place_calls] == [0, 1]
```

Assert target residual retains target price; stop residual uses `min(stop_price, latest_bar.open_price)` and records the pricing bar without changing the parent key.

- [ ] **Step 3: Write failing unknown/mismatch recovery tests**

Cover `SUBMITTING` after restart with lookup found, lookup definitively absent versus lookup unavailable, `SUBMISSION_UNKNOWN` confirmation, broker fill regression/overflow, position movement inconsistent with known fills, external SELL, stale ownership, zero safe quantity while ledger claims remaining shares, and corrupted residual index. Every ambiguous case remains blocked and never calls `place`.

- [ ] **Step 4: Run recovery tests and verify expected failures**

Run: `pytest tests/test_webull_protective_exit_recovery.py -v`

Expected: FAIL because residual/restart behavior is incomplete.

- [ ] **Step 5: Implement restart reconciliation before new bars**

```python
if attempt.status == "SUBMITTING":
    state = self.broker.lookup(attempt.client_order_id)
    if state is None:
        return self._transition_unknown(attempt, "EXIT_SUBMISSION_UNKNOWN")
    return self._record_verified_broker_state(attempt, state)
```

Treat lookup transport/incomplete responses as unknown, not definitive absence. Recompute cumulative verified parent fills from attempts and require agreement with fresh P&L remaining quantity and broker position movement.

- [ ] **Step 6: Implement one deterministic residual**

```python
next_index = parent.current_attempt_index + 1
quantity = math.floor(min(ownership.bot_remaining_quantity, ownership.safe_exit_quantity))
trigger = replace(
    parent.original_trigger,
    limit_price=(
        parent.original_trigger.limit_price
        if parent.trigger_reason == "TARGET"
        else min(parent.stop_price, latest_completed_bar.open_price)
    ),
    bar_started_at=latest_completed_bar.started_at,
    bar_ended_at=latest_completed_bar.ended_at,
)
intent = build_webull_protective_exit_intent(
    ownership=ownership, trigger=trigger, attempt_index=next_index,
    cumulative_filled_quantity=parent.cumulative_filled_quantity,
    quantity=quantity, created_at=self.clock(),
)
```

Commit the incremented parent attempt index and `PREPARED` residual in one CAS write before the submission path. If the same pass races, the losing generation cannot place.

- [ ] **Step 7: Run recovery, manager, and concurrency tests**

Run: `pytest tests/test_webull_protective_exit_recovery.py tests/test_webull_protective_exit_manager.py tests/test_webull_protective_exit_ledger.py -v`

Expected: PASS with one active SELL and one residual under replay and concurrent processes.

- [ ] **Step 8: Commit the recovery slice**

```bash
git add trading_bot/webull_protective_exit.py trading_bot/webull_protective_exit_manager.py tests/test_webull_protective_exit_recovery.py
git commit -m "feat: recover partial protective exits"
```

---

### Task 9: Explicit End-to-End Readiness and Safety Verification

**Files:**
- Create: `trading_bot/webull_protective_exit_readiness.py`
- Create: `tests/test_webull_protective_exit_readiness.py`
- Modify: `README.md` only if it already contains the project's readiness commands; otherwise leave documentation in the design and plan.

**Interfaces:**
- Produces: `run_webull_protective_exit_readiness(*, root: Path) -> WebullProtectiveExitReadinessResult`
- Produces: frozen result fields `passed`, `outcomes`, `bot_remaining_quantity`, `protected_quantity`, and `sandbox_place_count`.
- Private helper: `_fixed_readiness_reconciliation(*, remaining_quantity: float, observed_at: datetime) -> WebullPnlReconciliationResult` builds one exact matched bot trade and matching broker position truth without credentials.
- Private helper: `_readiness_summary(*, broker, ledger, outcomes) -> WebullProtectiveExitReadinessResult` verifies terminal quantities before returning `passed=True`.
- Uses: only local temporary ledger/P&L files, `InMemoryWebullProtectiveExitSandboxBroker`, deterministic bars, and an aware fixed clock.

- [ ] **Step 1: Write the failing full-lifecycle readiness test**

```python
def test_readiness_target_to_partial_restart_residual_close_preserves_personal_shares(tmp_path):
    result = run_webull_protective_exit_readiness(root=tmp_path)
    assert result.passed is True
    assert result.outcomes == (
        "EXIT_SUBMITTED", "PARTIALLY_FILLED", "CANCELLED",
        "EXIT_RESIDUAL_SUBMITTED", "FILLED",
    )
    assert result.bot_remaining_quantity == 0
    assert result.protected_quantity == 3
    assert result.sandbox_place_count == 2
```

The scenario starts with four verified bot shares plus three protected personal shares in the same symbol, triggers on a completed bar, fills two, restarts the real local manager/ledger, cancels the remainder, places one two-share residual, and finishes with exactly three protected shares.

- [ ] **Step 2: Write failing safety-isolation assertions**

```python
def test_readiness_is_unscheduled_and_live_submission_stays_disabled():
    assert WEBULL_ORDER_SUBMISSION_ENABLED is False
    assert WEBULL_TRADING_KILL_SWITCH is True
    assert WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED is False
    bot_source = Path("trading_bot/bot.py").read_text(encoding="utf-8")
    assert "run_webull_protective_exit_readiness" not in bot_source
```

Also canonicalize new ledger/log output and assert it excludes seeded account IDs, secrets, credentials, approval tokens, and raw response markers.

- [ ] **Step 3: Run readiness tests and verify the entry point is absent**

Run: `pytest tests/test_webull_protective_exit_readiness.py -v`

Expected: FAIL because the readiness module is absent.

- [ ] **Step 4: Implement the deterministic readiness scenario**

```python
def run_webull_protective_exit_readiness(*, root: Path) -> WebullProtectiveExitReadinessResult:
    broker = InMemoryWebullProtectiveExitSandboxBroker(
        execution_mode="SANDBOX", management_enabled=True, clock=lambda: NOW,
    )
    broker.seed_position(symbol="SOUN", quantity=7)
    ledger = WebullProtectiveExitLedger(root / "webull_protective_exits.json", clock=lambda: NOW)
    manager = WebullSandboxProtectiveExitManager(
        broker=broker, ledger=ledger, clock=lambda: NOW,
        whole_symbol_protection=frozenset(),
        protected_quantities={"SOUN": 3},
    )
    outcomes = [manager.process(
        reconciliation=_fixed_readiness_reconciliation(remaining_quantity=4, observed_at=NOW),
        bot_position_id="readiness-buy-1", completed_bar=TARGET_BAR,
    ).code]
    first_id = ledger.load().parents[0].attempts[0].client_order_id
    broker.simulate_fill(client_order_id=first_id, cumulative_filled_quantity=2, average_fill_price=8.0)
    outcomes.append(manager.reconcile_all()[0].attempt_status)
    broker.simulate_cancel(client_order_id=first_id)
    outcomes.append(manager.reconcile_all()[0].attempt_status)
    restarted = WebullSandboxProtectiveExitManager(
        broker=broker, ledger=WebullProtectiveExitLedger(ledger.path, clock=lambda: NOW),
        clock=lambda: NOW, whole_symbol_protection=frozenset(),
        protected_quantities={"SOUN": 3},
    )
    outcomes.append(restarted.process(
        reconciliation=_fixed_readiness_reconciliation(remaining_quantity=2, observed_at=NOW),
        bot_position_id="readiness-buy-1", completed_bar=LATER_BAR,
    ).code)
    second_id = ledger.load().parents[0].attempts[1].client_order_id
    broker.simulate_fill(client_order_id=second_id, cumulative_filled_quantity=2, average_fill_price=8.0)
    outcomes.append(restarted.reconcile_all()[0].attempt_status)
    return _readiness_summary(broker=broker, ledger=ledger, outcomes=tuple(outcomes))
```

`_fixed_readiness_reconciliation` constructs a generation-1 `WebullPnlLedgerState` containing one `MATCHED`, open/partial `WebullPnlTrade` with `trade_key="readiness-buy-1"`, initial quantity four, the requested remaining quantity, target `8.0`, stop `6.5`, and realized matches totaling `4 - remaining_quantity`. `_readiness_summary` requires two placed SELL attempts, zero bot shares remaining, and a final broker position of exactly three before returning `passed=True`; disagreement raises `WebullProtectiveExitReadinessError("EXIT_READINESS_MISMATCH")`. The public function runs only when explicitly called; do not add import-time execution, scheduler wiring, or bot integration.

- [ ] **Step 5: Run every focused protective-exit suite**

Run: `pytest tests/test_webull_protective_exit_config.py tests/test_webull_protective_exit_trigger.py tests/test_webull_protective_exit_ownership.py tests/test_webull_protective_exit_intent.py tests/test_webull_protective_exit_ledger.py tests/test_webull_protective_exit_broker.py tests/test_webull_protective_exit_manager.py tests/test_webull_protective_exit_recovery.py tests/test_webull_protective_exit_readiness.py -v`

Expected: PASS.

- [ ] **Step 6: Run related Webull regressions**

Run: `pytest tests/test_webull_pnl_reconciler.py tests/test_webull_pnl_ledger.py tests/test_webull_account_snapshot.py tests/test_webull_safety.py tests/test_webull_broker_risk_readiness.py tests/test_webull_paper_lifecycle.py tests/test_webull_paper_lifecycle_readiness.py -v`

Expected: PASS. Existing P&L, personal-holding, entry risk, and paper lifecycle behavior remains unchanged.

- [ ] **Step 7: Run the complete suite and explicit safety checks**

Run: `pytest -q`

Expected: the full suite passes.

Run: `python -c "from trading_bot.config import WEBULL_ORDER_SUBMISSION_ENABLED, WEBULL_TRADING_KILL_SWITCH, WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED; assert WEBULL_ORDER_SUBMISSION_ENABLED is False; assert WEBULL_TRADING_KILL_SWITCH is True; assert WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED is False"`

Expected: exit code 0 with no output.

Run: `rg -n "run_webull_protective_exit_readiness|WebullSandboxProtectiveExitManager" trading_bot/bot.py`

Expected: no matches.

- [ ] **Step 8: Inspect the final diff for runtime or sensitive artifacts**

Run: `git status --short`

Run: `git diff --check`

Run: `git diff --name-only main...HEAD`

Expected: only source, tests, `.gitignore`, and approved design/plan files; no `runtime/`, `.env`, `.log`, credential, or raw-response artifact.

- [ ] **Step 9: Commit the readiness slice**

```bash
git add trading_bot/webull_protective_exit_readiness.py tests/test_webull_protective_exit_readiness.py README.md
git commit -m "test: prove protective exit readiness"
```

If `README.md` was not modified, omit it from `git add`.

- [ ] **Step 10: Request code review before integration**

Use `superpowers:requesting-code-review` against the complete `main...HEAD` diff. Resolve every correctness or safety finding with a failing regression test first, rerun the focused and full suites, and make a separate fix commit. Then use `superpowers:verification-before-completion` before claiming the branch is ready.

Do not merge, push, delete the worktree, or enable any order flag during this task. Integration is a separate operator choice handled by `superpowers:finishing-a-development-branch` after all verification passes.
