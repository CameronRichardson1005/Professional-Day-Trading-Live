# Webull-Synced P&L Ledger Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a durable, read-only Webull ledger that carries verified BUY inventory across days, recognizes actual SELL closures, and reports gross realized and unrealized P&L without enabling broker mutation.

**Architecture:** Add a strict paginated broker snapshot reader, an atomic versioned ledger store, and a deterministic FIFO reconciler that rebuilds derived state from verified cumulative order snapshots. Project verified results to dedicated Google Sheets at bot startup and 16:05 while preserving the current legacy P&L path whenever the new feature flag is disabled.

**Tech Stack:** Python 3.13, frozen dataclasses, `datetime`/`zoneinfo`, Webull SDK read endpoints, versioned JSON with `fcntl` locking and atomic replacement, pytest, existing `SheetsClient`.

**Spec:** `docs/superpowers/specs/2026-08-27-webull-synced-pnl-ledger-design.md`

## Global Constraints

- `WEBULL_ORDER_SUBMISSION_ENABLED` remains hard-coded to `False`.
- `WEBULL_TRADING_KILL_SWITCH` remains hard-coded to `True`.
- New Webull adapters expose no place, submit, replace, cancel, close, preview, or raw-client operation.
- Broker data is validated strictly; incomplete pagination, malformed records, conflicting identities, unmatched SELL inventory, and position mismatches fail closed.
- Failed reconciliation preserves the last verified ledger and verified daily snapshots.
- Google Sheets is display-only and never an input to reconciliation.
- Credentials, account identifiers, approval tokens, raw broker payloads, and SDK objects are never persisted or written to Sheets.
- Persisted numbers are finite; JSON rejects `NaN`/`Infinity`; writes are locked, validated, fsynced, and atomically replaced.
- Long Webull equities only. Short inventory, options, and non-equity instruments fail closed.
- Fibonacci targets are metadata only and never create a simulated closure.
- Initial scheduling is startup plus 16:05 New York time; no continuous polling or trade-event streaming.
- Fees are excluded and every reported result is labeled gross P&L.
- Implementation follows strict red-green-refactor TDD, one behavior at a time.

## File Structure

- Create `trading_bot/webull_pnl_broker.py`: strict normalized order/position values and the read-only paginated Webull snapshot reader.
- Create `trading_bot/webull_pnl_ledger.py`: durable ledger dataclasses, complete-state validation, schema serialization, locking, and atomic compare-and-swap persistence.
- Create `trading_bot/webull_pnl_reconciler.py`: deterministic FIFO rebuilding, broker-position comparison, preview linkage, daily snapshots, and store-backed reconciliation service.
- Modify `trading_bot/webull_preview_store.py`: add a validated read-all method for optional strict metadata matching.
- Modify `trading_bot/config.py`: add disabled-by-default P&L configuration with strict history-date and runtime-path validation.
- Modify `trading_bot/sheets_client.py`: add dedicated verified position, daily snapshot, and reconciliation-status projections.
- Modify `trading_bot/bot.py`: add startup and 16:05 read-only orchestration while preserving the legacy path when disabled.
- Create focused tests under `tests/test_webull_pnl_broker.py`, `tests/test_webull_pnl_ledger.py`, `tests/test_webull_pnl_reconciler.py`, `tests/test_webull_pnl_sheets.py`, and `tests/test_webull_synced_pnl_bot.py`.
- Create `tests/test_webull_synced_pnl_readiness.py`: complete real-local-component proof with fake broker read boundaries and real ledger/reporting components.

---

### Task 1: Strict Read-Only Broker Snapshot

**Files:**
- Create: `trading_bot/webull_pnl_broker.py`
- Create: `tests/test_webull_pnl_broker.py`

**Interfaces:**
- Produces: `WebullPnlOrderSnapshot(order_key: str, client_order_id: str, broker_order_id: str, symbol: str, side: str, broker_status: str, total_quantity: float, limit_price: float | None, filled_quantity: float, filled_price: float | None, filled_at: datetime | None)`.
- Produces: `WebullPnlPositionSnapshot(symbol: str, quantity: float, market_price: float, market_value: float)`.
- Produces: `WebullPnlBrokerSnapshot(orders: tuple[WebullPnlOrderSnapshot, ...], positions: tuple[WebullPnlPositionSnapshot, ...], observed_at: datetime, history_start_date: str, history_end_date: str)`.
- Produces: `WebullPnlBrokerError(RuntimeError)` whose string is one stable code.
- Produces: `WebullPnlBrokerReader.get_snapshot(*, start_date: str, end_date: str) -> WebullPnlBrokerSnapshot`.
- Consumes: existing `parse_account_list`, `parse_positions`, `build_secure_webull_api_client`, `WEBULL_APP_KEY`, and `WEBULL_APP_SECRET`.

- [ ] **Step 1: Write failing normalization and positive-partial-fill tests**

```python
from datetime import UTC, datetime

from trading_bot.webull_pnl_broker import parse_webull_pnl_orders


def valid_positive_fill_payload():
    return [{
        "client_order_id": "client-1",
        "orders": [{
            "client_order_id": "client-1",
            "order_id": "broker-1",
            "symbol": "OPEN",
            "side": "BUY",
            "status": "CANCELLED",
            "instrument_type": "EQUITY",
            "total_quantity": "10",
            "limit_price": "7.00",
            "filled_quantity": "4",
            "filled_price": "6.99",
            "filled_time": 1787321100000,
        }],
    }]


def test_cancelled_order_with_positive_fill_is_preserved():
    payload = valid_positive_fill_payload()
    payload[0]["client_order_id"] = " client-1 "
    payload[0]["orders"][0]["symbol"] = " open "
    payload[0]["orders"][0]["side"] = "buy"
    payload[0]["orders"][0]["status"] = "cancelled"
    orders = parse_webull_pnl_orders(payload)

    assert orders == (
        WebullPnlOrderSnapshot(
            order_key="client-1:broker-1",
            client_order_id="client-1",
            broker_order_id="broker-1",
            symbol="OPEN",
            side="BUY",
            broker_status="CANCELLED",
            total_quantity=10.0,
            limit_price=7.0,
            filled_quantity=4.0,
            filled_price=6.99,
            filled_at=datetime.fromtimestamp(
                1787321100,
                tz=UTC,
            ),
        ),
    )
```

