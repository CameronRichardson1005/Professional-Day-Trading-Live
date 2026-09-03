# Quick Flip Retirement Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove every executable Quick Flip path while preserving stored Quick Flip history and leaving Manipulation behavior unchanged.

**Architecture:** Remove Quick Flip in dependency order: runtime construction and routing, Sheets/dashboard publication, allocation, new research calculation, and finally the retired modules and dedicated tests. Retain only data-shaped compatibility in historical readers; old CSV/JSON/Sheets records remain untouched and no retained reader may import or execute Quick Flip code.

**Tech Stack:** Python 3.13, pytest, dataclasses, CSV/JSON historical records, Google Sheets client abstractions, Webull market-data and preview adapters.

**Spec:** `docs/superpowers/specs/2026-09-03-quick-flip-retirement-design.md`

## Global Constraints

- Manipulation signal mathematics, entries, targets, stops, preview behavior, and paper safeguards do not change.
- The V2 scanner formula, top-three setting, candidate universe, and affordability behavior do not change.
- Webull remains the sole market-data and broker-preview provider.
- Real broker order submission remains disabled; do not change any safety constant.
- Existing Quick Flip rows, tabs, CSV files, JSON files, reports, and historical research documents are not deleted, renamed, rewritten, migrated, cleared, or backfilled.
- The existing remote Quick Flip Sheets tabs remain where they are; new code must not create, write, clear, format, reorder, hide, protect, rename, or delete them.
- New live, backfill, allocation, dashboard, and research output is Manipulation-only.
- Do not build the Signal Quality Engine, Momentum Swing Engine, or multi-strategy allocator in this change.
- Follow strict red-green-refactor and record focused RED/GREEN evidence before each task commit.
- Do not stage `.env`, `preview.log`, `runtime/`, logs, credentials, or unrelated user changes.
- Run commands from `/Users/cameronrichardson/PycharmProjects/Professional-Day-Trading-Live` with `.venv/bin/python -m pytest`.

## File Structure

- `trading_bot/config.py`, `trading_bot/bot.py`, and `main.py`: Manipulation-only configuration, state, routing, backfill, and user-facing output.
- `trading_bot/sheets_client.py`: active Manipulation workbook management; historical Quick Flip tabs become unmanaged.
- `trading_bot/live_committed_allocator.py` and `trading_bot/risk_adjusted_*.py`: Manipulation-only allocation and shadow research.
- `trading_bot/scanner_realized_performance.py`, `scanner_master_dataset.py`, `scanner_data_quality.py`, `scanner_outcome_research.py`, and `scanner_research.py`: Manipulation-only new research acquisition.
- `trading_bot/scanner_performance_summary.py`: optional legacy-column reader only; it may parse stored Quick Flip strings but cannot execute the strategy.
- `trading_bot/webull_preview_store.py`: reject creation of new Quick Flip records while allowing old records to load.
- `tests/test_quick_flip_retirement.py`: central negative retirement contract.
- `docs/operations.md`: current operational status; historical research documentation remains untouched.
- Delete the four `trading_bot/quick_flip_*.py` runtime modules and dedicated strategy-only tests after replacement negative coverage exists.

---

### Task 1: Remove Quick Flip from configuration and bot construction

**Files:**
- Create: `tests/test_quick_flip_retirement.py`
- Modify: `trading_bot/config.py:59-68`
- Modify: `trading_bot/bot.py:52-64, 114-143`
- Modify: `main.py:157-170`

**Interfaces:**
- Consumes: `TradingBot.__init__()` and module-level configuration.
- Produces: a bot with no Quick Flip monitor/state and no `QUICK_FLIP_MONITOR_*` configuration.

- [ ] **Step 1: Write failing boundary tests**

