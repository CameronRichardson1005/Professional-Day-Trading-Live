# Paper Lifecycle Readiness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a deterministic, restart-safe local paper lifecycle engine and prove the complete preview-to-realized-P&L path without enabling broker submission.

**Architecture:** Add one focused lifecycle module containing a validated completed-bar value, stable transition results, and a tracker that reads and updates the existing paper-order store. The tracker receives completed bars explicitly, makes conservative entry/exit decisions, and relies on the current store for validation and atomic persistence; strategy, approval, broker, and reporting components remain separate.

**Tech Stack:** Python 3.13, frozen dataclasses, `datetime`/`zoneinfo`, existing JSON-backed `WebullPaperOrderStore`, pytest.

**Spec:** `docs/superpowers/specs/2026-08-21-paper-lifecycle-readiness-design.md`

## Global Constraints

- `WEBULL_ORDER_SUBMISSION_ENABLED` remains hard-coded to `False`.
- `WEBULL_TRADING_KILL_SWITCH` remains hard-coded to `True`.
- Only completed, timezone-aware bars may change lifecycle state.
- The tracker exposes no broker place, replace, modify, cancel, preview, or raw-client operation.
- The existing paper-order store remains the durable source of truth and validates every written record.
- Same-bar entry and exit are forbidden; when a later OHLC bar touches target and stop, `STOP` wins.
- Runtime files, credentials, account identifiers, approval tokens, and raw broker payloads are never committed.
- Implementation follows strict red-green-refactor TDD, one behavior at a time.

## File Structure

- Create `trading_bot/webull_paper_lifecycle.py`: completed-bar validation, transition result types, lifecycle calculations, and store-backed tracker.
- Create `tests/test_webull_paper_lifecycle.py`: focused unit/integration tests for validation, entry, exits, metrics, persistence, replay, and restart.
- Create `tests/test_webull_paper_lifecycle_readiness.py`: complete real-local-component readiness scenario from preview through daily performance.
- Modify no production routing or scheduling file; the engine remains explicit and local in this increment.

---

### Task 1: Validated Completed Bars

**Files:**
- Create: `trading_bot/webull_paper_lifecycle.py`
- Create: `tests/test_webull_paper_lifecycle.py`

**Interfaces:**
- Produces: `CompletedBar(symbol: str, started_at: datetime, ended_at: datetime, open_price: float, high_price: float, low_price: float, close_price: float)`.
- Produces: `PaperLifecycleError(RuntimeError)` with stable codes in `str(error)`.
- Consumes: no project service; this task is pure validation.

- [ ] **Step 1: Write the failing normalization test**

```python
from datetime import UTC, datetime

from trading_bot.webull_paper_lifecycle import CompletedBar


def test_completed_bar_normalizes_symbol_and_prices():
    bar = CompletedBar(
        symbol=" open ",
        started_at=datetime(2026, 8, 21, 14, 0, tzinfo=UTC),
        ended_at=datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
        open_price=7,
        high_price=7.2,
        low_price=6.9,
        close_price=7.1,
    )

    assert bar.symbol == "OPEN"
    assert bar.open_price == 7.0
```

- [ ] **Step 2: Run the test and verify RED**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py::test_completed_bar_normalizes_symbol_and_prices -q`

Expected: FAIL because `trading_bot.webull_paper_lifecycle` does not exist.

- [ ] **Step 3: Implement the immutable normalized value**

```python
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
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        for field in ("open_price", "high_price", "low_price", "close_price"):
            object.__setattr__(self, field, float(getattr(self, field)))
```

- [ ] **Step 4: Run the normalization test and verify GREEN**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py::test_completed_bar_normalizes_symbol_and_prices -q`

Expected: PASS.

- [ ] **Step 5: Add failing table-driven validation tests**