- [ ] **Step 2: Run the focused test and verify RED**

Run: `/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_pnl_broker.py::test_cancelled_order_with_positive_fill_is_preserved -q`

Expected: FAIL because `trading_bot.webull_pnl_broker` does not exist.

- [ ] **Step 3: Implement immutable values and strict order parsing**

Create the three frozen snapshot dataclasses and:

```python
ALLOWED_STATUSES = {
    "PENDING",
    "SUBMITTED",
    "PARTIAL_FILLED",
    "FILLED",
    "CANCELLED",
    "FAILED",
}


def parse_webull_pnl_orders(
    payload: object,
) -> tuple[WebullPnlOrderSnapshot, ...]:
    """Fail closed and return only normalized cumulative fills."""
```

Require one nested order per group, matching top/nested client IDs, a non-empty broker order ID, `EQUITY` or `STOCK`, BUY/SELL, allowed status, positive finite total quantity, `0 <= filled_quantity <= total_quantity`, and internally consistent fill price/time. Ignore a zero-fill order only after its identity and quantities validate. Convert milliseconds to an aware UTC timestamp. Sort by `(filled_at or datetime.min UTC, order_key)` and reject contradictory duplicate `order_key` values with `PNL_HISTORY_IDENTITY_CONFLICT`.

- [ ] **Step 4: Add table-driven malformed-data tests and verify RED/GREEN**

```python
@pytest.mark.parametrize(
    ("change", "code"),
    [
        (("order_id", ""), "PNL_HISTORY_ORDER_ID_MISSING"),
        (("side", "SHORT"), "PNL_HISTORY_SIDE_UNSUPPORTED"),
        (("instrument_type", "OPTION"), "PNL_HISTORY_INSTRUMENT_UNSUPPORTED"),
        (("filled_quantity", "nan"), "PNL_HISTORY_NUMBER_INVALID"),
        (("filled_quantity", "11"), "PNL_HISTORY_QUANTITY_CONFLICT"),
        (("filled_price", None), "PNL_HISTORY_FILL_INCOMPLETE"),
    ],
)
def test_strict_history_rejects_malformed_positive_fill(change, code):
    payload = valid_positive_fill_payload()
    payload[0]["orders"][0][change[0]] = change[1]
    with pytest.raises(WebullPnlBrokerError, match=f"^{code}$"):
        parse_webull_pnl_orders(payload)
```

Run the full file after each behavior. Expected final result: all broker parsing tests PASS.

- [ ] **Step 5: Write failing pagination and positions tests**

Use a fake `trade_client` whose first history page returns 100 groups, whose second page repeats the boundary group plus one new group, and whose third page returns `[]`. Assert calls use `page_size=100`, explicit start/end dates, and `last_client_order_id` equal to the prior page’s final client ID. Assert the boundary duplicate appears once. Add failures for a non-advancing cursor, contradictory boundary duplicate, non-list page, HTTP failure, and `max_pages` exhaustion. Assert the positions endpoint is called on the same validated account and produces normalized positions plus the injected aware clock value.

- [ ] **Step 6: Implement the read-only reader and verify GREEN**

```python
class WebullPnlBrokerReader:
    def __init__(
        self,
        *,
        trade_client: object | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        page_size: int = 100,
        max_pages: int = 1000,
    ) -> None:
        if not callable(clock):
            raise WebullPnlBrokerError("PNL_BROKER_CLOCK_INVALID")
        if isinstance(page_size, bool) or not 1 <= page_size <= 100:
            raise WebullPnlBrokerError("PNL_HISTORY_PAGE_SIZE_INVALID")
        if isinstance(max_pages, bool) or max_pages <= 0:
            raise WebullPnlBrokerError("PNL_HISTORY_MAX_PAGES_INVALID")
        self._trade_client = trade_client or self._build_trade_client()
        self._clock = clock
        self._page_size = page_size
        self._max_pages = max_pages

    def get_snapshot(
        self,
        *,
        start_date: str,
        end_date: str,
    ) -> WebullPnlBrokerSnapshot:
        start, end = self._validated_date_range(start_date, end_date)
        account_id = self._single_account_id()
        history = self._read_complete_history(
            account_id=account_id,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
        )
        positions = self._read_positions(account_id=account_id)
        observed_at = self._validated_observed_at(self._clock())
        return WebullPnlBrokerSnapshot(
            orders=parse_webull_pnl_orders(history),
            positions=positions,
            observed_at=observed_at,
            history_start_date=start.isoformat(),
            history_end_date=end.isoformat(),
        )
```

Acquire exactly one account, retain its ID only as a local variable, paginate `order_v3.get_order_history`, then read `account_v2.get_account_position`. Validate `end_date > start_date`, page/cursor progression, the aware clock, and position values. The class must expose only `get_snapshot`; tests must assert it has no `place_order`, `replace_order`, `cancel_order`, `close_order`, or raw-client property.