```python
import inspect

import trading_bot.bot as bot_module
import trading_bot.config as config
from trading_bot.bot import TradingBot


def test_quick_flip_runtime_configuration_is_removed():
    assert not hasattr(config, "QUICK_FLIP_MONITOR_START")
    assert not hasattr(config, "QUICK_FLIP_MONITOR_CUTOFF")
    assert not hasattr(config, "QUICK_FLIP_MONITOR_INTERVAL_SECONDS")


def test_trading_bot_constructor_has_no_quick_flip_state():
    source = inspect.getsource(TradingBot.__init__).lower()
    forbidden = (
        "quick_flip_monitor",
        "quick_flip_results",
        "quick_flip_status",
        "live_committed_policy_quick_flip_funded",
    )
    assert all(name not in source for name in forbidden)


def test_bot_imports_no_quick_flip_runtime_types():
    source = inspect.getsource(bot_module)
    assert "from .quick_flip_monitor import" not in source
    assert "from .quick_flip_strategy import" not in source
```

- [ ] **Step 2: Verify RED**

Run: `.venv/bin/python -m pytest tests/test_quick_flip_retirement.py -q`

Expected: FAIL because the settings, imports, and constructor state exist.

- [ ] **Step 3: Make the smallest production change**

Delete the three monitor constants from `config.py`, the two Quick Flip imports from `bot.py`, and only the constructor fields named in the test. Replace the combined live-workflow comment in `main.py` with:

```python
# Native-timeframe live workflow:
# Manipulation uses the Webull native 15Min opening candle.
```

Do not modify Manipulation construction, scanner configuration, Webull clients, or order-safety constants.

- [ ] **Step 4: Verify GREEN**

Run: `.venv/bin/python -m pytest tests/test_quick_flip_retirement.py tests/test_production_workflow.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add tests/test_quick_flip_retirement.py trading_bot/config.py trading_bot/bot.py main.py
git commit -m "refactor: remove Quick Flip runtime construction"
```

### Task 2: Remove callable Quick Flip workflows and make backfill Manipulation-only

**Files:**
- Modify: `tests/test_quick_flip_retirement.py`
- Modify: `tests/test_production_workflow.py`
- Delete: `tests/test_quick_flip_live_monitor.py`
- Delete: `tests/test_quick_flip_parallel_integration.py`
- Modify: `trading_bot/bot.py:1568-1925, 2828-3855, 4510-4860, 5743-5880`
- Modify: `main.py:470-530`

**Interfaces:**
- Consumes: `calculate_strategy(date_str, evaluation_end=None)` and `current_invest_symbols()`.
- Produces: `run_historical_backfill(date_str) -> dict` containing `date`, `selected_symbols`, `manipulation`, and `selling_pressure_symbols` only.

- [ ] **Step 1: Add failing public-surface tests**

```python
def test_trading_bot_exposes_no_quick_flip_workflow():
    forbidden = (
        "run_quick_flip_monitor",
        "_calculate_quick_flip_strategy",
        "calculate_parallel_strategies",
        "write_new_quick_flip_results",
        "_notify_quick_flip_preview",
    )
    assert all(not hasattr(TradingBot, name) for name in forbidden)


def test_backfill_source_is_manipulation_only():
    source = inspect.getsource(TradingBot.run_historical_backfill).lower()
    assert "quick_flip" not in source
    assert "calculate_strategy" in source
    assert "current_invest_symbols" in source
```

Add a CLI source assertion that the backfill completion block reads `result["manipulation"]` and never reads `result["quick_flip"]`.

- [ ] **Step 2: Verify RED**

Run: `.venv/bin/python -m pytest tests/test_quick_flip_retirement.py -q`

Expected: FAIL on callable Quick Flip methods and combined backfill.

- [ ] **Step 3: Remove the workflows and simplify backfill**

Delete Quick Flip signal-key, notification, stream merge, monitor, current-state evaluation, candle conversion, standalone calculation, and parallel-calculation methods from `TradingBot`.

Use this backfill flow:

```python
self.calculate_strategy(date_str=date_str)
manipulation_invest = self.current_invest_symbols()
```

Return:

