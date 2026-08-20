# Webull Order Idempotency and Reconciliation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a durable, duplicate-blocking live-order intent ledger and read-only Webull Order Detail reconciliation without enabling or routing real order submission.

**Architecture:** Keep real-order intent state separate from the existing paper ledger. Reserve deterministic client order IDs under a file lock, parse Webull Order Detail through a mutation-free adapter, and reconcile only already-tracked broker-eligible records through a monotonic state machine.

**Tech Stack:** Python 3.13, dataclasses, `hashlib`, `json`, `fcntl`, atomic `os.replace`, Webull OpenAPI Python SDK, pytest.

**Spec:** `docs/superpowers/specs/2026-08-20-webull-order-idempotency-reconciliation-design.md`

## Global Constraints

- `WEBULL_ORDER_SUBMISSION_ENABLED` remains hard-coded to `False`.
- `WEBULL_TRADING_KILL_SWITCH` remains hard-coded to `True`.
- `WEBULL_CAPITAL_DEPLOYMENT_FRACTION` remains `0.9`.
- No component may expose or call place, replace, modify, cancel, preview, batch-order, or generic raw-client methods.
- `production`, `live`, and scheduled routing must not invoke the new reconciler.
- Google Sheets remains reporting-only and is not an order source.
- Quick Flip production retirement and all Quick Flip research/history remain unchanged.
- Do not stage or commit any file under `runtime/`.
- Store credentials, access tokens, approval data, account IDs, and raw broker responses nowhere in the new ledger or diagnostic output.
- Use `../PythonProjects/bin/python -m pytest` from the repository root for every test command.
- Webull Order Detail field names and states follow the [official reference](https://developer.webull.com/apis/docs/reference/order-detail/): `total_quantity`, `filled_quantity`, `filled_price`, `limit_price`, and `PENDING|SUBMITTED|PARTIAL_FILLED|FILLED|CANCELLED|FAILED`.

## File Map

- Create `trading_bot/webull_live_order_store.py`: canonical identity, record validation, locking, atomic persistence, duplicate reservation, and lifecycle updates.
- Create `tests/test_webull_live_order_store.py`: identity, validation, durability, permissions, corruption, duplicate, and concurrency tests.
- Modify `trading_bot/config.py`: add only the ignored runtime store-path setting.
- Create `trading_bot/webull_order_status_client.py`: strictly read-only SDK adapter and strict Order Detail parser.
- Create `tests/test_webull_order_status_client.py`: Webull response mapping, validation, sanitized failure, and no-mutation-surface tests.
- Create `trading_bot/webull_order_reconciler.py`: identity verification, monotonic state reconciliation, failure preservation, and deterministic batch operation.
- Create `tests/test_webull_order_reconciler.py`: allowed/forbidden transitions, fill monotonicity, idempotency, isolation, and no-call behavior.
- Modify `trading_bot/bot.py`: add an explicit diagnostic method that constructs the store, status client, and reconciler only when called.
- Modify `main.py`: add the isolated `webull-order-reconcile [CLIENT_ORDER_ID]` CLI mode and sanitized display.
- Create `tests/test_webull_order_reconcile_mode.py`: CLI dispatch, output sanitization, usage, and routing isolation tests.
- Modify `tests/test_live_strategy_order.py`: prove production routing does not call order reconciliation.
- Modify `tests/test_production_workflow.py`: prove the scheduled `production` mode never calls order reconciliation.
- Modify `tests/test_preview_one_share_cap.py`: preserve all three safety settings in the final regression boundary.

---

### Task 1: Canonical Live-Order Identity and Record Validation

**Files:**
- Create: `trading_bot/webull_live_order_store.py`
- Create: `tests/test_webull_live_order_store.py`
- Modify: `trading_bot/config.py:330-350`

**Interfaces:**
- Consumes: `MANIPULATION_STRATEGY_NAME` and an injected New York trading `date`.
- Produces: `WebullOrderIntent`, `WebullLiveOrderRecord`, `WebullLiveOrderStoreError`, `build_order_identity(intent)`, and `WEBULL_LIVE_ORDER_STORE_FILE`.

- [ ] **Step 1: Write failing identity and validation tests**

Create `tests/test_webull_live_order_store.py` with fixed literals rather than expectations calculated by production helpers:

```python
from datetime import UTC, date, datetime

import pytest

from trading_bot.webull_live_order_store import (
    WebullLiveOrderRecord,
    WebullLiveOrderStoreError,
    WebullOrderIntent,
    build_order_identity,
    validate_live_order_record,
)


NOW = datetime(2026, 8, 20, 14, 0, tzinfo=UTC)


def intent(**overrides):
    values = {
        "strategy_name": "MANIPULATION_OPENING_15M",
        "trading_date": date(2026, 8, 20),
        "symbol": "OPEN",
        "side": "BUY",
        "quantity": 10,
        "limit_price": 4.25,
    }
    values.update(overrides)
    return WebullOrderIntent(**values)


def test_identity_is_deterministic_and_webull_safe():
    first = build_order_identity(intent())
    second = build_order_identity(intent(symbol="open"))

    assert first == second
    assert first.idempotency_key == (
        "0513ef8a5718647898bebc8c6c57e7f1"
        "bf3a7dbae83929144edf03a52622456f"
    )
    assert first.client_order_id == (
        "ctd0513ef8a5718647898bebc8c6c57e"
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("strategy_name", ""),
        ("symbol", ""),
        ("side", "SELL"),
        ("quantity", 0),
        ("limit_price", float("nan")),
        ("limit_price", float("inf")),
        ("limit_price", -1.0),
    ],
)
def test_invalid_intent_fails_closed(field, value):
    with pytest.raises(WebullLiveOrderStoreError):
        build_order_identity(intent(**{field: value}))


def test_record_rejects_inconsistent_exposure():
    identity = build_order_identity(intent())
    record = WebullLiveOrderRecord(
        idempotency_key=identity.idempotency_key,
        client_order_id=identity.client_order_id,
        strategy_name="MANIPULATION_OPENING_15M",
        trading_date=date(2026, 8, 20),
        symbol="OPEN",
        side="BUY",
        quantity=10,
        limit_price=4.25,
        proposed_exposure=42.49,
        state="RESERVED",
        created_at=NOW,
        updated_at=NOW,
    )

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="ORDER_EXPOSURE_MISMATCH",
    ):
        validate_live_order_record(record)
```

Add explicit parameterized cases for every record numeric field using `nan`, `inf`, and `-inf`; naive timestamps; unknown states; negative or excessive fill quantity; fill price without a fill; empty sanitized identifiers; and a `FILLED` state whose filled quantity is not the intended quantity.

- [ ] **Step 2: Run the Task 1 tests and verify RED**

Run:

```bash
../PythonProjects/bin/python -m pytest -q tests/test_webull_live_order_store.py
```

Expected: collection fails because `trading_bot.webull_live_order_store` does not exist.

- [ ] **Step 3: Implement the minimal identity and record types**

Create these exact public shapes in `trading_bot/webull_live_order_store.py`:

```python
@dataclass(frozen=True)
class WebullOrderIntent:
    strategy_name: str
    trading_date: date
    symbol: str
    side: str
    quantity: int
    limit_price: float


@dataclass(frozen=True)
class WebullOrderIdentity:
    idempotency_key: str
    client_order_id: str


@dataclass(frozen=True)
class WebullLiveOrderRecord:
    idempotency_key: str
    client_order_id: str
    strategy_name: str
    trading_date: date
    symbol: str
    side: str
    quantity: int
    limit_price: float
    proposed_exposure: float
    state: str
    created_at: datetime
    updated_at: datetime
    broker_order_id: str | None = None
    filled_quantity: float = 0.0
    filled_price: float | None = None
    last_reconciled_at: datetime | None = None
    failure_reason: str | None = None
```

Use the canonical string:

```python
canonical = "|".join([
    "v1",
    strategy_name,
    trading_date.isoformat(),
    symbol,
    "BUY",
    str(quantity),
    f"{limit_price:.4f}",
])
digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
identity = WebullOrderIdentity(
    idempotency_key=digest,
    client_order_id="ctd" + digest[:29],
)
```

`build_order_identity()` normalizes names/symbols, accepts only `BUY`, rejects booleans as quantities, requires an integer quantity above zero, and rejects non-finite/non-positive prices. `validate_live_order_record()` returns a normalized immutable copy, recomputes both identity values, requires `round(quantity * limit_price, 2)` exposure, validates UTC-aware timestamps and the complete state/fill invariants, and allows only sanitized uppercase failure codes matching `[A-Z0-9_:.-]+`.

Add to `trading_bot/config.py`:

```python
WEBULL_LIVE_ORDER_STORE_FILE = Path(
    os.getenv(
        "WEBULL_LIVE_ORDER_STORE_FILE",
        str(PROJECT_ROOT / "runtime" / "webull_live_order_intents.json"),
    )
)
```

- [ ] **Step 4: Run Task 1 tests and verify GREEN**

Run:

```bash
../PythonProjects/bin/python -m pytest -q tests/test_webull_live_order_store.py tests/test_webull_config_safety.py
```

Expected: all tests pass with no warnings.

- [ ] **Step 5: Commit Task 1**

```bash
git add trading_bot/webull_live_order_store.py trading_bot/config.py tests/test_webull_live_order_store.py
git commit -m "Add deterministic Webull order identities"
```

### Task 2: Locked Durable Reservation and Lifecycle Storage

**Files:**
- Modify: `trading_bot/webull_live_order_store.py`
- Modify: `tests/test_webull_live_order_store.py`

**Interfaces:**
- Consumes: Task 1's validated intent and record types.
- Produces: `WebullLiveOrderStore.reserve()`, `.load()`, `.get()`, `.mark_submission_unknown()`, `.record_reconciliation()`, `.record_failure()`, and `.reconcilable()`.

- [ ] **Step 1: Write failing durability and concurrency tests**

Add tests with these concrete assertions:

```python
def test_reservation_is_durable_private_and_duplicate_blocking(tmp_path):
    path = tmp_path / "live-orders.json"
    store = WebullLiveOrderStore(path)
    record = store.reserve(intent(), now=NOW)

    assert store.get(record.client_order_id) == record
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.lock_path.stat().st_mode) == 0o600

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="DUPLICATE_ORDER_INTENT",
    ):
        WebullLiveOrderStore(path).reserve(intent(), now=NOW)


def test_corrupt_store_is_not_overwritten(tmp_path):
    path = tmp_path / "live-orders.json"
    path.write_text("not-json", encoding="utf-8")

    with pytest.raises(
        WebullLiveOrderStoreError,
        match="LIVE_ORDER_STORE_UNAVAILABLE",
    ):
        WebullLiveOrderStore(path).reserve(intent(), now=NOW)

    assert path.read_text(encoding="utf-8") == "not-json"


def test_reserved_record_can_only_mark_submission_unknown(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    reserved = store.reserve(intent(), now=NOW)
    unknown = store.mark_submission_unknown(
        reserved.client_order_id,
        now=NOW + timedelta(seconds=1),
    )

    assert unknown.state == "SUBMISSION_UNKNOWN"
    assert unknown.updated_at > reserved.updated_at
```

Add a top-level multiprocessing worker and a spawn-based test that starts two processes against the same path and canonical intent. Assert exactly one returns `RESERVED` and exactly one returns `DUPLICATE_ORDER_INTENT`. Also add literal fixture tests for version mismatch, duplicate IDs, duplicate idempotency keys, incomplete records, rollback transitions, decreasing fills, changing immutable identity fields, deterministic reconcilable ordering, and terminal-state immutability.

- [ ] **Step 2: Run the new store tests and verify RED**

Run:

```bash
../PythonProjects/bin/python -m pytest -q tests/test_webull_live_order_store.py
```

Expected: failures report that `WebullLiveOrderStore` and its methods are missing.

- [ ] **Step 3: Implement locking, atomic storage, and transitions**

Implement these exact public methods: `__init__(path)`, `load()`, `get(client_order_id)`, `reserve(intent, *, now)`, `mark_submission_unknown(client_order_id, *, now)`, `record_reconciliation(client_order_id, *, state, broker_order_id, filled_quantity, filled_price, checked_at)`, `record_failure(client_order_id, *, reason, checked_at)`, and `reconcilable()`.

The reservation's locked core is:

```python
identity = build_order_identity(intent)
records = self._load_unlocked()
if identity.client_order_id in records or any(
    item.idempotency_key == identity.idempotency_key
    for item in records.values()
):
    raise WebullLiveOrderStoreError("DUPLICATE_ORDER_INTENT")
record = validate_live_order_record(WebullLiveOrderRecord(
    idempotency_key=identity.idempotency_key,
    client_order_id=identity.client_order_id,
    strategy_name=intent.strategy_name,
    trading_date=intent.trading_date,
    symbol=intent.symbol,
    side=intent.side,
    quantity=intent.quantity,
    limit_price=intent.limit_price,
    proposed_exposure=round(intent.quantity * intent.limit_price, 2),
    state="RESERVED",
    created_at=now,
    updated_at=now,
))
records[record.client_order_id] = record
self._save_unlocked(records)
return record
```

Every read-modify-write operation opens `path.with_suffix(path.suffix + ".lock")`, sets it to `0600`, holds `fcntl.LOCK_EX`, calls a private unlocked loader, validates the entire version-1 document, and writes through a `0600` temporary file plus `os.replace`. `load()` uses a shared lock. Never call a public locking method from inside another locked method.

`record_reconciliation()` enforces the exact transition table in the spec, immutable identity fields, nondecreasing fills, full quantity for `FILLED`, and same-terminal-state idempotency. `record_failure()` changes only `updated_at`, `last_reconciled_at`, and the sanitized `failure_reason`. `reconcilable()` returns only `SUBMISSION_UNKNOWN`, `SUBMITTED`, and `PARTIAL_FILLED`, sorted by `(created_at, client_order_id)`.

- [ ] **Step 4: Run store tests and verify GREEN**

Run:

```bash
../PythonProjects/bin/python -m pytest -q tests/test_webull_live_order_store.py tests/test_webull_paper_order_store.py tests/test_webull_approval_store.py
```

Expected: all tests pass and no repository `runtime/` file is created by tests.

- [ ] **Step 5: Commit Task 2**

```bash
git add trading_bot/webull_live_order_store.py tests/test_webull_live_order_store.py
git commit -m "Persist duplicate-blocking Webull order intents"
```

### Task 3: Strict Read-Only Webull Order Detail Client

**Files:**
- Create: `trading_bot/webull_order_status_client.py`
- Create: `tests/test_webull_order_status_client.py`

**Interfaces:**
- Consumes: existing `build_secure_webull_api_client()` and Webull SDK `TradeClient`.
- Produces: `WebullBrokerOrderStatus`, `WebullOrderStatusClient`, and `WebullOrderStatusError`.

- [ ] **Step 1: Write failing parser and adapter tests**

Create a complete response fixture with the official simple-order shape:

```python
ORDER_DETAIL = {
    "client_order_id": "ctd11111111111111111111111111111",
    "combo_type": "NORMAL",
    "orders": [{
        "client_order_id": "ctd11111111111111111111111111111",
        "order_id": "broker-1",
        "symbol": "OPEN",
        "side": "BUY",
        "status": "PARTIAL_FILLED",
        "order_type": "LIMIT",
        "instrument_type": "EQUITY",
        "entrust_type": "QTY",
        "total_quantity": "10.00000",
        "filled_quantity": "4.00000",
        "filled_price": "4.2400",
        "limit_price": "4.2500",
    }],
}


class FakeResponse:
    def __init__(self, payload, *, status_code=200, json_error=None):
        self.payload = payload
        self.status_code = status_code
        self.json_error = json_error
        self.text = "raw broker response"

    def json(self):
        if self.json_error is not None:
            raise self.json_error
        return self.payload


class FakeOrderClient:
    def __init__(self, response):
        self.response = response
        self.requested = None

    def get_order_detail(self, account_id, client_order_id):
        self.requested = (account_id, client_order_id)
        return self.response


def fake_trade_client(payload):
    return SimpleNamespace(
        account_v2=SimpleNamespace(
            get_account_list=lambda: FakeResponse([{
                "account_id": "account-1",
                "account_type": "CASH",
            }]),
        ),
        order_v3=FakeOrderClient(FakeResponse(payload)),
    )


def test_reads_single_order_detail_with_selected_account():
    trade_client = fake_trade_client(ORDER_DETAIL)
    result = WebullOrderStatusClient(
        trade_client=trade_client
    ).get_order_status(
        "ctd11111111111111111111111111111"
    )

    assert trade_client.order_v3.requested == (
        "account-1",
        "ctd11111111111111111111111111111",
    )
    assert result.local_state == "PARTIAL_FILLED"
    assert result.filled_quantity == 4.0
    assert result.filled_price == 4.24


@pytest.mark.parametrize(
    ("broker_status", "local_state"),
    [
        ("PENDING", "SUBMITTED"),
        ("SUBMITTED", "SUBMITTED"),
        ("PARTIAL_FILLED", "PARTIAL_FILLED"),
        ("FILLED", "FILLED"),
        ("CANCELLED", "CANCELLED"),
        ("FAILED", "FAILED"),
    ],
)
def test_maps_documented_statuses(broker_status, local_state):
    payload = deepcopy(ORDER_DETAIL)
    payload["orders"][0]["status"] = broker_status
    result = parse_order_detail(payload, expected_client_order_id=payload["client_order_id"])
    assert result.local_state == local_state
```

Add explicit failing cases for zero/multiple accounts, non-200 account/detail responses, invalid JSON, top-level/nested client-ID disagreement, non-`NORMAL` combo, zero/multiple order records, absent required identity fields, unsupported status, non-`LIMIT` order type, non-equity instrument type, non-`QTY` entrust type, non-finite/negative quantities and prices, filled quantity above total, and raw response text containing a secret. Assert all errors are stable codes and never include the raw text. Accept `EQUITY` and Webull's documented example spelling `STOCK`, normalizing both to `EQUITY`.

- [ ] **Step 2: Run status-client tests and verify RED**

Run:

```bash
../PythonProjects/bin/python -m pytest -q tests/test_webull_order_status_client.py
```

Expected: collection fails because `trading_bot.webull_order_status_client` does not exist.

- [ ] **Step 3: Implement the mutation-free adapter**

Create:

```python
@dataclass(frozen=True)
class WebullBrokerOrderStatus:
    client_order_id: str
    broker_order_id: str
    symbol: str
    side: str
    local_state: str
    instrument_type: str
    order_type: str
    total_quantity: float
    filled_quantity: float
    filled_price: float | None
    limit_price: float | None


class WebullOrderStatusClient:
    def __init__(self, trade_client: Any | None = None) -> None:
        self._trade_client = trade_client or self._build_trade_client()

    def get_order_status(
        self,
        client_order_id: str,
    ) -> WebullBrokerOrderStatus:
        account = self._get_single_account()
        response = self._trade_client.order_v3.get_order_detail(
            account.account_id,
            client_order_id,
        )
        payload = self._read_json_response(response)
        return parse_order_detail(
            payload,
            expected_client_order_id=client_order_id,
        )
```

The constructor follows `WebullAccountSnapshotClient`: injected clients are used directly; otherwise `_build_trade_client()` validates Webull credentials, calls `build_secure_webull_api_client()`, and constructs `TradeClient`. `_get_single_account()` parses exactly one account through `parse_account_list()`. `_read_json_response()` accepts only HTTP 200 and a successful `.json()` call. `get_order_status()` calls only `order_v3.get_order_detail(account_id, client_order_id)` and delegates strict parsing to `parse_order_detail()`.

Convert SDK/network exceptions to `ORDER_DETAIL_REQUEST_FAILED`; non-200 to `ORDER_DETAIL_HTTP_ERROR`; invalid JSON to `ORDER_DETAIL_INVALID_JSON`; response validation to stable `ORDER_DETAIL_*` codes. Never include `response.text`, credentials, account ID, or raw payload data in errors.

- [ ] **Step 4: Run status-client tests and verify GREEN**

Run:

```bash
../PythonProjects/bin/python -m pytest -q tests/test_webull_order_status_client.py tests/test_webull_account_snapshot.py tests/test_webull_sdk_security.py
```

Expected: all tests pass and `WebullOrderStatusClient` has none of `place_order`, `submit_order`, `replace_order`, `modify_order`, `cancel_order`, `preview_order`, or `trade_client` as public attributes.

- [ ] **Step 5: Commit Task 3**

```bash
git add trading_bot/webull_order_status_client.py tests/test_webull_order_status_client.py
git commit -m "Add read-only Webull order status client"
```

### Task 4: Fail-Closed Order Reconciliation

**Files:**
- Create: `trading_bot/webull_order_reconciler.py`
- Create: `tests/test_webull_order_reconciler.py`

**Interfaces:**
- Consumes: `WebullLiveOrderStore` and `WebullOrderStatusClient.get_order_status()`.
- Produces: `WebullOrderReconciler.reconcile_one()`, `.reconcile_all()`, and `WebullOrderReconciliationResult`.

- [ ] **Step 1: Write failing reconciliation tests**

Use a real temporary store and a narrow fake status client:

```python
class FakeStatusClient:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def get_order_status(self, client_order_id):
        self.calls.append(client_order_id)
        if self.error is not None:
            raise self.error
        return self.result


def status(**overrides):
    values = {
        "client_order_id": "ctd0513ef8a5718647898bebc8c6c57e",
        "broker_order_id": "broker-1",
        "symbol": "OPEN",
        "side": "BUY",
        "local_state": "SUBMITTED",
        "instrument_type": "EQUITY",
        "order_type": "LIMIT",
        "total_quantity": 10.0,
        "filled_quantity": 0.0,
        "filled_price": None,
        "limit_price": 4.25,
    }
    values.update(overrides)
    return WebullBrokerOrderStatus(**values)


def tracked_store(tmp_path, *, state):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    record = store.reserve(intent(), now=CREATED_AT)
    if state != "RESERVED":
        record = store.mark_submission_unknown(
            record.client_order_id,
            now=ATTEMPTED_AT,
        )
    if state == "SUBMITTED":
        record = store.record_reconciliation(
            record.client_order_id,
            state="SUBMITTED",
            broker_order_id="broker-1",
            filled_quantity=0.0,
            filled_price=None,
            checked_at=CHECKED_AT,
        )
    return store, record


def test_partial_fill_reconciles_tracked_unknown_order(tmp_path):
    store, record = tracked_store(
        tmp_path,
        state="SUBMISSION_UNKNOWN",
    )
    client = FakeStatusClient(status(
        local_state="PARTIAL_FILLED",
        total_quantity=10.0,
        filled_quantity=4.0,
        filled_price=4.24,
    ))
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=client,
        clock=lambda: CHECKED_AT,
    )

    result = reconciler.reconcile_one(record.client_order_id)

    assert result.previous_state == "SUBMISSION_UNKNOWN"
    assert result.current_state == "PARTIAL_FILLED"
    assert result.outcome == "RECONCILED"
    assert store.get(record.client_order_id).filled_quantity == 4.0


def test_untracked_id_makes_no_webull_call(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    client = FakeStatusClient(status())
    reconciler = WebullOrderReconciler(store=store, status_client=client)

    with pytest.raises(
        WebullOrderReconciliationError,
        match="ORDER_INTENT_NOT_TRACKED",
    ):
        reconciler.reconcile_one("ctd22222222222222222222222222222")

    assert client.calls == []


def test_identity_mismatch_preserves_state(tmp_path):
    store, record = tracked_store(tmp_path, state="SUBMITTED")
    client = FakeStatusClient(status(symbol="RIVN"))
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=client,
        clock=lambda: CHECKED_AT,
    )

    result = reconciler.reconcile_one(record.client_order_id)

    assert result.current_state == "SUBMITTED"
    assert result.outcome == "MANUAL_REVIEW_REQUIRED"
    persisted = store.get(record.client_order_id)
    assert persisted.state == "SUBMITTED"
    assert persisted.failure_reason == "BROKER_ORDER_IDENTITY_MISMATCH"
```

Add a literal transition matrix covering every allowed path and every regression/terminal mutation. Add tests for decreasing/excess fills, `FILLED` without full quantity, limit-price mismatch, network/status-client failure, unknown status, repeated identical status, naive clock, batch deterministic order, and batch isolation where one failed record does not stop later records.

- [ ] **Step 2: Run reconciler tests and verify RED**

Run:

```bash
../PythonProjects/bin/python -m pytest -q tests/test_webull_order_reconciler.py
```

Expected: collection fails because `trading_bot.webull_order_reconciler` does not exist.

- [ ] **Step 3: Implement reconciliation and identity verification**

Create:

```python
@dataclass(frozen=True)
class WebullOrderReconciliationResult:
    client_order_id: str
    symbol: str
    previous_state: str
    current_state: str
    outcome: str


class WebullOrderReconciler:
    def __init__(self, *, store, status_client, clock=None) -> None:
        self.store = store
        self.status_client = status_client
        self.clock = clock or (lambda: datetime.now(UTC))

    def reconcile_one(
        self,
        client_order_id: str,
    ) -> WebullOrderReconciliationResult:
        record = self._require_reconcilable_record(client_order_id)
        status = self.status_client.get_order_status(client_order_id)
        self._verify_identity(record, status)
        updated = self.store.record_reconciliation(
            client_order_id,
            state=status.local_state,
            broker_order_id=status.broker_order_id,
            filled_quantity=status.filled_quantity,
            filled_price=status.filled_price,
            checked_at=self.clock(),
        )
        return self._result(record, updated, "RECONCILED")

    def reconcile_all(self) -> list[WebullOrderReconciliationResult]:
        return [
            self._reconcile_isolated(record.client_order_id)
            for record in self.store.reconcilable()
        ]
```

`_require_reconcilable_record()` reads the local record before any Webull call and rejects untracked or `RESERVED` IDs. Explicit reconciliation may query a terminal record so the store can prove same-terminal-state idempotency; batch reconciliation excludes terminal records. `_verify_identity()` compares client ID, symbol, side, total quantity, `EQUITY`, `LIMIT`, and optional limit price. `_result()` copies only sanitized result fields. `_reconcile_isolated()` catches one record's error, records a stable failure when possible, and returns `MANUAL_REVIEW_REQUIRED` so batch processing continues.

On status-client errors, identity mismatch, or transition/fill violations, call `store.record_failure()` with a stable sanitized reason and return `MANUAL_REVIEW_REQUIRED` without changing lifecycle state.

`reconcile_all()` iterates `store.reconcilable()` and returns one result per record in its deterministic order. It catches per-record reconciliation errors, persists an isolated stable failure when possible, and continues.

- [ ] **Step 4: Run reconciler and component tests and verify GREEN**

Run:

```bash
../PythonProjects/bin/python -m pytest -q tests/test_webull_order_reconciler.py tests/test_webull_live_order_store.py tests/test_webull_order_status_client.py
```

Expected: all tests pass, unknown outcomes remain duplicate-blocking, and repeated reconciliation makes no duplicate record.

- [ ] **Step 5: Commit Task 4**

```bash
git add trading_bot/webull_order_reconciler.py tests/test_webull_order_reconciler.py
git commit -m "Reconcile tracked Webull order states"
```

### Task 5: Isolated Read-Only Diagnostic Routing and Final Verification

**Files:**
- Modify: `trading_bot/bot.py:4950-5025`
- Modify: `main.py:11-26,199-330`
- Create: `tests/test_webull_order_reconcile_mode.py`
- Modify: `tests/test_live_strategy_order.py`
- Modify: `tests/test_production_workflow.py`
- Modify: `tests/test_preview_one_share_cap.py`

**Interfaces:**
- Consumes: `WebullOrderReconciler.reconcile_one()` and `.reconcile_all()`.
- Produces: `TradingBot.reconcile_webull_orders(client_order_id: str | None = None) -> list[WebullOrderReconciliationResult]` and CLI mode `webull-order-reconcile [CLIENT_ORDER_ID]`.

- [ ] **Step 1: Write failing diagnostic-routing tests**

Create `tests/test_webull_order_reconcile_mode.py`:

```python
def test_main_routes_single_tracked_order_reconciliation(monkeypatch, capsys):
    calls = []

    class FakeBot:
        def reconcile_webull_orders(self, client_order_id=None):
            calls.append(client_order_id)
            return [SimpleNamespace(
                client_order_id="ctd11111111111111111111111111111",
                symbol="OPEN",
                previous_state="SUBMITTED",
                current_state="FILLED",
                outcome="RECONCILED",
            )]

    monkeypatch.setattr(main_module, "TradingBot", FakeBot)
    monkeypatch.setattr(
        sys,
        "argv",
        ["main.py", "webull-order-reconcile", "ctd11111111111111111111111111111"],
    )

    assert main_module.main() == 0
    assert calls == ["ctd11111111111111111111111111111"]
    output = capsys.readouterr().out
    assert "OPEN" in output
    assert "SUBMITTED -> FILLED" in output


def test_diagnostic_output_excludes_sensitive_values(monkeypatch, capsys):
    class FakeBot:
        def reconcile_webull_orders(self, client_order_id=None):
            return [SimpleNamespace(
                client_order_id="ctd11111111111111111111111111111",
                symbol="OPEN",
                previous_state="SUBMITTED",
                current_state="SUBMITTED",
                outcome="MANUAL_REVIEW_REQUIRED",
            )]

    monkeypatch.setattr(main_module, "TradingBot", FakeBot)
    monkeypatch.setattr(
        sys,
        "argv",
        ["main.py", "webull-order-reconcile"],
    )
    assert main_module.main() == 1
    output = capsys.readouterr().out
    assert "account-1" not in output
    assert "WEBULL_APP_SECRET" not in output
    assert "raw broker response" not in output
```

Add tests for no-ID batch dispatch, too many arguments returning usage code `2`, empty batch success, manual-review result returning `1`, and inclusion in `AVAILABLE_MODES`. In `tests/test_live_strategy_order.py`, add `reconcile_webull_orders()` to the `TradingBot` test double so it raises `AssertionError`, then run `run_live_tracker()` and prove the method is never called. In `tests/test_production_workflow.py`, add the same raising method in `make_bot()`, then run `run_production()` through the before-open and after-opening cases to prove scheduled production never calls it. In `tests/test_preview_one_share_cap.py`, import and assert all three exact safety settings.

- [ ] **Step 2: Run routing tests and verify RED**

Run:

```bash
../PythonProjects/bin/python -m pytest -q \
  tests/test_webull_order_reconcile_mode.py \
  tests/test_live_strategy_order.py \
  tests/test_production_workflow.py \
  tests/test_preview_one_share_cap.py
```

Expected: failures show the mode and `TradingBot.reconcile_webull_orders()` are absent.

- [ ] **Step 3: Add the diagnostic method and CLI mode**

In `TradingBot`, construct dependencies only inside the explicit method:

```python
def reconcile_webull_orders(
    self,
    client_order_id: str | None = None,
) -> list[WebullOrderReconciliationResult]:
    store = WebullLiveOrderStore()
    if client_order_id is None and not store.reconcilable():
        return []
    reconciler = WebullOrderReconciler(
        store=store,
        status_client=WebullOrderStatusClient(),
    )
    if client_order_id is None:
        return reconciler.reconcile_all()
    return [reconciler.reconcile_one(client_order_id)]
```

Add `webull-order-reconcile` to `AVAILABLE_MODES`. Accept zero or one client order ID after the mode. Print one sanitized line per result in this exact shape:

```text
CLIENT_ORDER_ID SYMBOL PREVIOUS_STATE -> CURRENT_STATE OUTCOME
```

Return `0` only when every result outcome is `RECONCILED` and return `1` for manual-review/error outcomes. Return `2` for invalid arguments. Do not add calls from any other mode.

- [ ] **Step 4: Run affected Webull, live, parallel, and routing tests**

Run:

```bash
../PythonProjects/bin/python -m pytest -q \
  tests/test_webull_*.py \
  tests/test_preview_dynamic_exposure.py \
  tests/test_live_strategy_order.py \
  tests/test_quick_flip_parallel_integration.py \
  tests/test_production_workflow.py
```

Expected: all affected tests pass with no warnings.

- [ ] **Step 5: Run the complete suite and explicit invariant checks**

Run:

```bash
../PythonProjects/bin/python -m pytest -q
../PythonProjects/bin/python -c 'from trading_bot.config import WEBULL_ORDER_SUBMISSION_ENABLED, WEBULL_TRADING_KILL_SWITCH, WEBULL_CAPITAL_DEPLOYMENT_FRACTION; assert WEBULL_ORDER_SUBMISSION_ENABLED is False; assert WEBULL_TRADING_KILL_SWITCH is True; assert WEBULL_CAPITAL_DEPLOYMENT_FRACTION == 0.9; print("submission=False kill_switch=True deployment_fraction=0.9")'
git diff --check
git status --short
```

Expected: full suite passes; the invariant command prints the three expected values; `git diff --check` is empty; `runtime/` remains untracked and unstaged.

- [ ] **Step 6: Request independent code review and fix all Critical/Important findings**

Give the reviewer the approved spec, this plan, the base commit, the current commit, affected/full test evidence, and the explicit instruction to inspect for broker mutation surfaces, duplicate races, state regression, identity mismatch handling, secret leakage, and production-routing changes.

Expected: final review verdict is `Ready to merge: Yes`; rerun Steps 4 and 5 after any fix.

- [ ] **Step 7: Commit Task 5 without runtime data**

```bash
git add \
  trading_bot/bot.py \
  main.py \
  tests/test_webull_order_reconcile_mode.py \
  tests/test_live_strategy_order.py \
  tests/test_production_workflow.py \
  tests/test_preview_one_share_cap.py
git status --short
git commit -m "Add read-only Webull order reconciliation mode"
```

Confirm the staged file list contains no `runtime/` path before committing.

## Completion Checklist

- [ ] Every production behavior was introduced only after its failing regression was observed.
- [ ] Durable reservation wins exactly once under concurrent attempts.
- [ ] Unknown or contradictory broker state remains duplicate-blocking.
- [ ] No live submission, replacement, modification, cancellation, preview, or batch surface was added.
- [ ] Diagnostic routing is explicit and absent from production/live/scheduled paths.
- [ ] Credentials, account IDs, approval data, and raw broker payloads are absent from storage and output.
- [ ] Store and lock files use `0600`; writes are atomic.
- [ ] All affected tests and the complete suite pass freshly.
- [ ] Independent review has no unresolved Critical or Important findings.
- [ ] `runtime/` is untracked and unstaged.