- [ ] **Step 7: Run focused tests and commit**

Run: `/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_pnl_broker.py tests/test_webull_account_parser.py -q`

Expected: PASS with zero failures.

```bash
git add trading_bot/webull_pnl_broker.py tests/test_webull_pnl_broker.py
git commit -m "Add strict Webull P&L broker reader"
```

---

### Task 2: Atomic Versioned P&L Ledger

**Files:**
- Create: `trading_bot/webull_pnl_ledger.py`
- Create: `tests/test_webull_pnl_ledger.py`

**Interfaces:**
- Consumes: Task 1 `WebullPnlOrderSnapshot`.
- Produces: `WebullPnlOpenLot`, `WebullPnlRealizedMatch`, `WebullPnlTrade`, `WebullDailyPnlSnapshot`, and `WebullPnlLedgerState` frozen dataclasses.
- Produces: `WebullPnlLedgerStore(path: Path | str)` with `load() -> WebullPnlLedgerState | None` and `commit(state: WebullPnlLedgerState, *, expected_generation: int | None) -> WebullPnlLedgerState`.
- Produces: `WebullPnlLedgerError(RuntimeError)` and `WebullPnlLedgerConflictError(WebullPnlLedgerError)` with stable codes.

- [ ] **Step 1: Write failing round-trip test for the complete schema**

```python
def test_ledger_round_trip_preserves_verified_state(tmp_path):
    now = datetime(2026, 8, 27, 20, 5, tzinfo=UTC)
    order = WebullPnlOrderSnapshot(
        order_key="client-1:broker-1",
        client_order_id="client-1",
        broker_order_id="broker-1",
        symbol="OPEN",
        side="BUY",
        broker_status="FILLED",
        total_quantity=10,
        limit_price=10,
        filled_quantity=10,
        filled_price=10,
        filled_at=now,
    )
    lot = WebullPnlOpenLot(
        buy_order_key=order.order_key,
        symbol="OPEN",
        opened_at=now,
        initial_quantity=10,
        remaining_quantity=10,
        buy_price=10,
    )
    trade = WebullPnlTrade(
        trade_key="trade-1",
        symbol="OPEN",
        status="OPEN",
        opened_at=now,
        closed_at=None,
        initial_quantity=10,
        remaining_quantity=10,
        buy_price=10,
        last_sell_price=None,
        market_price=10.25,
        gross_realized_pnl=0,
        gross_unrealized_pnl=2.5,
        strategy_name=None,
        fibonacci_target=None,
        stop_price=None,
        preview_match_status="UNMATCHED",
    )
    state = WebullPnlLedgerState(
        generation=1,
        verified_at=now,
        history_start_date="2026-08-01",
        history_end_date="2026-08-28",
        orders=(order,),
        open_lots=(lot,),
        realized_matches=(),
        trades=(trade,),
        daily_snapshots=(),
    )
    store = WebullPnlLedgerStore(tmp_path / "pnl.json")

    committed = store.commit(state, expected_generation=None)
    reloaded = WebullPnlLedgerStore(store.path).load()

    assert committed == state
    assert reloaded == state
    assert json.loads(store.path.read_text())["version"] == 1
```

- [ ] **Step 2: Verify RED**

Run: `/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_pnl_ledger.py::test_ledger_round_trip_preserves_verified_state -q`

Expected: FAIL because the ledger module does not exist.

- [ ] **Step 3: Define exact durable dataclasses**

```python
@dataclass(frozen=True)
class WebullPnlOpenLot:
    buy_order_key: str
    symbol: str
    opened_at: datetime
    initial_quantity: float
    remaining_quantity: float
    buy_price: float


@dataclass(frozen=True)
class WebullPnlRealizedMatch:
    match_key: str
    buy_order_key: str
    sell_order_key: str
    symbol: str
    buy_time: datetime
    sell_time: datetime
    quantity: float
    buy_price: float
    sell_price: float
    gross_cost: float
    gross_proceeds: float
    gross_realized_pnl: float
    return_pct: float


@dataclass(frozen=True)
class WebullPnlTrade:
    trade_key: str
    symbol: str
    status: str
    opened_at: datetime
    closed_at: datetime | None
    initial_quantity: float
    remaining_quantity: float
    buy_price: float
    last_sell_price: float | None
    market_price: float | None
    gross_realized_pnl: float
    gross_unrealized_pnl: float | None
    strategy_name: str | None
    fibonacci_target: float | None
    stop_price: float | None
    preview_match_status: str


@dataclass(frozen=True)
class WebullDailyPnlSnapshot:
    date: str
    version: int
    generation: int
    supersedes_generation: int | None
    audit_reason: str
    verified_at: datetime
    closed_trades: int
    open_trades: int
    partial_trades: int
    review_trades: int
    gross_profit: float
    gross_loss: float
    gross_realized_pnl: float
    gross_unrealized_pnl: float | None
    gross_marked_pnl: float | None


@dataclass(frozen=True)
class WebullPnlLedgerState:
    generation: int
    verified_at: datetime
    history_start_date: str
    history_end_date: str
    orders: tuple[WebullPnlOrderSnapshot, ...]
    open_lots: tuple[WebullPnlOpenLot, ...]
    realized_matches: tuple[WebullPnlRealizedMatch, ...]
    trades: tuple[WebullPnlTrade, ...]
    daily_snapshots: tuple[WebullDailyPnlSnapshot, ...]
```

- [ ] **Step 4: Implement strict complete-state validation**

