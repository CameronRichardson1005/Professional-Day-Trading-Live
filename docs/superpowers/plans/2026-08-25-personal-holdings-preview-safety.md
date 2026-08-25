# Personal Holdings and Unfunded Preview Safety Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Separate protected personal Webull holdings from bot-managed exposure, enforce a dynamic 90%-of-cash bot ceiling, and display non-orderable one-share previews when actual cash cannot fund an INVEST signal.

**Architecture:** Extend the immutable account snapshot with explicit personal exposure and protected symbols, keeping unknown positions fail-closed as bot-managed. Reuse one dynamic ceiling calculation for previews and approval safety rechecks. Build unfunded records locally at the service boundary so no broker preview, persistence, approval, or reservation can mistake them for executable orders.

**Tech Stack:** Python 3.13, pytest, Webull OpenAPI SDK, dataclasses, existing Google Sheets/dashboard exporters.

**Spec:** `docs/superpowers/specs/2026-08-25-personal-holdings-preview-safety-design.md`

## Global Constraints

- `WEBULL_PERSONAL_HOLDING_SYMBOLS` is configured as comma-separated uppercase ticker symbols; production will use `BBAI,OPEN,COIN` only after merge.
- Personal positions and open buys never count as bot-managed exposure, while unknown symbols do count.
- Protected symbols can never produce a ready, approvable, paper-submittable, or real-submittable order.
- The dynamic ceiling is current bot-managed exposure plus `0.90` times conservative available cash.
- `PREVIEW UNFUNDED` is local and informational: no broker preview call, no ready-store persistence, no reservation, no notification, and no approval.
- Real submission stays disabled; the kill switch, cash-only rule, long-only rule, and manual approval stay unchanged.
- Never display or persist account identifiers or credentials.

---

### Task 1: Classify personal holdings in the account snapshot

**Files:**
- Modify: `trading_bot/config.py`
- Modify: `trading_bot/webull_safety.py`
- Modify: `trading_bot/webull_account_snapshot.py`
- Test: `tests/test_webull_account_snapshot.py`
- Test: `tests/test_webull_safety.py`

**Interfaces:**
- Consumes: parsed `ParsedWebullPosition` and `ParsedWebullOpenOrder` records.
- Produces: `WEBULL_PERSONAL_HOLDING_SYMBOLS: frozenset[str]`; `WebullAccountState.personal_position_exposure`, `personal_open_buy_order_exposure`, `protected_symbols`, and `broker_total_exposure`.

- [ ] **Step 1: Write failing snapshot classification tests**

Add fixtures containing BBAI and COIN as protected records plus TEST as unprotected. Construct `WebullAccountSnapshotClient(trade_client=fake, personal_holding_symbols={"BBAI", "COIN"})` and assert literal results:

```python
assert state.position_exposure == 100.0
assert state.personal_position_exposure == 900.0
assert state.open_buy_order_exposure == 50.0
assert state.personal_open_buy_order_exposure == 25.0
assert state.current_total_exposure == 150.0
assert state.broker_total_exposure == 1075.0
assert state.protected_symbols == frozenset({"BBAI", "COIN"})
```

Add a rejection test for an invalid protected symbol such as `"BAD SYMBOL"`.

- [ ] **Step 2: Run the focused snapshot tests and verify RED**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_account_snapshot.py -q
```

Expected: failures because the constructor parameter and personal-exposure fields do not exist.

- [ ] **Step 3: Implement symbol configuration and snapshot classification**

Normalize the environment setting in `config.py`:

```python
WEBULL_PERSONAL_HOLDING_SYMBOLS = frozenset(
    symbol.strip().upper()
    for symbol in os.getenv(
        "WEBULL_PERSONAL_HOLDING_SYMBOLS",
        "",
    ).split(",")
    if symbol.strip()
)
```

Validate each symbol against `r"[A-Z0-9.-]+"`. Add account-state fields with immutable defaults and properties that keep `current_total_exposure` bot-only while `broker_total_exposure` includes both classifications. Update `WebullAccountSnapshotClient` to accept an injected set, classify positions and BUY reservations by symbol, and return all four exposure totals.

- [ ] **Step 4: Add and verify the protected-symbol safety test**

Add a real gate test:

```python
decision = WebullSafetyGate.evaluate(
    account=account(protected_symbols=frozenset({"BBAI"})),
    proposal=proposal(symbol="bbai"),
)
assert not decision.allowed
assert decision.reason == "PERSONAL_HOLDING_SYMBOL"
```

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_account_snapshot.py tests/test_webull_safety.py -q
```

Expected: all focused tests pass.

- [ ] **Step 5: Commit Task 1**

```bash
git add trading_bot/config.py trading_bot/webull_safety.py trading_bot/webull_account_snapshot.py tests/test_webull_account_snapshot.py tests/test_webull_safety.py
git commit -m "feat: separate personal Webull holdings"
```

### Task 2: Apply the dynamic cash-safe ceiling to approvals and diagnostics