```python
import pytest


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"symbol": " "}, "BAR_SYMBOL_REQUIRED"),
        ({"started_at": datetime(2026, 8, 21, 14, 0)}, "BAR_TIMEZONE_REQUIRED"),
        ({"ended_at": datetime(2026, 8, 21, 14, 0, tzinfo=UTC)}, "BAR_TIME_RANGE_INVALID"),
        ({"open_price": float("nan")}, "BAR_PRICE_INVALID"),
        ({"low_price": 7.1}, "BAR_OHLC_INVALID"),
        ({"high_price": 6.9}, "BAR_OHLC_INVALID"),
    ],
)
def test_completed_bar_rejects_invalid_values(changes, code):
    values = {
        "symbol": "OPEN",
        "started_at": datetime(2026, 8, 21, 14, 0, tzinfo=UTC),
        "ended_at": datetime(2026, 8, 21, 14, 5, tzinfo=UTC),
        "open_price": 7.0,
        "high_price": 7.2,
        "low_price": 6.9,
        "close_price": 7.1,
    }
    values.update(changes)

    with pytest.raises(PaperLifecycleError, match=code):
        CompletedBar(**values)
```

- [ ] **Step 6: Run validation tests and verify RED**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py -q`

Expected: FAIL because validation is incomplete.

- [ ] **Step 7: Implement exact validation rules**

Validate non-empty normalized symbol, aware timestamps, `ended_at > started_at`, finite positive prices, `high_price >= max(open_price, close_price)`, and `low_price <= min(open_price, close_price)`. Raise only the stable codes asserted above.

- [ ] **Step 8: Run focused tests and commit**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py -q`

Expected: PASS.

```bash
git add trading_bot/webull_paper_lifecycle.py tests/test_webull_paper_lifecycle.py
git commit -m "Add validated completed paper bars"
```

---

### Task 2: Pending Entry Transitions

**Files:**
- Modify: `trading_bot/webull_paper_lifecycle.py`
- Modify: `tests/test_webull_paper_lifecycle.py`

**Interfaces:**
- Consumes: `WebullPaperOrderStore(path)` and `WebullPaperOrderRecord`.
- Produces: `PaperLifecycleTransition(paper_order_id: str, symbol: str, previous_status: str, resulting_status: str, outcome: str, changed: bool)` as an immutable dataclass.
- Produces: `WebullPaperLifecycleTracker(store: WebullPaperOrderStore, time_exit_time: time = time(15, 55), market_timezone: ZoneInfo = ZoneInfo("America/New_York"))`.
- Produces: `process_completed_bars(bars: Iterable[CompletedBar]) -> list[PaperLifecycleTransition]`.

- [ ] **Step 1: Add a reusable pending-record fixture and failing no-touch test**

```python
def test_pending_order_stays_pending_when_limit_is_not_touched(tmp_path):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    tracker = WebullPaperLifecycleTracker(store=store)

    results = tracker.process_completed_bars([
        completed_bar(low_price=7.01, close_price=7.05)
    ])

    persisted = WebullPaperOrderStore(store.path).load()["paper-1"]
    assert persisted.lifecycle_status == "ENTRY PENDING"
    assert results[0].outcome == "LIMIT_NOT_REACHED"
    assert results[0].changed is False
```

The fixture must create a real `WebullPaperOrderRecord` with `target_price=7.50`, `stop_price=6.75`, aware submission timestamps, and save it through the real store.

- [ ] **Step 2: Run the test and verify RED**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py::test_pending_order_stays_pending_when_limit_is_not_touched -q`

Expected: FAIL because the tracker is not defined.

- [ ] **Step 3: Implement deterministic loading and unchanged results**

Implement `process_completed_bars` so it sorts bars by `(ended_at, symbol)`, loads records once, filters by symbol and submission time, and returns `LIMIT_NOT_REACHED` without writing when `bar.low_price > record.limit_price`.

- [ ] **Step 4: Run the no-touch test and verify GREEN**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py::test_pending_order_stays_pending_when_limit_is_not_touched -q`

Expected: PASS.

- [ ] **Step 5: Write the failing entry-fill test**