Normalize aware timestamps to UTC, symbols/statuses to uppercase, prices to four decimals, quantities to six decimals, and monetary P&L to two decimals. Require finite numbers, positive prices/quantities, nonnegative remaining quantities, unique order/match/trade keys, supported trade statuses, `remaining <= initial`, closed trades with zero remaining and aware `closed_at`, open/partial trades without `closed_at`, sequential snapshot versions per date, and snapshot generation not exceeding state generation.

Reject raw dictionaries containing any canonicalized key matching `accountid`, `appsecret`, `approvaltoken`, `rawresponse`, or `credentials` before deserialization.

- [ ] **Step 5: Add failing persistence-safety tests**

Cover `NaN`, `Infinity`, malformed JSON constants, unknown fields, unsupported version, duplicate keys, stale expected generation, a simulated write failure before replace, file mode `0600`, and a restarted store. The stale test must assert the file bytes remain unchanged:

```python
with pytest.raises(
    WebullPnlLedgerConflictError,
    match="^PNL_LEDGER_GENERATION_CONFLICT$",
):
    store.commit(next_state, expected_generation=0)
assert store.path.read_bytes() == before
```

- [ ] **Step 6: Implement locked compare-and-swap atomic persistence**

Use a sibling `.lock`, acquire `flock(LOCK_EX)`, reload and validate current state inside the lock, compare the current generation to `expected_generation`, validate the complete proposed state, encode with `json.dumps(..., allow_nan=False, sort_keys=True, indent=2)`, write/chmod/fsync the `.tmp` file, `os.replace`, and fsync the parent directory. Perform no fallible operation after the durable replace that could report a false failure.

- [ ] **Step 7: Run focused tests and commit**

Run: `/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_pnl_ledger.py -q`

Expected: PASS with zero failures.

```bash
git add trading_bot/webull_pnl_ledger.py tests/test_webull_pnl_ledger.py
git commit -m "Add atomic Webull P&L ledger"
```

---

### Task 3: Deterministic Cross-Day FIFO Reconciliation

**Files:**
- Create: `trading_bot/webull_pnl_reconciler.py`
- Create: `tests/test_webull_pnl_reconciler.py`

**Interfaces:**
- Consumes: Task 1 `WebullPnlBrokerSnapshot`; Task 2 ledger dataclasses/store.
- Produces: `WebullPnlReconciliationError(RuntimeError)` with stable codes.
- Produces: `WebullPnlReconciliationResult(verified: bool, outcome: str, state: WebullPnlLedgerState | None, daily_snapshot: WebullDailyPnlSnapshot | None)`.
- Produces: `build_webull_pnl_state(*, previous: WebullPnlLedgerState | None, broker: WebullPnlBrokerSnapshot, history_start_date: str, target_date: str, final_mark: bool, previews: tuple[dict, ...] = ()) -> WebullPnlLedgerState`.
- Produces: `WebullPnlReconciler.reconcile(*, target_date: str, final_mark: bool) -> WebullPnlReconciliationResult`.

Define these literal test helpers at the top of `tests/test_webull_pnl_reconciler.py` so every later test uses the same valid contracts:

```python
def filled_order(key, side, quantity, price, filled_at, symbol="OPEN"):
    return WebullPnlOrderSnapshot(
        order_key=f"{key}:broker-{key}",
        client_order_id=key,
        broker_order_id=f"broker-{key}",
        symbol=symbol,
        side=side,
        broker_status="FILLED",
        total_quantity=float(quantity),
        limit_price=float(price),
        filled_quantity=float(quantity),
        filled_price=float(price),
        filled_at=datetime.fromisoformat(
            str(filled_at).replace("Z", "+00:00")
        ),
    )


def position(symbol, quantity, market_price):
    return WebullPnlPositionSnapshot(
        symbol=symbol,
        quantity=float(quantity),
        market_price=float(market_price),
        market_value=round(float(quantity) * float(market_price), 2),
    )


def broker_snapshot(*, orders, positions, observed_at):
    return WebullPnlBrokerSnapshot(
        orders=tuple(orders),
        positions=tuple(positions),
        observed_at=datetime.fromisoformat(
            str(observed_at).replace("Z", "+00:00")
        ),
        history_start_date="2026-08-01",
        history_end_date="2026-08-29",
    )


def build_state_for_orders(*orders, position_snapshot):
    eastern = ZoneInfo("America/New_York")
    target = max(order.filled_at for order in orders).astimezone(eastern).date()
    observed_at = datetime.combine(
        target,
        time(16, 5),
        tzinfo=eastern,
    ).astimezone(UTC)
    return build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=orders,
            positions=(
                () if position_snapshot is None else (position_snapshot,)
            ),
            observed_at=observed_at.isoformat(),
        ),
        history_start_date="2026-08-01",
        target_date=target.isoformat(),
        final_mark=True,
    )
```

- [ ] **Step 1: Write the failing overnight FIFO test**

```python
def test_buy_one_day_and_sell_later_realizes_on_sell_date():
    broker = broker_snapshot(
        orders=(
            filled_order("buy-1", "BUY", 10, 10.00, "2026-08-26T14:00:00Z"),
            filled_order("sell-1", "SELL", 10, 10.50, "2026-08-27T15:00:00Z"),
        ),
        positions=(),
        observed_at="2026-08-27T20:05:00Z",
    )

    state = build_webull_pnl_state(
        previous=None,
        broker=broker,
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )

    assert state.trades[0].status == "CLOSED"
    assert state.trades[0].gross_realized_pnl == 5.00
    assert state.daily_snapshots[-1].gross_realized_pnl == 5.00
    assert state.daily_snapshots[-1].gross_unrealized_pnl == 0.00
```

- [ ] **Step 2: Verify RED, implement minimal deterministic FIFO, and verify GREEN**

