# Webull Broker Daily-Loss Gate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Require a fresh, verified whole-account Webull P&L decision before an approval can become a paper order or reach the future live-order boundary.

**Architecture:** Add one read-only risk module that composes the existing `WebullPnlReconciler`, calculates New York realized plus current unrealized P&L, and returns a sanitized fail-closed decision. Require that decision at both approval claim methods, inject the gate into paper submission and `TradingBot`, and prove the complete local flow without broker mutations.

**Tech Stack:** Python 3, immutable dataclasses, `datetime`/`zoneinfo`, existing Webull P&L ledger and approval/paper services, pytest.

**Spec:** `docs/superpowers/specs/2026-08-29-webull-broker-daily-loss-gate-design.md`

## Global Constraints

- Default whole-account maximum daily loss is exactly `$50.00`; `WEBULL_MAX_DAILY_LOSS` accepts only a finite positive override.
- Daily risk is today's New York realized P&L plus current unrealized P&L for the entire verified Webull account, including protected personal holdings.
- Broker truth is eligible from age zero through exactly 60 seconds; older or future truth blocks.
- Missing, stale, incomplete, mismatched, unavailable, or non-finite truth never defaults to zero and never authorizes execution.
- Informational previews and approval creation/confirmation remain available while approval consumption and new paper/future-live entries are blocked.
- The entry gate must never block a protective reduce-only exit.
- `WEBULL_ORDER_SUBMISSION_ENABLED` remains exactly `False`; `WEBULL_TRADING_KILL_SWITCH` remains exactly `True`.
- Google Sheets remains reporting-only. No broker mutation, scheduler, background polling, credential, account identifier, raw response, runtime ledger, or log artifact may be committed.
- Every production change follows strict red-green-refactor and records exact RED/GREEN output in its task report.

---

### Task 1: Build the Whole-Account Broker Risk Evaluator

**Files:**
- Create: `trading_bot/webull_broker_risk.py`
- Create: `tests/test_webull_broker_risk.py`
- Modify: `trading_bot/webull_pnl_reconciler.py`
- Modify: `tests/test_webull_pnl_reconciler.py`

**Interfaces:**
- Consumes: `WebullPnlReconciler.reconcile(*, target_date: str, final_mark: bool) -> WebullPnlReconciliationResult` and the immutable P&L ledger types. The result gains optional `observed_at` for the current broker read.
- Produces: `WebullBrokerRiskError`, `configured_webull_max_daily_loss()`, immutable `WebullBrokerRiskDecision`, and `WebullBrokerDailyLossGate.evaluate(*, target_date: str)`.

- [ ] **Step 1: Write real-state test factories and configuration tests**

Create a recording reconciler and construct real `WebullPnlLedgerState`, `WebullPnlRealizedMatch`, and `WebullPnlTrade` instances. Add:

```python
NOW = datetime(2026, 8, 30, 14, 30, tzinfo=UTC)

class RecordingReconciler:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def reconcile(self, *, target_date, final_mark):
        self.calls.append((target_date, final_mark))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

def test_default_daily_loss_is_fifty(monkeypatch):
    monkeypatch.delenv("WEBULL_MAX_DAILY_LOSS", raising=False)
    assert configured_webull_max_daily_loss() == 50.0

@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "bad"])
def test_invalid_limit_blocks(monkeypatch, value):
    monkeypatch.setenv("WEBULL_MAX_DAILY_LOSS", value)
    decision = gate_for(verified_state()).evaluate(target_date="2026-08-30")
    assert decision.allowed is False
    assert decision.reason == "INVALID_WEBULL_MAX_DAILY_LOSS"
    assert decision.max_daily_loss is None
```

Add a reconciler regression in `tests/test_webull_pnl_reconciler.py`: run two economically identical broker snapshots with different observation times, assert the second result reuses the same state generation and durable `state.verified_at`, and assert `second.observed_at` equals the newer broker observation time.

- [ ] **Step 2: Run RED**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_broker_risk.py -q
```

Expected: collection fails because `trading_bot.webull_broker_risk` does not exist, and the reconciler regression fails because results do not expose current `observed_at`.

- [ ] **Step 3: Implement configuration and public types**

Create:

```python
class WebullBrokerRiskError(RuntimeError):
    pass

@dataclass(frozen=True)
class WebullBrokerRiskDecision:
    allowed: bool
    reason: str
    trading_date: str
    verified_at: datetime | None
    generation: int | None
    daily_realized_pnl: float | None
    current_unrealized_pnl: float | None
    marked_pnl: float | None
    max_daily_loss: float | None
    remaining_daily_loss: float | None