```python
def test_pending_order_opens_at_requested_limit(tmp_path):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    bar = completed_bar(low_price=6.95, high_price=7.20, close_price=7.10)

    result = WebullPaperLifecycleTracker(store=store).process_completed_bars([bar])[0]
    persisted = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert result.previous_status == "ENTRY PENDING"
    assert result.resulting_status == "OPEN"
    assert result.outcome == "ENTRY_FILLED"
    assert persisted.fill_price == 7.00
    assert persisted.filled_at == bar.ended_at
    assert persisted.highest_price == 7.20
    assert persisted.lowest_price == 6.95
    assert persisted.closed_at is None
```

- [ ] **Step 6: Run the fill test and verify RED**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py::test_pending_order_opens_at_requested_limit -q`

Expected: FAIL because the pending record is not transitioned.

- [ ] **Step 7: Implement entry transition and persistence**

Use `dataclasses.replace` to create an `OPEN` record with limit-price fill, completed-bar end time, and initial excursion values. Persist with `store.update`; do not evaluate target or stop on the entry bar.

- [ ] **Step 8: Add and pass stale-bar and missing-price tests**

Add literal assertions that bars ending before `submitted_at` return `BAR_BEFORE_SUBMISSION`, and pending records without target/stop return `LIFECYCLE_PRICES_MISSING`; both leave the stored record byte-for-byte unchanged.

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py -q`

Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add trading_bot/webull_paper_lifecycle.py tests/test_webull_paper_lifecycle.py
git commit -m "Track local paper order entries"
```

---

### Task 3: Open-Position Metrics and Conservative Exits

**Files:**
- Modify: `trading_bot/webull_paper_lifecycle.py`
- Modify: `tests/test_webull_paper_lifecycle.py`

**Interfaces:**
- Consumes the Task 2 tracker and transition result unchanged.
- Produces no new public API; adds `OPEN` behavior to `process_completed_bars`.

- [ ] **Step 1: Write failing target and stop tests**

```python
@pytest.mark.parametrize(
    ("high_price", "low_price", "expected_reason", "expected_exit"),
    [
        (7.55, 6.90, "STOP", 6.75),
        (7.55, 6.90 + 0.20, "TARGET", 7.50),
    ],
)
def test_open_order_closes_at_conservative_level(
    tmp_path, high_price, low_price, expected_reason, expected_exit
):
    store = store_with_open_order(tmp_path, fill_price=7.00)
    bar = completed_bar(high_price=high_price, low_price=low_price, close_price=7.20)

    WebullPaperLifecycleTracker(store=store).process_completed_bars([bar])
    record = WebullPaperOrderStore(store.path).load()["paper-1"]

    assert record.lifecycle_status == "CLOSED"
    assert record.exit_reason == expected_reason
    assert record.exit_price == expected_exit
```

Use separate literal cases if needed for clarity: both-touched must expect `STOP`; target-only must expect `TARGET`.

- [ ] **Step 2: Run the exit tests and verify RED**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py -k 'closes_at_conservative_level' -q`

Expected: FAIL because `OPEN` records do not transition.

- [ ] **Step 3: Implement stop-first and target exit decisions**

For bars strictly after `filled_at`, evaluate stop before target. Persist `closed_at`, exact configured exit price, reason, and terminal lifecycle status.

- [ ] **Step 4: Add failing metrics assertions**

For 10 shares filled at `$7.00` and stopped at `$6.75`, assert `realized_pnl == -2.50` and `return_pct == round((6.75 - 7.00) / 7.00 * 100, 6)`. Assert highest/lowest and hand-derived MFE/MAE values from the complete observed range.