Run the single test and expect module-not-found. Implement sorted long FIFO matching keyed by `(filled_at, order_key)`. Every BUY becomes one trade/open lot. Each SELL consumes oldest lots, creates stable match keys `sha256(f"{buy_key}|{sell_key}|{sequence}")[:24]`, and assigns realized P&L to the SELL’s New York date. A SELL exceeding known inventory raises `UNMATCHED_SELL_INVENTORY`.

Re-run the single test. Expected: PASS.

- [ ] **Step 3: Add failing open-overnight and partial-closure tests**

```python
def test_fibonacci_not_hit_stays_open_with_unrealized_mark():
    state = build_webull_pnl_state(
        previous=None,
        broker=broker_snapshot(
            orders=(filled_order("buy-1", "BUY", 10, 10.0, "2026-08-26T14:00:00Z"),),
            positions=(position("OPEN", 10, 10.25),),
            observed_at="2026-08-27T20:05:00Z",
        ),
        history_start_date="2026-08-01",
        target_date="2026-08-27",
        final_mark=True,
    )
    trade = state.trades[0]
    assert trade.status == "OPEN"
    assert trade.remaining_quantity == 10
    assert trade.gross_realized_pnl == 0
    assert trade.gross_unrealized_pnl == 2.50


def test_two_sell_orders_create_partial_then_closed_trade():
    partial = build_state_for_orders(
        filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z"),
        filled_order("sell-1", "SELL", 4, 11, "2026-08-27T15:00:00Z"),
        position_snapshot=position("OPEN", 6, 10.5),
    )
    assert partial.trades[0].status == "PARTIALLY CLOSED"
    assert partial.trades[0].remaining_quantity == 6
    closed = build_state_for_orders(
        filled_order("buy-1", "BUY", 10, 10, "2026-08-26T14:00:00Z"),
        filled_order("sell-1", "SELL", 4, 11, "2026-08-27T15:00:00Z"),
        filled_order("sell-2", "SELL", 6, 9.5, "2026-08-28T15:00:00Z"),
        position_snapshot=None,
    )
    assert closed.trades[0].status == "CLOSED"
    assert closed.trades[0].gross_realized_pnl == 1.00
```

- [ ] **Step 4: Implement position comparison and final-mark rules**

Require calculated remaining quantity per symbol to equal broker position quantity within `1e-6`; otherwise raise `BROKER_POSITION_MISMATCH`. A final mark requires `observed_at` on the target New York date at or after 16:00. Before 16:00, compute trades but do not append a daily snapshot. A missed historical final mark sets unrealized and marked P&L to `None`, never zero.

Status rules are exact: remaining equals initial and no realized matches → `OPEN`; `0 < remaining < initial` → `PARTIALLY CLOSED`; zero → `CLOSED` with the final matched SELL time.

- [ ] **Step 5: Add restart, conflict, and corrected-snapshot tests**

Cover identical-input byte-equivalent state, forward cumulative order snapshots, regression in filled quantity/status/timestamp, one cumulative order spanning two New York dates, broker-position mismatch, stale final mark, corrected prior broker history, and snapshot versioning. The correction test must assert version 2 references the prior generation and uses `audit_reason == "BROKER_HISTORY_CORRECTION"`.

- [ ] **Step 6: Implement store-backed service with failure preservation**

```python
class WebullPnlReconciler:
    def __init__(
        self,
        *,
        store: WebullPnlLedgerStore,
        broker_reader: WebullPnlBrokerReader,
        history_start_date: str,
        preview_store: WebullPreviewStore | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.store = store
        self.broker_reader = broker_reader
        self.history_start_date = date.fromisoformat(history_start_date)
        self.preview_store = preview_store
        self.clock = clock

    def reconcile(
        self,
        *,
        target_date: str,
        final_mark: bool,
    ) -> WebullPnlReconciliationResult:
        previous = self.store.load()
        try:
            target = date.fromisoformat(target_date)
            broker = self.broker_reader.get_snapshot(
                start_date=self.history_start_date.isoformat(),
                end_date=(target + timedelta(days=1)).isoformat(),
            )
            previews = (
                ()
                if self.preview_store is None
                else self.preview_store.load_previews()
            )
            next_state = build_webull_pnl_state(
                previous=previous,
                broker=broker,
                history_start_date=self.history_start_date.isoformat(),
                target_date=target.isoformat(),
                final_mark=final_mark,
                previews=previews,
            )
            committed = self.store.commit(
                next_state,
                expected_generation=(
                    None if previous is None else previous.generation
                ),
            )
        except (
            ValueError,
            WebullPnlBrokerError,
            WebullPnlLedgerError,
            WebullPnlReconciliationError,
        ) as error:
            return self._review_required(previous=previous, error=error)
        return WebullPnlReconciliationResult(
            verified=True,
            outcome="VERIFIED",
            state=committed,
            daily_snapshot=(
                committed.daily_snapshots[-1]
                if final_mark and committed.daily_snapshots
                else None
            ),
        )
```

Read broker history from configured start through `target_date + 1 day`, build the next state, and commit with the prior generation. Catch acquisition/calculation/persistence errors and return a sanitized `verified=False` result that references the last verified state without committing it. Do not default missing state or P&L to zero.

- [ ] **Step 7: Run focused tests and commit**

Run: `/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_pnl_reconciler.py tests/test_webull_pnl_ledger.py tests/test_webull_pnl_broker.py -q`

Expected: PASS with zero failures.

```bash
git add trading_bot/webull_pnl_reconciler.py tests/test_webull_pnl_reconciler.py
git commit -m "Reconcile cross-day Webull P&L"
```