```python
return {
    "date": date_str,
    "selected_symbols": selected_symbols,
    "manipulation": manipulation_invest,
    "selling_pressure_symbols": sorted(shadows),
}
```

Remove every Quick Flip Sheets call and the empty Quick Flip preview clearing step from backfill. Remove the Quick Flip completion block from `main.py`. Preserve scanner refresh, Manipulation evaluation, selling-pressure research, and the prohibition on broker orders/dashboard publishing.

- [ ] **Step 4: Delete superseded workflow tests and verify GREEN**

Delete the two Task 2 test files, then run:

`.venv/bin/python -m pytest tests/test_quick_flip_retirement.py tests/test_production_workflow.py tests/test_smoke_mode.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add main.py trading_bot/bot.py tests/test_quick_flip_retirement.py tests/test_production_workflow.py tests/test_smoke_mode.py tests/test_quick_flip_live_monitor.py tests/test_quick_flip_parallel_integration.py
git commit -m "refactor: retire Quick Flip workflows"
```

### Task 3: Stop managing Quick Flip Google Sheets tabs

**Files:**
- Modify: `tests/test_sheets_workbook_layout.py`
- Modify: `tests/test_trade_previews_sheet.py`
- Delete: `tests/test_quick_flip_sheets.py`
- Modify: `trading_bot/sheets_client.py:1060-1070, 1190-1265, 1848-1885, 3233-3545`
- Modify: `trading_bot/bot.py:1378-1930`

**Interfaces:**
- Consumes: `_apply_trading_workbook_structure()` and Manipulation writers.
- Produces: no Quick Flip writer or layout policy; existing Quick Flip worksheets remain present and receive no request.

- [ ] **Step 1: Write failing Sheets tests**

```python
def test_quick_flip_tabs_have_no_active_layout_policy():
    assert SheetsClient._trading_sheet_layout_policy("Quick Flip Signals") is None
    assert SheetsClient._trading_sheet_layout_policy("Quick Flip Previews") is None


def test_sheets_client_exposes_no_quick_flip_writer():
    assert not hasattr(SheetsClient, "write_quick_flip_results")
    assert not hasattr(SheetsClient, "write_quick_flip_previews")
```

Extend the existing fake-spreadsheet layout test with Quick Flip worksheet IDs `901` and `902`. After applying the active structure, assert both worksheet objects still exist and neither ID occurs in any `batch_update` request.

- [ ] **Step 2: Verify RED**

Run: `.venv/bin/python -m pytest tests/test_sheets_workbook_layout.py tests/test_trade_previews_sheet.py tests/test_quick_flip_retirement.py -q`

Expected: FAIL because the writers and layout policies remain active.

- [ ] **Step 3: Remove active Sheets management**

Delete both Quick Flip writer methods. Remove the two tab names from initial worksheet definitions, desired ordering, layout policy, and active formatting. Rename active-workbook docstrings to “Manipulation workbook.”

Do not call `del_worksheet`, `deleteSheet`, `clear`, `update_title`, hide, protect, or reorder for historical Quick Flip worksheet IDs. Simplify `write_trade_previews_dashboard()` to build current rows from Manipulation `webull_preview_results` only.

- [ ] **Step 4: Delete writer-only tests and verify GREEN**

Delete `tests/test_quick_flip_sheets.py`, then run:

`.venv/bin/python -m pytest tests/test_sheets_workbook_layout.py tests/test_trade_previews_sheet.py tests/test_quick_flip_retirement.py tests/test_sheets_read_efficiency.py tests/test_sheets_client_initialisation.py tests/test_professional_sheets.py -q`

Expected: PASS with no request aimed at historical Quick Flip tabs.

- [ ] **Step 5: Commit**

```bash
git add trading_bot/sheets_client.py trading_bot/bot.py tests/test_sheets_workbook_layout.py tests/test_trade_previews_sheet.py tests/test_quick_flip_retirement.py tests/test_quick_flip_sheets.py
git commit -m "refactor: preserve Quick Flip Sheets as history"
```