def configured_webull_max_daily_loss() -> float:
    raw = os.getenv("WEBULL_MAX_DAILY_LOSS", "50.00")
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as error:
        raise WebullBrokerRiskError("INVALID_WEBULL_MAX_DAILY_LOSS") from error
    if not math.isfinite(value) or value <= 0:
        raise WebullBrokerRiskError("INVALID_WEBULL_MAX_DAILY_LOSS")
    return round(value, 2)
```

`WebullBrokerDailyLossGate.__init__` accepts `reconciler`, `clock=lambda: datetime.now(UTC)`, `max_snapshot_age_seconds=60`, and `max_daily_loss=None`. `evaluate()` must always call `reconciler.reconcile(target_date=target_date, final_mark=False)` and return only allowlisted reasons.

Append `observed_at: datetime | None = None` to `WebullPnlReconciliationResult`. Populate it from `broker.observed_at` on both committed and unchanged successful paths. Failed/review-required results retain `None`. Gate freshness uses `result.observed_at`; it does not use durable `state.verified_at`.

- [ ] **Step 4: Add RED/GREEN calculation and freshness tests one behavior at a time**

Add tests proving:

```python
@pytest.mark.parametrize(
    ("unrealized", "allowed", "reason"),
    [(-49.99, True, "BROKER_RISK_APPROVED"),
     (-50.00, False, "BROKER_DAILY_LOSS_LIMIT_REACHED")],
)
def test_loss_boundary(unrealized, allowed, reason):
    decision = gate_for(
        verified_state(trades=(open_trade(unrealized),)),
        max_daily_loss=50,
    ).evaluate(target_date="2026-08-30")
    assert decision.allowed is allowed
    assert decision.reason == reason
```

Also prove prior-day BUY/today SELL realized P&L uses the New York SELL date; all open/partial trades contribute unrealized P&L; gains offset losses; exactly 60 seconds allows; 60.001 seconds, future/naive timestamps, wrong date, missing state, inconsistent result flags, reconciliation exceptions, non-finite values, and missing unrealized marks block. Call `evaluate` twice and assert two `("2026-08-30", False)` reconciliations.

Implement each minimal branch only after its focused test fails for the expected reason. Sum today's `gross_realized_pnl` from verified matches and all open/partial `gross_unrealized_pnl`; round totals to two decimals and block equality with the limit.

- [ ] **Step 5: Verify and commit Task 1**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_broker_risk.py tests/test_webull_pnl_reconciler.py tests/test_webull_pnl_ledger.py -q
git diff --check
git add trading_bot/webull_broker_risk.py trading_bot/webull_pnl_reconciler.py tests/test_webull_broker_risk.py tests/test_webull_pnl_reconciler.py
git commit -m "Add fail-closed Webull daily loss gate"
```

---

### Task 2: Require Broker Risk at Approval Consumption

**Files:**
- Modify: `trading_bot/webull_approval.py`
- Modify: `tests/test_webull_approval.py`

**Interfaces:**
- Consumes: `WebullBrokerRiskDecision` from Task 1.
- Produces: both claim methods accept `broker_risk: WebullBrokerRiskDecision | None = None` and reject unsafe authority before consumption.

- [ ] **Step 1: Write failing approval-preservation tests**

For both `claim_for_submission` and `claim_for_paper_submission`, omit `broker_risk` and require:

```python
with pytest.raises(
    WebullApprovalError,
    match="^BROKER_RISK_CHECK_FAILED:BROKER_RISK_DECISION_MISSING$",
):
    claim()
assert queue.status(ticket.approval_id) == "APPROVED"
```

Pass a blocked decision and require `BROKER_RISK_CHECK_FAILED:BROKER_DAILY_LOSS_LIMIT_REACHED`. Add stale and future allowed-decision regressions using `MutableClock`; every rejection leaves status `APPROVED`.

- [ ] **Step 2: Run RED**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_approval.py -q
```

Expected: missing/blocked risk authority does not yet stop paper consumption.

- [ ] **Step 3: Implement one shared validator**

Add `_require_broker_risk(self, decision)` and call it after token/status/fingerprint validation but before kill switch, submission-enabled, account-safety, or mutation logic in both claim methods. Its first branches are exact:

```python
if decision is None:
    raise WebullApprovalError(
        "BROKER_RISK_CHECK_FAILED:BROKER_RISK_DECISION_MISSING"
    )
if not isinstance(decision, WebullBrokerRiskDecision):
    raise WebullApprovalError(
        "BROKER_RISK_CHECK_FAILED:BROKER_RISK_RESULT_INVALID"
    )
if not decision.allowed or decision.reason != "BROKER_RISK_APPROVED":
    raise WebullApprovalError(f"BROKER_RISK_CHECK_FAILED:{decision.reason}")