---

### Task 4: Strict Preview and Fibonacci Metadata Linkage

**Files:**
- Modify: `trading_bot/webull_preview_store.py`
- Modify: `trading_bot/webull_pnl_reconciler.py`
- Create: `tests/test_webull_pnl_preview_link.py`
- Modify: `tests/test_webull_preview_store.py`

**Interfaces:**
- Consumes: Task 1 BUY snapshots and existing version-1 preview records.
- Produces: `WebullPreviewStore.load_previews() -> tuple[dict[str, object], ...]`.
- Produces: `match_webull_buy_to_preview(order: WebullPnlOrderSnapshot, previews: tuple[dict, ...]) -> tuple[str, str | None, float | None, float | None]`, returning `(match_status, strategy_name, fibonacci_target, stop_price)`.

Define this literal helper in the preview-link test files:

```python
def preview(
    symbol,
    *,
    quantity=10,
    limit_price=7.0,
    target=7.5,
    stop=6.75,
):
    return {
        "symbol": symbol,
        "quantity": quantity,
        "limitPrice": limit_price,
        "proposedExposure": round(quantity * limit_price, 2),
        "status": "PREVIEW READY",
        "createdAt": "2026-08-27T13:55:00Z",
        "strategyName": "MANIPULATION_OPENING_15M",
        "targetPrice": target,
        "tradingStopPrice": stop,
    }
```

- [ ] **Step 1: Write failing read-all and exact-match tests**

```python
def test_load_previews_returns_all_validated_records(tmp_path):
    store = WebullPreviewStore(tmp_path / "previews.json")
    store.save_previews([preview("OPEN"), preview("RIVN")])
    assert tuple(item["symbol"] for item in store.load_previews()) == (
        "OPEN",
        "RIVN",
    )


def test_exact_preview_match_adds_fibonacci_metadata():
    result = match_webull_buy_to_preview(
        WebullPnlOrderSnapshot(
            order_key="client-1:broker-1",
            client_order_id="client-1",
            broker_order_id="broker-1",
            symbol="OPEN",
            side="BUY",
            broker_status="FILLED",
            total_quantity=10,
            limit_price=7.0,
            filled_quantity=10,
            filled_price=6.99,
            filled_at=datetime(2026, 8, 27, 14, 0, tzinfo=UTC),
        ),
        ({
            "symbol": "OPEN",
            "quantity": 10,
            "limitPrice": 7.0,
            "proposedExposure": 70.0,
            "status": "PREVIEW READY",
            "createdAt": "2026-08-27T13:55:00Z",
            "strategyName": "MANIPULATION_OPENING_15M",
            "targetPrice": 7.5,
            "tradingStopPrice": 6.75,
        },),
    )
    assert result == ("MATCHED", "MANIPULATION_OPENING_15M", 7.5, 6.75)
```

- [ ] **Step 2: Verify RED and implement validated read-all plus exact matching**

`load_previews` must reuse `_validate_preview`, return sorted immutable copies, and reject secret/unknown fields through existing validation. Match normalized symbol, BUY side, New York date of `createdAt` versus fill, total quantity, and exact four-decimal limit price. Prefer an exact preview ID when that field becomes available; the current version has none.

- [ ] **Step 3: Add ambiguous and missing-match tests**

Two exact preview candidates must return `("AMBIGUOUS", None, None, None)`. No candidate returns `("UNMATCHED", None, None, None)`. Neither result raises or changes P&L. Add a test proving an unmatched broker BUY still produces the same FIFO cost, realized P&L, and trade status.

- [ ] **Step 4: Integrate metadata without allowing simulated closure**

Populate trade metadata only from `MATCHED`. Add a literal test where market price exceeds `fibonacci_target` but no SELL exists; the status must remain `OPEN`, `closed_at` must remain `None`, and realized P&L must remain zero.

- [ ] **Step 5: Run focused tests and commit**

Run: `/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_pnl_preview_link.py tests/test_webull_preview_store.py tests/test_webull_pnl_reconciler.py -q`

Expected: PASS with zero failures.

```bash
git add trading_bot/webull_preview_store.py trading_bot/webull_pnl_reconciler.py tests/test_webull_pnl_preview_link.py tests/test_webull_preview_store.py
git commit -m "Link Webull P&L to preview metadata"
```

---

### Task 5: Idempotent Google Sheets Projection

**Files:**
- Modify: `trading_bot/sheets_client.py`
- Create: `tests/test_webull_pnl_sheets.py`

**Interfaces:**
- Consumes: Task 2 `WebullPnlTrade`, `WebullDailyPnlSnapshot`; Task 3 `WebullPnlReconciliationResult`.
- Produces: `SheetsClient.write_webull_pnl_positions(*, date_str: str, trades: tuple[WebullPnlTrade, ...]) -> None`.
- Produces: `SheetsClient.write_webull_pnl_daily_snapshot(snapshot: WebullDailyPnlSnapshot) -> None`.
- Produces: `SheetsClient.write_webull_pnl_reconciliation_status(*, date_str: str, checked_at: datetime, outcome: str, last_verified_generation: int | None) -> None`.

- [ ] **Step 1: Write failing literal-row tests**

Assert dedicated sheet names and complete columns:

```python
trade = WebullPnlTrade(
    trade_key="trade-1",
    symbol="OPEN",
    status="OPEN",
    opened_at=datetime(2026, 8, 26, 14, 0, tzinfo=UTC),
    closed_at=None,
    initial_quantity=10,
    remaining_quantity=10,
    buy_price=10,
    last_sell_price=None,
    market_price=10.25,
    gross_realized_pnl=0,
    gross_unrealized_pnl=2.5,
    strategy_name="MANIPULATION_OPENING_15M",
    fibonacci_target=10.5,
    stop_price=9.75,
    preview_match_status="MATCHED",
)
assert position_call["sheet_name"] == "Webull Position P&L"
assert position_call["replacement_rows"][0] == [
    "2026-08-27",
    trade.trade_key,
    "OPEN",
    "OPEN",
    "2026-08-26 10:00:00",
    "",
    10.0,
    10.0,
    10.0,
    "",
    10.25,
    0.0,
    2.5,
    2.5,
    "MANIPULATION_OPENING_15M",
    10.5,
    9.75,
    "MATCHED",
    "READ-ONLY WEBULL",
]

assert snapshot_call["sheet_name"] == "Webull Daily P&L"
assert status_call["sheet_name"] == "Webull P&L Status"
```

- [ ] **Step 2: Verify RED and implement position projection**

Use `_replace_date_rows`, sort by `(symbol, opened_at, trade_key)`, format timestamps in New York time, render unavailable numbers as `""`, and never include broker/client order IDs, account IDs, or raw data. Add layout widths and formatting sets for the three dedicated sheets.

- [ ] **Step 3: Implement snapshot and status projections**

The snapshot row includes date, version, generation, closed/open/partial/review counts, gross profit/loss, gross realized/unrealized/marked P&L, verified time, audit reason, `VERIFIED`, and `READ-ONLY WEBULL`. The status sheet stores the latest reconciliation check for each trading date using the existing replace-by-date helper.

On a failed reconciliation, write only the status projection. Do not call position or daily-snapshot writers and do not replace their verified rows.

- [ ] **Step 4: Add idempotency and secret-exclusion tests**

Run each writer twice with identical input and assert the second call supplies identical replacement rows. Canonicalize all emitted values and assert absence of `accountid`, `appsecret`, `approvaltoken`, `rawresponse`, `clientorderid`, and `brokerorderid`.

- [ ] **Step 5: Run focused tests and commit**

Run: `/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_pnl_sheets.py tests/test_webull_trade_pnl_sheets.py tests/test_sheets_client_initialisation.py -q`

Expected: PASS with zero failures.

```bash
git add trading_bot/sheets_client.py tests/test_webull_pnl_sheets.py
git commit -m "Project verified Webull P&L to Sheets"
```

---

### Task 6: Configuration and Startup/EOD Orchestration

**Files:**
- Modify: `trading_bot/config.py`
- Modify: `trading_bot/bot.py`
- Modify: `tests/test_webull_config_safety.py`
- Create: `tests/test_webull_synced_pnl_bot.py`
- Modify: `tests/test_production_eod_pnl.py`

**Interfaces:**
- Consumes: Tasks 1-5 reader, store, reconciler, and Sheets methods.
- Produces config: `WEBULL_PNL_LEDGER_ENABLED: bool`, `WEBULL_PNL_HISTORY_START_DATE: str`, `WEBULL_PNL_LEDGER_FILE: Path`.
- Produces: `TradingBot.write_webull_synced_pnl(*, date_str: str, final_mark: bool, reconciler: WebullPnlReconciler | None = None) -> WebullPnlReconciliationResult`.
- Produces: `TradingBot._run_webull_pnl_startup(date_str: str) -> None`.

- [ ] **Step 1: Write failing configuration tests**

Use subprocess imports to prove:

```python
def test_pnl_ledger_defaults_disabled():
    assert config.WEBULL_PNL_LEDGER_ENABLED is False


@pytest.mark.parametrize("value", ["", "not-a-date", "2026-02-30"])
def test_enabled_pnl_requires_valid_history_start(value):
    result = import_config_with(
        WEBULL_PNL_LEDGER_ENABLED="true",
        WEBULL_PNL_HISTORY_START_DATE=value,
    )
    assert result.returncode != 0
```

Define `import_config_with` in the test file by copying `os.environ`, applying the named overrides, and running `[sys.executable, "-c", "import trading_bot.config"]` with `cwd=PROJECT_ROOT`, `capture_output=True`, `text=True`, and `check=False`, matching the established subprocess pattern already used in `tests/test_webull_config_safety.py`.

```python
def import_config_with(**overrides):
    environment = os.environ.copy()
    environment.update(overrides)
    return subprocess.run(
        [sys.executable, "-c", "import trading_bot.config"],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
```

Also reject a ledger path outside `PROJECT_ROOT / "runtime"`, including `trading_bot/file.json`, `tests/file.json`, and a `..` traversal.

- [ ] **Step 2: Implement strict disabled-by-default configuration**

Parse the boolean using the repository’s existing accepted truthy values. When enabled, require `date.fromisoformat(WEBULL_PNL_HISTORY_START_DATE)`. Resolve `WEBULL_PNL_LEDGER_FILE` and require `resolved.is_relative_to((PROJECT_ROOT / "runtime").resolve())`. Default to `runtime/webull_pnl_ledger.json`. Do not add any order-submission setting.

- [ ] **Step 3: Write failing orchestration tests**

Use a fake reconciler and fake Sheets to assert:

- startup calls `reconcile(target_date=date_str, final_mark=False)` once when enabled;
- startup makes no call when disabled;
- 16:05 calls `final_mark=True` when enabled;
- successful results write status and positions, and write a daily snapshot only when one exists;
- failed results write status only;
- the legacy `write_webull_daily_pnl` remains the EOD path when disabled;
- all exceptions are sanitized and do not stop the existing production workflow.

- [ ] **Step 4: Implement the factory and explicit read-only orchestration**