**Files:**
- Modify: `trading_bot/capital_allocator.py`
- Modify: `trading_bot/webull_approval.py`
- Modify: `trading_bot/webull_account_diagnostic.py`
- Test: `tests/test_capital_allocator.py`
- Test: `tests/test_webull_approval.py`
- Test: `tests/test_webull_account_diagnostic.py`

**Interfaces:**
- Consumes: bot-only `WebullAccountState.current_total_exposure`, conservative `available_cash`/`buying_power`, and `WEBULL_CAPITAL_DEPLOYMENT_FRACTION`.
- Produces: `build_cash_safe_exposure_ceiling(account, *, deployment_fraction) -> float`; approval safety checks with identical operational and hard overrides.

- [ ] **Step 1: Write failing dynamic-ceiling and approval tests**

Rename the existing preview-specific helper through a compatibility wrapper and add a hand-derived test:

```python
assert build_cash_safe_exposure_ceiling(
    account(cash=200.0, exposure=300.0),
    deployment_fraction=0.90,
) == 480.0
```

Add approval tests showing a $700 proposal is accepted for an account with $1,000 cash and rejected at $901 with `HARD_EXPOSURE_CAP_EXCEEDED`. Patch the deployment fraction to `0.90` and disable only the manual-approval requirement relevant to the test phase.

- [ ] **Step 2: Run focused tests and verify RED**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_capital_allocator.py tests/test_webull_approval.py tests/test_webull_account_diagnostic.py -q
```

Expected: failures because the shared helper and dynamic approval overrides are absent.

- [ ] **Step 3: Implement the shared ceiling and approval overrides**

Implement the helper using the smaller of available cash and buying power, then add bot-managed exposure:

```python
return round(
    account.current_total_exposure
    + safe_available_capital * deployment_fraction,
    2,
)
```

Keep `build_preview_exposure_ceiling` as a delegating compatibility wrapper. In approval creation and final claims, compute the ceiling from the current account and pass it as both `operational_cap_override` and `hard_cap_override` to `WebullSafetyGate.evaluate`.

- [ ] **Step 4: Update the read-only diagnostic and verify GREEN**

Report literal labels for bot-managed exposure, personal exposure, broker total exposure, protected symbols, dynamic ceiling, and remaining bot allowance. Ensure the existing identifier-redaction test still passes and add assertions that no account number or account ID appears.

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_capital_allocator.py tests/test_webull_approval.py tests/test_webull_account_diagnostic.py -q
```

Expected: all focused tests pass.

- [ ] **Step 5: Commit Task 2**

```bash
git add trading_bot/capital_allocator.py trading_bot/webull_approval.py trading_bot/webull_account_diagnostic.py tests/test_capital_allocator.py tests/test_webull_approval.py tests/test_webull_account_diagnostic.py
git commit -m "feat: use dynamic Webull cash ceiling"
```

### Task 3: Produce safe informational previews when cash is insufficient

**Files:**
- Modify: `trading_bot/webull_preview_service.py`
- Modify: `trading_bot/quick_flip_webull_preview_service.py`
- Test: `tests/test_webull_preview_account_safety.py`
- Test: `tests/test_quick_flip_webull_preview_service.py`

**Interfaces:**
- Consumes: protected symbols, local request builders, and verified account cash.
- Produces: `PREVIEW UNFUNDED` records with `orderable=False`, `brokerPreviewRequested=False`, and `requiredAdditionalCash`; protected failures with `PERSONAL_HOLDING_SYMBOL`.

- [ ] **Step 1: Write failing Manipulation preview tests**

Add one test with $1.71 cash and a $10 INVEST signal. Assert the result has one-share informational values and that the fake broker client's `requests` list remains empty:

```python
assert result["status"] == "PREVIEW UNFUNDED"
assert result["quantity"] == 1
assert result["estimatedPositionValue"] == 10.0
assert result["requiredAdditionalCash"] == 8.29
assert result["orderable"] is False
assert result["brokerPreviewRequested"] is False
assert preview_client.requests == []
```

Add a protected BBAI test asserting `PREVIEW FAILED` with `PERSONAL_HOLDING_SYMBOL`, no broker request, and no ready-store record.

- [ ] **Step 2: Run the Manipulation tests and verify RED**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_preview_account_safety.py -q
```

Expected: the low-cash result is currently `PREVIEW FAILED` or absent, and protected symbols are not rejected.

- [ ] **Step 3: Implement the local Manipulation unfunded record**

Build a one-share request locally with `max_position_value=float(stock.limit_buy)`. Copy the strategy prices and sizing data into a dictionary without calling `client.preview`. Set:

```python
{
    "status": "PREVIEW UNFUNDED",
    "submitted": False,
    "safetyAllowed": False,
    "safetyReason": "INSUFFICIENT_AVAILABLE_CASH",
    "orderable": False,
    "brokerPreviewRequested": False,
}
```

Return protected-symbol failures before allocation. Use the unfunded path only when valid cash-account data exists but the deployable pool cannot buy one whole share. Keep malformed data and account failures on the existing failure path.

- [ ] **Step 4: Write failing Quick Flip tests, implement parity, and verify GREEN**

Add the same observable assertions for a valid Quick Flip INVEST signal with insufficient cash and for a protected symbol. Build the local one-share Quick Flip request with `build_quick_flip_preview_request`, copy TP1/TP2 fields, and never call `client.preview` for an unfunded record.

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_preview_account_safety.py tests/test_quick_flip_webull_preview_service.py -q
```