### Task 4: Reject new Quick Flip records and remove new dashboard output

**Files:**
- Modify: `tests/test_quick_flip_retirement.py`
- Modify: `tests/test_dashboard_exporter.py`
- Modify: `tests/test_trade_previews_sheet.py`
- Modify: `tests/test_webull_preview_store.py`
- Modify: `tests/test_webull_paper_order_service.py`
- Modify: `tests/test_webull_live_order_store.py`
- Modify: `tests/test_webull_protective_exit_readiness.py`
- Modify: `trading_bot/webull_preview_store.py:180-250`
- Modify: `trading_bot/webull_paper_order_service.py:101-320`
- Modify: `trading_bot/webull_live_order_store.py:673-730`
- Modify: `trading_bot/webull_protective_exit_readiness.py:90-100`
- Modify: `trading_bot/bot.py:1610-1930` only if the failing output test identifies a remaining builder defect
- Modify: `trading_bot/dashboard_exporter.py` only if it independently synthesizes new Quick Flip fields

**Interfaces:**
- Consumes: stored historical preview dictionaries and current Manipulation previews.
- Produces: `save_previews()` rejects `strategyName` values equivalent to `QUICK_FLIP`; `load_previews()` returns old dictionaries unchanged; new dashboard payloads contain no Quick Flip data.

- [ ] **Step 1: Write failing create-versus-read tests**

```python
def test_new_quick_flip_preview_record_is_rejected(tmp_path):
    retired = preview()
    retired["strategyName"] = "QUICK_FLIP"
    with pytest.raises(WebullPreviewStoreError, match="retired strategy"):
        WebullPreviewStore(tmp_path / "previews.json").save_previews([retired])


def test_historical_quick_flip_record_remains_readable(tmp_path):
    path = tmp_path / "previews.json"
    retired = preview()
    retired["strategyName"] = "QUICK_FLIP"
    path.write_text(
        json.dumps({"version": 1, "previews": [retired]}),
        encoding="utf-8",
    )
    records = WebullPreviewStore(path).load_previews()
    assert records[0]["strategyName"] == "QUICK_FLIP"
```

The historical case writes the fixture file directly rather than using the public save path. Add a dashboard assertion that `json.dumps(payload).lower()` contains neither `quick_flip` nor `quick flip` for a newly built Manipulation session.

Add these equivalent order-boundary assertions using the existing helpers in their owning test modules:

```python
def test_live_order_store_rejects_new_quick_flip_intent(tmp_path):
    store = WebullLiveOrderStore(tmp_path / "live-orders.json")
    with pytest.raises(WebullLiveOrderStoreError, match="RETIRED_STRATEGY"):
        store.reserve(intent(strategy_name="QUICK_FLIP"), now=NOW)
```

For `WebullPaperOrderService`, inject a preview-store fake whose `load_preview()` returns a valid lifecycle preview with `strategyName="QUICK_FLIP"`; assert `submit_paper_order()` raises `WebullPaperOrderServiceError("RETIRED_STRATEGY")` before approval consumption or paper-store mutation. Seed a raw legacy live-order JSON record with `strategy_name="QUICK_FLIP"` and assert `WebullLiveOrderStore.load()` still returns it.

- [ ] **Step 2: Verify RED**

```bash
.venv/bin/python -m pytest tests/test_webull_preview_store.py tests/test_webull_paper_order_service.py tests/test_webull_live_order_store.py tests/test_webull_protective_exit_readiness.py tests/test_dashboard_exporter.py tests/test_trade_previews_sheet.py tests/test_quick_flip_retirement.py -q
```

Expected: FAIL because new Quick Flip-shaped records or payload fields remain accepted.

- [ ] **Step 3: Enforce the write boundary without breaking reads**

At the existing public create/save validator, add the repository-equivalent of:

```python
strategy = str(preview.get("strategyName", "")).strip().replace("_", " ").casefold()
if strategy == "quick flip":
    raise WebullPreviewStoreError("Quick Flip is a retired strategy.")
```

Place this check in `save_previews()` before `_validate_preview()` rather than inside `_validate_preview()`, because `_validate_preview()` is shared by historical reads. Add the same normalized retired-strategy rejection to `WebullPaperOrderService.submit_paper_order()` before it creates a paper order and to `WebullLiveOrderStore.reserve()` before it creates a new intent. Keep both stores' deserialization paths unchanged so old records load. Replace the Quick Flip sample strategy in `webull_protective_exit_readiness.py` with `UNSUPPORTED_STRATEGY`; that readiness case tests ownership rejection, not Quick Flip behavior. Remove Quick Flip fields from new dashboard/session assembly while keeping historical parsers tolerant of old keys.

- [ ] **Step 4: Verify GREEN**

Repeat the focused Task 4 pytest command.

Expected: PASS.

- [ ] **Step 5: Commit**

Stage only the files actually changed, inspect `git diff --cached --name-only`, and commit:

```bash
git commit -m "refactor: reject new Quick Flip records"
```

### Task 5: Simplify committed and risk-adjusted allocation to Manipulation only

**Files:**
- Modify: `trading_bot/live_committed_allocator.py`
- Modify: `trading_bot/risk_adjusted_live_shadow.py`
- Modify: `trading_bot/risk_adjusted_shadow_report.py`
- Modify: `trading_bot/risk_adjusted_strategy_adapters.py`
- Modify: `trading_bot/risk_adjusted_walk_forward.py`
- Modify: `trading_bot/risk_adjusted_allocator.py`
- Modify: `trading_bot/bot.py:2750-2825`
- Modify: `tests/test_live_committed_allocator.py`
- Modify: `tests/test_risk_adjusted_allocator.py`
- Modify: `tests/test_risk_adjusted_live_shadow.py`
- Modify: `tests/test_risk_adjusted_shadow_report.py`
- Modify: `tests/test_risk_adjusted_strategy_adapters.py`
- Modify: `tests/test_risk_adjusted_walk_forward.py`

**Interfaces:**
- Consumes: `build_manipulation_opportunity(stock, performance)` and historical Manipulation `PerformanceSummary`.
- Produces: `StrategyPerformanceContext(manipulation)`, a Manipulation-only `write_live_shadow_snapshot`, and Manipulation-only walk-forward results. Quick Flip allocation and adapter functions no longer exist.

- [ ] **Step 1: Write failing Manipulation-only interface tests**

```python
def test_performance_context_contains_manipulation_only(rows):
    context = build_strategy_performance_context(
        rows=rows,
        model="v2",
        trading_date="2026-09-03",
        strict=True,
    )
    assert hasattr(context, "manipulation")
    assert not hasattr(context, "quick_flip")


def test_quick_flip_allocation_interfaces_are_removed():
    import trading_bot.live_committed_allocator as committed
    import trading_bot.risk_adjusted_strategy_adapters as adapters
    assert not hasattr(committed, "build_live_quick_flip_allocation_plan")
    assert not hasattr(adapters, "build_quick_flip_opportunity")
```

Update live-shadow tests to call the final interface:

```python
write_live_shadow_snapshot(
    trading_date="2026-09-03",
    stocks=stocks,
    output_path=tmp_path / "shadow.json",
)
```

Assert the serialized report has no Quick Flip reserve, performance, signal, opportunity, or confirmation fields.

- [ ] **Step 2: Verify RED**

Run:

```bash
.venv/bin/python -m pytest tests/test_live_committed_allocator.py tests/test_risk_adjusted_allocator.py tests/test_risk_adjusted_live_shadow.py tests/test_risk_adjusted_shadow_report.py tests/test_risk_adjusted_strategy_adapters.py tests/test_risk_adjusted_walk_forward.py -q
```