```

Then require aware queue/verified timestamps, matching New York date, and age from zero through 60 seconds. Map malformed, future, and stale decisions to the spec's codes.

Also require a positive generation; finite non-`None` realized, unrealized, marked, limit, and remaining values; `marked == round(realized + unrealized, 2)`; `remaining == round(max(limit + marked, 0), 2)`; and `marked > -limit` for an allowed decision. Any inconsistency raises `BROKER_RISK_CHECK_FAILED:BROKER_RISK_RESULT_INVALID`.

- [ ] **Step 4: Update existing allowed-path tests explicitly**

Pass a fresh allowed decision to every existing claim test that expects to reach later checks. Preserve kill-switch, submission-disabled, fingerprint, account, exposure, consumption, persistence, and rollback assertions. Never add an implicit allow default.

- [ ] **Step 5: Verify and commit Task 2**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_approval.py tests/test_webull_approval_store.py tests/test_webull_safety.py -q
git diff --check
git add trading_bot/webull_approval.py tests/test_webull_approval.py
git commit -m "Require broker risk before approval claims"
```

---

### Task 3: Gate Paper Orders Before Approval Consumption

**Files:**
- Modify: `trading_bot/webull_paper_order_service.py`
- Modify: `tests/test_webull_paper_order_service.py`

**Interfaces:**
- Consumes: injected `broker_risk_gate.evaluate(*, target_date: str) -> WebullBrokerRiskDecision`.
- Produces: paper submission evaluates broker risk before account snapshot, claim, or order persistence.

- [ ] **Step 1: Add a deterministic fake gate to existing fixtures**

```python
class FakeBrokerRiskGate:
    def __init__(self, decision):
        self.decision = decision
        self.calls = []

    def evaluate(self, *, target_date):
        self.calls.append(target_date)
        if isinstance(self.decision, Exception):
            raise self.decision
        return self.decision
```

Inject a fresh allowed decision into every existing success/later-failure service fixture.

- [ ] **Step 2: Write blocked and failed gate regressions, then run RED**

At the fixed service clock, inject `BROKER_DAILY_LOSS_LIMIT_REACHED` and assert exact service error, `gate.calls == ["2026-08-06"]`, `snapshot.calls == 0`, approval remains `APPROVED`, and store stays `{}`. Repeat for a gate exception, mapped to `BROKER_RISK_CHECK_FAILED:BROKER_RISK_RECONCILIATION_FAILED`.

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_paper_order_service.py -q
```

Expected: constructor/invocation assertions fail because the dependency is absent.

- [ ] **Step 3: Implement exact service ordering**

After local paper risk allows and before account read, derive `target_date` from `submitted_at.astimezone(ZoneInfo("America/New_York"))`. Evaluate the gate, sanitize exceptions, reject a non-decision, reject blocked decisions, then pass `broker_risk=broker_risk` into `claim_for_paper_submission`.

```python
try:
    broker_risk = self.broker_risk_gate.evaluate(target_date=target_date)
except Exception:
    raise WebullPaperOrderServiceError(
        "BROKER_RISK_CHECK_FAILED:BROKER_RISK_RECONCILIATION_FAILED"
    ) from None
if not isinstance(broker_risk, WebullBrokerRiskDecision):
    raise WebullPaperOrderServiceError(
        "BROKER_RISK_CHECK_FAILED:BROKER_RISK_RESULT_INVALID"
    )
if not broker_risk.allowed:
    raise WebullPaperOrderServiceError(
        f"BROKER_RISK_CHECK_FAILED:{broker_risk.reason}"
    )
```

- [ ] **Step 4: Verify ordering, rollback, and commit**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_paper_order_service.py tests/test_webull_paper_risk.py tests/test_webull_paper_order_store.py -q
git diff --check
git add trading_bot/webull_paper_order_service.py tests/test_webull_paper_order_service.py
git commit -m "Gate paper orders on fresh broker P and L"
```

---

### Task 4: Wire the Gate into TradingBot Without Blocking Previews

**Files:**
- Modify: `trading_bot/bot.py`
- Modify: `tests/test_webull_synced_pnl_bot.py`
- Modify: `tests/test_webull_integrated_paper_approval.py`

**Interfaces:**
- Consumes: `TradingBot._build_webull_pnl_reconciler()` and `WebullBrokerDailyLossGate`.
- Produces: `_build_webull_broker_risk_gate()` and gated paper service wiring; preview and approval creation/confirmation remain untouched.

- [ ] **Step 1: Write bot wiring RED tests**