- [ ] **Step 5: Run metrics tests and verify RED**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py -k 'metrics or conservative' -q`

Expected: FAIL because excursion and performance values are not calculated.

- [ ] **Step 6: Implement metrics with existing store rounding rules**

Compute cumulative extrema with `max(existing.highest_price, bar.high_price)` and `min(existing.lowest_price, bar.low_price)`. Compute MFE/MAE relative to fill price, realized P&L from quantity, and return percentage from fill price.

- [ ] **Step 7: Write and pass the time-exit test**

Create an `OPEN` record and a bar ending at `2026-08-21 15:55 America/New_York` whose range touches neither target nor stop. First verify RED, then close at bar close with `exit_reason == "TIME EXIT"`.

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py -q`

Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add trading_bot/webull_paper_lifecycle.py tests/test_webull_paper_lifecycle.py
git commit -m "Close paper positions from completed bars"
```

---

### Task 4: Replay, Restart, and Failure Isolation

**Files:**
- Modify: `trading_bot/webull_paper_lifecycle.py`
- Modify: `tests/test_webull_paper_lifecycle.py`

**Interfaces:**
- Consumes and preserves every Task 1-3 public signature.
- Produces stable unchanged outcomes `ALREADY_CLOSED`, `STALE_BAR`, and `LIFECYCLE_PRICES_MISSING`.

- [ ] **Step 1: Write the failing replay-after-restart test**

```python
def test_restart_and_bar_replay_are_idempotent(tmp_path):
    store = store_with_pending_open_order(tmp_path, limit_price=7.00)
    bars = [
        completed_bar_at("14:05", low_price=6.95, high_price=7.20, close_price=7.10),
        completed_bar_at("14:10", low_price=6.90, high_price=7.55, close_price=7.45),
    ]

    WebullPaperLifecycleTracker(store=store).process_completed_bars(bars[:1])
    restarted = WebullPaperLifecycleTracker(store=WebullPaperOrderStore(store.path))
    restarted.process_completed_bars(bars)
    first_bytes = store.path.read_bytes()
    results = restarted.process_completed_bars(bars)

    assert store.path.read_bytes() == first_bytes
    assert all(result.changed is False for result in results)
    assert WebullPaperOrderStore(store.path).load()["paper-1"].exit_reason == "TARGET"
```

- [ ] **Step 2: Run the replay test and verify RED**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py::test_restart_and_bar_replay_are_idempotent -q`

Expected: FAIL because replay outcomes or stale-bar handling are incomplete.

- [ ] **Step 3: Implement terminal and stale observation handling**

Return unchanged results without calling `store.update` for closed orders, bars at or before the persisted fill/close timestamp, and observations that do not change extrema or state.

- [ ] **Step 4: Run replay test and verify GREEN**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py::test_restart_and_bar_replay_are_idempotent -q`

Expected: PASS.

- [ ] **Step 5: Write a failing persistence-failure test**

Use a store double that delegates real `load` behavior but raises `WebullPaperOrderStoreError("write failed")` from `update`. Assert the tracker raises `PaperLifecycleError("LIFECYCLE_PERSISTENCE_FAILED")` and the original real store record remains `ENTRY PENDING`.

- [ ] **Step 6: Implement sanitized persistence failure handling**

Catch `WebullPaperOrderStoreError` only at the tracker persistence boundary and raise `PaperLifecycleError("LIFECYCLE_PERSISTENCE_FAILED")` without including filesystem paths or record data.

- [ ] **Step 7: Add deterministic multi-order isolation test**

Persist two orders. Give one missing lifecycle prices and the other a valid touched limit. Assert the first returns `LIFECYCLE_PRICES_MISSING`, the second becomes `OPEN`, and results are ordered by bar end time, symbol, then paper order ID.

- [ ] **Step 8: Run focused tests and commit**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py -q`

Expected: PASS.

```bash
git add trading_bot/webull_paper_lifecycle.py tests/test_webull_paper_lifecycle.py
git commit -m "Make paper lifecycle replay safe"
```

---

### Task 5: Complete Local Readiness Proof

**Files:**
- Create: `tests/test_webull_paper_lifecycle_readiness.py`
- Modify only if a demonstrated integration defect requires it: the smallest owning production file.

**Interfaces:**
- Consumes: `WebullPreviewStore`, `WebullApprovalQueue`, `WebullPaperOrderService`, `WebullPaperOrderStore`, `WebullPaperLifecycleTracker`, `CompletedBar`, and `build_webull_paper_daily_performance`.
- Produces: no new production interface; this task proves the composed workflow.