Expected: FAIL on combined-strategy interfaces and fields.

- [ ] **Step 3: Remove Quick Flip from allocation types and flow**

Make the performance context exactly:

```python
@dataclass(frozen=True)
class StrategyPerformanceContext:
    manipulation: PerformanceSummary
```

Remove `quick_flip_results`, `quick_flip_previews`, reserve fractions, confirmation sequencing, fallback opportunities, and Quick Flip metrics from live-shadow and walk-forward signatures and dataclasses. Keep generic `RiskAdjustedOpportunity` scoring for Manipulation, but remove branches and comments that exist only because Quick Flip had no stop.

Update `TradingBot.write_risk_adjusted_live_shadow()` to call the new Manipulation-only signature. Its failure remains nonfatal and cannot alter preview sizing.

- [ ] **Step 4: Verify GREEN**

Repeat the Task 5 pytest command.

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add trading_bot/live_committed_allocator.py trading_bot/risk_adjusted_live_shadow.py trading_bot/risk_adjusted_shadow_report.py trading_bot/risk_adjusted_strategy_adapters.py trading_bot/risk_adjusted_walk_forward.py trading_bot/risk_adjusted_allocator.py trading_bot/bot.py tests/test_live_committed_allocator.py tests/test_risk_adjusted_allocator.py tests/test_risk_adjusted_live_shadow.py tests/test_risk_adjusted_shadow_report.py tests/test_risk_adjusted_strategy_adapters.py tests/test_risk_adjusted_walk_forward.py
git commit -m "refactor: make allocation Manipulation only"
```

### Task 6: Make new scanner-realized research Manipulation-only

**Files:**
- Modify: `trading_bot/scanner_realized_performance.py`
- Modify: `trading_bot/scanner_master_dataset.py`
- Modify: `trading_bot/scanner_data_quality.py`
- Modify: `trading_bot/scanner_outcome_research.py`
- Modify: `trading_bot/scanner_research.py`
- Modify: `trading_bot/scanner_performance_summary.py` only for legacy-read compatibility
- Modify: `tests/test_scanner_realized_performance.py`
- Modify: `tests/test_scanner_master_dataset.py`
- Modify: `tests/test_scanner_data_quality.py`
- Modify: `tests/test_scanner_research.py`
- Modify: `tests/test_scanner_realized_research.py`
- Modify: `tests/test_quick_flip_retirement.py`

**Interfaces:**
- Consumes: opening bars, ATR history, minute sessions, scanner ranks, and `evaluate_manipulation_realized_outcome()`.
- Produces: new master rows ending at Manipulation fields. `load_master_rows(path)` returns every column present in old CSV files, including unknown legacy Quick Flip columns, without executing strategy code.

- [ ] **Step 1: Write failing schema and legacy-read tests**

```python
def test_new_master_schema_is_manipulation_only():
    lowered = {name.lower() for name in MASTER_COLUMNS}
    assert not any(name.startswith("quick_flip") for name in lowered)
    assert "manipulation_signal" in lowered
    assert "manipulation_return_pct" in lowered


def test_legacy_quick_flip_columns_remain_readable(tmp_path):
    path = tmp_path / "legacy.csv"
    path.write_text(
        "date,symbol,manipulation_signal,quick_flip_signal\n"
        "2026-08-14,SOXL,NO INVEST,INVEST\n",
        encoding="utf-8",
    )
    rows = load_master_rows(path)
    assert rows[0]["quick_flip_signal"] == "INVEST"