Patch the gate constructor and assert `_build_webull_broker_risk_gate()` receives the reconciler returned by `_build_webull_pnl_reconciler`. Patch `WebullPaperOrderService` and assert `submit_webull_paper_order` provides `broker_risk_gate`. Add a characterization test proving preview approval request/confirmation never constructs or invokes the gate.

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_synced_pnl_bot.py tests/test_webull_integrated_paper_approval.py -q
```

Expected: builder and service dependency assertions fail.

- [ ] **Step 2: Implement minimal composition**

```python
def _build_webull_broker_risk_gate(self) -> WebullBrokerDailyLossGate:
    return WebullBrokerDailyLossGate(
        reconciler=self._build_webull_pnl_reconciler(),
    )
```

Pass this gate to `WebullPaperOrderService`. Do not add it to preview generation, ticket creation, or confirmation.

- [ ] **Step 3: Verify and commit Task 4**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_synced_pnl_bot.py tests/test_webull_integrated_paper_approval.py tests/test_webull_config_safety.py -q
git diff --check
git add trading_bot/bot.py tests/test_webull_synced_pnl_bot.py tests/test_webull_integrated_paper_approval.py
git commit -m "Wire broker loss gate into paper submission"
```

---

### Task 5: Prove Complete Fail-Closed Readiness

**Files:**
- Create: `tests/test_webull_broker_risk_readiness.py`
- Modify only if the readiness test demonstrates a contract defect: the smallest owning production file from Tasks 1-4.

**Interfaces:**
- Consumes: real local preview, P&L reader/reconciler/ledger, risk gate, approval queue/store, paper service/store, and fake read-only broker/account boundaries.
- Produces: end-to-end safe-allow and boundary-block evidence.

- [ ] **Step 1: Write the real-component readiness test**

Reuse the paginated fake Webull response pattern from `tests/test_webull_synced_pnl_readiness.py`. Use two preview symbols and real stores under `tmp_path`. At a fixed aware clock, prove a complete account above `-$50` permits exactly one paper order. Then update complete broker truth to exactly `-$50`, approve a second ticket, and assert:

```python
with pytest.raises(
    WebullPaperOrderServiceError,
    match="^BROKER_RISK_CHECK_FAILED:BROKER_DAILY_LOSS_LIMIT_REACHED$",
):
    service.submit_paper_order(...)
assert queue.status(second_ticket.approval_id) == "APPROVED"
assert len(paper_store.load()) == 1
assert pnl_store.load().generation == 2
```

Reload previews to prove informational data remains available. Assert broker fakes expose no submit/replace/modify/cancel methods. Canonicalize serialized ledger text and assert no approval token, account ID, app secret, credentials, or raw response is present.

- [ ] **Step 2: Run readiness RED then GREEN**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_broker_risk_readiness.py -q
```

If it exposes a contract defect, preserve RED evidence, change only the owning component, and rerun GREEN.

- [ ] **Step 3: Run affected suites and commit Task 5**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_broker_risk.py tests/test_webull_broker_risk_readiness.py tests/test_webull_approval.py tests/test_webull_paper_order_service.py tests/test_webull_pnl_reconciler.py tests/test_webull_pnl_ledger.py tests/test_webull_synced_pnl_bot.py tests/test_webull_integrated_paper_approval.py -q
git diff --check
git add tests/test_webull_broker_risk_readiness.py
git commit -m "Prove broker daily loss gate readiness"
```

---

### Task 6: Final Safety Verification

**Files:**
- Modify only for a demonstrated regression: the smallest owning file.

**Interfaces:**
- Consumes: Tasks 1-5.
- Produces: independently reviewed, merge-ready work with live submission still impossible.

- [ ] **Step 1: Run the complete suite**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest -q -p no:cacheprovider
```

Expected: every test passes with zero failures.

- [ ] **Step 2: Verify hard safety constants**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python - <<'PY'
from trading_bot.config import WEBULL_ORDER_SUBMISSION_ENABLED, WEBULL_TRADING_KILL_SWITCH
assert WEBULL_ORDER_SUBMISSION_ENABLED is False
assert WEBULL_TRADING_KILL_SWITCH is True
print("submission=False kill_switch=True")
PY
```

- [ ] **Step 3: Verify scope and artifact hygiene**

```bash
git diff --check main...HEAD
git status --short
git diff --stat main...HEAD
```

Inspect every path. Confirm no `runtime/`, `.env`, log, credential, account identifier, raw response, submission enablement, scheduler, or broker mutation is present.

- [ ] **Step 4: Run final independent review**

Generate the exact `main...HEAD` review package. Require spec-compliance and code-quality approval, and fix all Critical or Important findings through the scoped review loop before presenting integration options.