Expected: all focused tests pass.

- [ ] **Step 5: Commit Task 3**

```bash
git add trading_bot/webull_preview_service.py trading_bot/quick_flip_webull_preview_service.py tests/test_webull_preview_account_safety.py tests/test_quick_flip_webull_preview_service.py
git commit -m "feat: show unfunded Webull previews"
```

### Task 4: Surface unfunded status without making it approvable

**Files:**
- Modify: `trading_bot/bot.py`
- Modify: `trading_bot/sheets_client.py`
- Modify: `trading_bot/dashboard_exporter.py`
- Test: `tests/test_trade_previews_sheet.py`
- Test: `tests/test_professional_sheets.py`
- Test: `tests/test_dashboard_exporter.py`
- Test: `tests/test_webull_integrated_paper_approval.py`

**Interfaces:**
- Consumes: `PREVIEW UNFUNDED` records from both preview services.
- Produces: amber sheet rows, explicit console wording, dashboard metadata, and unchanged approval rejection for every non-ready status.

- [ ] **Step 1: Write failing surface tests**

Add a Trade Previews row assertion with status `PREVIEW UNFUNDED`, an amber status-color assertion, and dashboard assertions for `orderable`, `brokerPreviewRequested`, `requiredAdditionalCash`, and `safetyReason`. Add an integrated approval test proving an unfunded preview raises `PREVIEW_NOT_READY`.

- [ ] **Step 2: Run surface tests and verify RED**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_trade_previews_sheet.py tests/test_professional_sheets.py tests/test_dashboard_exporter.py tests/test_webull_integrated_paper_approval.py -q
```

Expected: unfunded rows/fields are filtered out or unformatted.

- [ ] **Step 3: Implement display support**

Allow `PREVIEW UNFUNDED` in the Trade Previews display filter, render it amber, export the four safety metadata fields, and include unfunded Manipulation and Quick Flip results in the dashboard row builder. Console output must say `PREVIEW UNFUNDED`, include the one-share estimated cost and additional cash required, and end with `NOT ORDERABLE · NOT SUBMITTED`.

- [ ] **Step 4: Verify the approval boundary and all focused surfaces**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_trade_previews_sheet.py tests/test_professional_sheets.py tests/test_dashboard_exporter.py tests/test_webull_integrated_paper_approval.py tests/test_webull_paper_order_service.py -q
```

Expected: all focused tests pass and unfunded records remain rejected by approval/paper submission.

- [ ] **Step 5: Commit Task 4**

```bash
git add trading_bot/bot.py trading_bot/sheets_client.py trading_bot/dashboard_exporter.py tests/test_trade_previews_sheet.py tests/test_professional_sheets.py tests/test_dashboard_exporter.py tests/test_webull_integrated_paper_approval.py
git commit -m "feat: surface unfunded trade previews"
```

### Task 5: Full verification and production configuration handoff

**Files:**
- Verify: all changed production and test files
- Configure after merge only: `/Users/cameronrichardson/PycharmProjects/Professional-Day-Trading-Live/.env`

**Interfaces:**
- Consumes: completed Tasks 1-4.
- Produces: a merge-ready branch and an explicit post-merge environment value; no live order actions.

- [ ] **Step 1: Run compilation and the full test suite**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m compileall -q trading_bot main.py
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest -q
```

Expected: compilation succeeds and every test passes.

- [ ] **Step 2: Inspect the complete diff and safety invariants**

Run:

```bash
git diff --check main...HEAD
git diff --stat main...HEAD
git status --short
```

Confirm no credential file, `.env`, account identifier, ready-store relaxation, submission enablement, or kill-switch change is present.

- [ ] **Step 3: Run a controlled local diagnostic fixture**

Use a fake cash account with $1.71 cash, $1,400 personal exposure, zero bot exposure, and protected `BBAI,OPEN,COIN`. Verify the formatted diagnostic reports a $1.54 dynamic ceiling, $0 bot exposure, $1,400 personal exposure, and no identifier.

- [ ] **Step 4: Commit verification documentation if it changed**

```bash
git add docs/superpowers/specs/2026-08-25-personal-holdings-preview-safety-design.md docs/superpowers/plans/2026-08-25-personal-holdings-preview-safety.md
git commit -m "docs: document personal holdings safety"
```

- [ ] **Step 5: Present integration options before touching production**

Do not edit the production `.env` or merge automatically. Present the tested branch and recommend, after user-selected integration, setting exactly:

```text
WEBULL_PERSONAL_HOLDING_SYMBOLS=BBAI,OPEN,COIN
```

Then rerun the read-only account diagnostic; do not submit, cancel, replace, modify, or sell any broker order or holding.