Add a private factory that constructs `WebullPnlBrokerReader`, `WebullPnlLedgerStore`, and `WebullPnlReconciler` from validated config and the existing preview store. `write_webull_synced_pnl` initializes Sheets, calls the reconciler, writes status on every result, and writes verified projections only on success.

Call `_run_webull_pnl_startup` once near the beginning of `run_production` after the trading date is validated but before strategy work. In `_run_production_eod_pnl`, choose the new final-mark path only when enabled; otherwise preserve the existing legacy method exactly.

- [ ] **Step 5: Add structural no-mutation tests**

Assert the new factory graph exposes no callable named `place_order`, `submit_order`, `replace_order`, `cancel_order`, or `close_order`. Assert imported safety constants remain literal `False` and `True` respectively.

- [ ] **Step 6: Run focused tests and commit**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest \
  tests/test_webull_config_safety.py \
  tests/test_webull_synced_pnl_bot.py \
  tests/test_production_eod_pnl.py \
  tests/test_webull_daily_pnl_bot.py \
  tests/test_production_workflow.py -q
```

Expected: PASS with zero failures.

```bash
git add trading_bot/config.py trading_bot/bot.py tests/test_webull_config_safety.py tests/test_webull_synced_pnl_bot.py tests/test_production_eod_pnl.py
git commit -m "Run read-only Webull P&L reconciliation"
```

---

### Task 7: Complete Readiness Proof and Verification

**Files:**
- Create: `tests/test_webull_synced_pnl_readiness.py`
- Modify only if the readiness test demonstrates a contract defect: the smallest owning production file from Tasks 1-6.

**Interfaces:**
- Consumes: all Tasks 1-6 public interfaces.
- Produces: no new production API; proves the composed read-only workflow.

- [ ] **Step 1: Write the failing complete cross-day readiness test**

Construct real local preview and P&L ledger stores under `tmp_path`, a fake paginated Webull trade client, a real `WebullPnlBrokerReader`, real reconciler, and a recording Sheets boundary. The broker scenario must contain:

- a matched 10-share BUY on 2026-08-26 at `$10.00` with Fibonacci target `$10.50`;
- a 16:05 position mark on 2026-08-26 at `$10.25`, leaving the trade OPEN with `$2.50` gross unrealized P&L;
- restart from the persisted ledger;
- a 4-share SELL on 2026-08-27 at `$10.75`, leaving 6 shares PARTIALLY CLOSED, `$3.00` gross realized P&L, and a fresh 6-share broker position;
- a later 6-share SELL on 2026-08-28 at `$9.50`, closing the trade with total gross realized P&L of `$0.00` across the lifecycle;
- duplicate boundary history groups on paginated reads;
- replay of every run with identical final ledger bytes and identical Sheets rows.

Assert the Fibonacci target being exceeded on the first date does not close the trade without a SELL.

- [ ] **Step 2: Run the readiness test and verify RED**

Run: `/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_synced_pnl_readiness.py -q`

Expected: FAIL only at the first real component-contract mismatch. Record the exact failure before any production correction.

- [ ] **Step 3: Correct only a demonstrated integration defect**

Change only the component that owns the demonstrated mismatch. Do not add broker mutations, continuous polling, alternate ledgers, or live-risk integration. Re-run the readiness test after every correction until GREEN.

- [ ] **Step 4: Add failure-preservation and safety assertions**

After one verified state, make the fake broker return a cyclic pagination cursor, a position mismatch, and an unmatched SELL in separate cases. Each must return a review outcome, leave ledger bytes unchanged, and write status only. Read the durable file as canonical lowercase text and assert no account ID, credential name/value, approval token, or raw response appears; stable client/broker order identities are allowed only inside this mode-0600 private ledger. Separately canonicalize all Sheets rows and assert they contain none of those secrets and no client or broker order ID.

Assert:

```python
from trading_bot.config import (
    WEBULL_ORDER_SUBMISSION_ENABLED,
    WEBULL_TRADING_KILL_SWITCH,
)

assert WEBULL_ORDER_SUBMISSION_ENABLED is False
assert WEBULL_TRADING_KILL_SWITCH is True
```

- [ ] **Step 5: Run all affected suites**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest \
  tests/test_webull_pnl_broker.py \
  tests/test_webull_pnl_ledger.py \
  tests/test_webull_pnl_reconciler.py \
  tests/test_webull_pnl_preview_link.py \
  tests/test_webull_pnl_sheets.py \
  tests/test_webull_synced_pnl_bot.py \
  tests/test_webull_synced_pnl_readiness.py \
  tests/test_webull_trade_history.py \
  tests/test_webull_trade_pnl_sheets.py \
  tests/test_production_eod_pnl.py \
  tests/test_production_workflow.py -q
```

Expected: all selected tests PASS with zero errors.

- [ ] **Step 6: Run complete verification**

```bash
git diff --check
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest -q
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -c 'from trading_bot.config import WEBULL_ORDER_SUBMISSION_ENABLED, WEBULL_TRADING_KILL_SWITCH; assert WEBULL_ORDER_SUBMISSION_ENABLED is False; assert WEBULL_TRADING_KILL_SWITCH is True; print("submission=False kill_switch=True")'
git status --short
```

Expected: clean diff, full suite PASS, safety output exactly `submission=False kill_switch=True`, and no `runtime/`, credential, raw payload, or log file staged.

- [ ] **Step 7: Commit the readiness proof**

```bash
git add tests/test_webull_synced_pnl_readiness.py
git commit -m "Prove Webull-synced P&L readiness"
```

Record the exact full-suite test count, affected-suite count, safety output, and any audited snapshot-correction behavior in the handoff.