```

Add a source test over the five active research modules asserting neither `quick_flip_strategy` nor `quick_flip_monitor` appears.

- [ ] **Step 2: Verify RED**

```bash
.venv/bin/python -m pytest tests/test_scanner_realized_performance.py tests/test_scanner_master_dataset.py tests/test_scanner_data_quality.py tests/test_scanner_research.py tests/test_scanner_realized_research.py tests/test_quick_flip_retirement.py -q
```

Expected: FAIL because new research imports and emits Quick Flip data.

- [ ] **Step 3: Remove Quick Flip calculation from active research**

Reduce the realized observation dataclass and master schema to general data-quality plus Manipulation fields. Remove five-minute Quick Flip aggregation, signal evaluation, endpoint outcome, MFE/MAE, and serialization.

Keep `load_master_rows()` as an unfiltered `csv.DictReader`-style loader so extra legacy columns survive reads. Historical summary code may parse old `quick_flip_*` strings, but it must not import a deleted Quick Flip class or calculate a signal.

Change `run_scanner_realized_research()` wording to “Manipulation realized research.” Preserve its dates, universe, scanner ranks, cache behavior, ATR calculation, and output directory.

- [ ] **Step 4: Verify GREEN**

Repeat the Task 6 pytest command.

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add trading_bot/scanner_realized_performance.py trading_bot/scanner_master_dataset.py trading_bot/scanner_data_quality.py trading_bot/scanner_outcome_research.py trading_bot/scanner_research.py trading_bot/scanner_performance_summary.py tests/test_scanner_realized_performance.py tests/test_scanner_master_dataset.py tests/test_scanner_data_quality.py tests/test_scanner_research.py tests/test_scanner_realized_research.py tests/test_quick_flip_retirement.py
git commit -m "refactor: retire Quick Flip research acquisition"
```

### Task 7: Delete retired modules and strategy-only tests

**Files:**
- Delete: `trading_bot/quick_flip_strategy.py`
- Delete: `trading_bot/quick_flip_monitor.py`
- Delete: `trading_bot/quick_flip_webull_preview.py`
- Delete: `trading_bot/quick_flip_webull_preview_service.py`
- Delete: `tests/test_quick_flip_strategy.py`
- Delete: `tests/test_quick_flip_monitor.py`
- Delete: `tests/test_quick_flip_webull_preview.py`
- Delete: `tests/test_quick_flip_webull_preview_service.py`
- Modify: `tests/test_quick_flip_retirement.py`

**Interfaces:**
- Consumes: replacement negative coverage from Tasks 1-6.
- Produces: no importable Quick Flip runtime module and no executable import of one; stored artifacts remain untouched.

- [ ] **Step 1: Add a failing physical-removal test**

```python
from pathlib import Path


def test_quick_flip_runtime_modules_are_deleted():
    root = Path(__file__).resolve().parents[1]
    retired = (
        "quick_flip_strategy.py",
        "quick_flip_monitor.py",
        "quick_flip_webull_preview.py",
        "quick_flip_webull_preview_service.py",
    )
    assert all(not (root / "trading_bot" / name).exists() for name in retired)


def test_executable_python_imports_no_quick_flip_module():
    root = Path(__file__).resolve().parents[1]
    offenders = []
    for path in (root / "trading_bot").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "from .quick_flip" in text or "import trading_bot.quick_flip" in text:
            offenders.append(path.name)
    assert offenders == []
```

- [ ] **Step 2: Verify RED**

Run: `.venv/bin/python -m pytest tests/test_quick_flip_retirement.py -q`

Expected: FAIL because the four modules still exist.

- [ ] **Step 3: Delete the modules and dedicated tests**

Delete the eight files listed for Task 7. Then run:

```bash
rg -n "from \.quick_flip|trading_bot\.quick_flip" trading_bot tests main.py
```

Remove only executable/test imports reported by this command. Do not edit matches under `docs/`, `runtime/`, logs, or stored artifacts.

- [ ] **Step 4: Verify GREEN across affected suites**