- [ ] **Step 1: Write the failing complete readiness test**

Build real stores under `tmp_path`. Persist one `OPEN` preview for 10 shares at `$7.00`, target `$7.50`, stop `$6.75`, and proposed exposure `$70.00`. Create and approve the exact proposal with `WebullApprovalQueue`. Submit through `WebullPaperOrderService` with a deterministic aware clock, deterministic paper-order ID, and a complete local account-state fake.

Then assert:

```python
assert submitted.lifecycle_status == "ENTRY PENDING"

with pytest.raises(WebullPaperOrderServiceError, match="DUPLICATE_PAPER_SUBMISSION"):
    service.submit_paper_order(
        symbol="OPEN",
        approval_id=ticket.approval_id,
        approval_token=ticket.approval_token,
    )

tracker = WebullPaperLifecycleTracker(
    store=WebullPaperOrderStore(paper_path)
)
tracker.process_completed_bars([entry_bar, target_bar])

closed = WebullPaperOrderStore(paper_path).load()["paper-order-1"]
assert closed.lifecycle_status == "CLOSED"
assert closed.exit_reason == "TARGET"
assert closed.realized_pnl == 5.00

report = build_webull_paper_daily_performance(
    date_str="2026-08-21",
    records=[closed],
)
assert report.orders_approved == 1
assert report.closed_trades == 1
assert report.realized_pnl == 5.00
```

Also replay both bars and assert the paper-store bytes do not change.

- [ ] **Step 2: Run the readiness test and verify RED**

Run: `../PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle_readiness.py -q`

Expected: FAIL only where a real component contract is not yet correctly integrated; record the exact failure before changing production code.

- [ ] **Step 3: Make the smallest integration correction, if required**

Change only the component that owns the demonstrated mismatch. Do not add production scheduling, broker calls, or alternative lifecycle APIs. If the test passes immediately, make no production change.

- [ ] **Step 4: Add secret-persistence and safety assertions**

Read the preview and paper JSON files as lowercase text and assert none contains `approval_token`, the real token value, `app_secret`, `account_id`, or `raw_response`. Assert imported `WEBULL_ORDER_SUBMISSION_ENABLED is False` and `WEBULL_TRADING_KILL_SWITCH is True`.

- [ ] **Step 5: Run readiness and affected suites**

Run:

```bash
../PythonProjects/bin/python -m pytest \
  tests/test_webull_paper_lifecycle.py \
  tests/test_webull_paper_lifecycle_readiness.py \
  tests/test_webull_paper_order_service.py \
  tests/test_webull_paper_lifecycle_persistence.py \
  tests/test_webull_paper_performance.py \
  tests/test_webull_integrated_paper_approval.py \
  tests/test_production_workflow.py -q
```

Expected: all selected tests PASS with zero warnings or errors.

- [ ] **Step 6: Run complete verification**

Run:

```bash
git diff --check
../PythonProjects/bin/python -m pytest -q
../PythonProjects/bin/python -c 'from trading_bot.config import WEBULL_ORDER_SUBMISSION_ENABLED, WEBULL_TRADING_KILL_SWITCH; assert WEBULL_ORDER_SUBMISSION_ENABLED is False; assert WEBULL_TRADING_KILL_SWITCH is True; print("submission=False kill_switch=True")'
```

Expected: clean diff, complete suite PASS, and `submission=False kill_switch=True`.

- [ ] **Step 7: Confirm runtime files are excluded and commit**

Run: `git status --short`

Confirm no `runtime/` or credential file is staged. Preserve the existing untracked `preview.log` and runtime files without modifying or committing them.

```bash
git add trading_bot/webull_paper_lifecycle.py \
  tests/test_webull_paper_lifecycle.py \
  tests/test_webull_paper_lifecycle_readiness.py
git commit -m "Prove local paper order lifecycle readiness"
```

Record the exact full-suite test count and safety output in the handoff.