```bash
.venv/bin/python -m pytest tests/test_quick_flip_retirement.py tests/test_production_workflow.py tests/test_smoke_mode.py tests/test_sheets_workbook_layout.py tests/test_trade_previews_sheet.py tests/test_live_committed_allocator.py tests/test_risk_adjusted_allocator.py tests/test_risk_adjusted_live_shadow.py tests/test_risk_adjusted_shadow_report.py tests/test_risk_adjusted_strategy_adapters.py tests/test_risk_adjusted_walk_forward.py tests/test_scanner_realized_performance.py tests/test_scanner_master_dataset.py tests/test_scanner_data_quality.py tests/test_scanner_research.py tests/test_scanner_realized_research.py tests/test_dashboard_exporter.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

Stage the deleted runtime/test files and the retirement test explicitly. Inspect `git diff --cached --name-only`, unstage unrelated files, and commit:

```bash
git commit -m "refactor: delete retired Quick Flip implementation"
```

### Task 8: Document operations and perform full verification

**Files:**
- Create: `docs/operations.md`
- Modify: active code or tests only if a verification failure demonstrates a specification-specific defect
- Verify: every tracked change since commit `45bc71e`

**Interfaces:**
- Consumes: the Manipulation-only system produced by Tasks 1-7.
- Produces: current operational documentation and final evidence for retirement, history preservation, and unchanged safety invariants.

- [ ] **Step 1: Create the operational note**

```markdown
# Trading Bot Operations

## Active strategy

Manipulation is the sole active strategy. It uses the 09:30-09:45 New York opening candle and the existing Webull-backed scanner and preview workflow.

## Retired strategy history

Quick Flip is retired. The bot does not monitor, calculate, preview, allocate to, publish, backfill, or write new research for Quick Flip. Existing Quick Flip spreadsheet tabs and stored CSV/JSON/report records are preserved as unmanaged historical evidence and are not rewritten by current workflows.

## Order safety

Real broker order submission remains disabled. Google Sheets is reporting-only and is never an order source.
```

- [ ] **Step 2: Run the complete test suite**

Run: `.venv/bin/python -m pytest -q`

Expected: all tests pass with zero failures.

- [ ] **Step 3: Verify the physical and import boundary**

```bash
test ! -e trading_bot/quick_flip_strategy.py
test ! -e trading_bot/quick_flip_monitor.py
test ! -e trading_bot/quick_flip_webull_preview.py
test ! -e trading_bot/quick_flip_webull_preview_service.py
! rg -n "from \.quick_flip|trading_bot\.quick_flip" trading_bot main.py
```

Expected: every check exits zero and the search finds no executable import.

- [ ] **Step 4: Verify safety constants and historical preservation**

Run the safety, strategy, and scanner tests explicitly:

```bash
.venv/bin/python -m pytest tests/test_preview_one_share_cap.py tests/test_strategy_configuration.py tests/test_webull_approval.py tests/test_webull_broker_risk_readiness.py tests/test_webull_paper_lifecycle_readiness.py tests/test_webull_protective_exit_readiness.py tests/test_webull_synced_pnl_bot.py tests/test_webull_synced_pnl_readiness.py tests/test_scanner.py -q
```

Confirm protected tracked history is unchanged:

```bash
git diff --name-only 45bc71e -- runtime docs/research .env
```

Expected: no output. The new `docs/operations.md` is outside `docs/research` and is allowed.

- [ ] **Step 5: Inspect the final diff and working tree**

```bash
git diff --check
git status --short
git diff --stat 45bc71e
git diff 45bc71e -- trading_bot/config.py main.py docs/operations.md
```

Expected: no whitespace errors; only intended code, tests, and operational documentation are tracked. Pre-existing `preview.log` and `runtime/` may remain untracked and must not be staged.

- [ ] **Step 6: Commit documentation**

```bash
git add docs/operations.md
git commit -m "docs: record Quick Flip retirement"
```

- [ ] **Step 7: Run post-commit verification**

```bash
.venv/bin/python -m pytest -q
git status --short
git log --oneline 45bc71e..HEAD
```

Expected: the full suite passes; only pre-existing untracked `preview.log` and `runtime/` remain; the log contains only the retirement task commits.

Do not push, enable real orders, alter `.env`, modify remote Sheets, or start the Signal Quality Engine in this plan.
