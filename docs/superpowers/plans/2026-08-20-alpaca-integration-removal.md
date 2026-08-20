# Alpaca Integration Removal Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove the executable Alpaca integration and local Alpaca credentials while preserving historical research records and making Webull the sole active market-data provider.

**Architecture:** Remove Alpaca at its active boundaries in dependency order: production routing first, then provider/feed metadata, then new research acquisition, and finally the now-unreferenced client and configuration. Keep provider-neutral historical readers intact, preserve stored `ALPACA` labels, and use regression tests to prove no executable route can recreate an Alpaca client or fallback.

**Tech Stack:** Python 3.13, Webull OpenAPI market-data adapter, pytest, dotenv configuration.

**Spec:** `docs/superpowers/specs/2026-08-20-alpaca-integration-removal-design.md`

## Global Constraints

- `WEBULL_ORDER_SUBMISSION_ENABLED` remains hard-coded to `False`.
- `WEBULL_TRADING_KILL_SWITCH` remains hard-coded to `True`.
- `WEBULL_CAPITAL_DEPLOYMENT_FRACTION` remains `0.9`.
- Google Sheets remains reporting-only and is not an order source.
- Quick Flip remains retired from production routing, while its research and history remain intact.
- Do not stage or commit any file under `runtime/`.
- Do not stage or commit `.env`.
- Preserve historical CSV, JSON, text, report, documentation, fixture, and stored-source values that identify `ALPACA` as an old data source.
- No executable module may import, construct, authenticate, or request through an Alpaca client when this plan is complete.
- Webull is the only active provider for live, production, scanner, smoke, preflight, connection-test, and new research acquisition paths.
- A Webull scanner failure retains the existing configured symbols and never falls through to a second provider.
- New dashboard and Google Sheets output identifies the market-data source as `WEBULL`, never `ALPACA`, `IEX`, or `SIP`.
- The approved Webull order reconciliation design and plan remain unchanged and are not implemented in this branch.
- Use `../PythonProjects/bin/python -m pytest` from the repository root for every test command.
- Remove Alpaca assignments from the local ignored `.env` only after the reviewed code branch is complete, without printing values or changing unrelated lines.

## File Map

- Modify `trading_bot/bot.py`: remove the Alpaca client, provider selection, fallback routing, obsolete feed plumbing, and cross-provider research acquisition.
- Modify `trading_bot/config.py`: add a Webull source constant, then remove Alpaca credentials, URL, feed, and provider switches after all consumers migrate.
- Modify `trading_bot/dashboard_exporter.py`: emit fixed Webull source metadata rather than accepting an Alpaca feed.
- Modify `trading_bot/sheets_client.py`: record `WEBULL` for new production runs and remove Alpaca-specific wording.
- Modify `trading_bot/webull_strategy_market_data.py`: remove ignored Alpaca-compatible `feed` parameters while retaining Webull behavior.
- Modify `trading_bot/manipulation_selling_pressure_dataset.py`: preserve provider-neutral ATR helpers and remove only the Alpaca-backed acquisition function.
- Modify `trading_bot/quick_flip_monitor.py`: replace obsolete Alpaca-specific timestamp comments with provider-neutral/Webull wording.
- Modify `main.py`: remove the cross-provider `scanner-research` mode and obsolete Alpaca live comments.
- Delete `trading_bot/alpaca_client.py`: remove the network integration after all consumers are gone.
- Modify `tests/test_webull_primary_scanner.py` and `tests/test_scanner_integration.py`: prove Webull-only scanner behavior and safe failure fallback.
- Modify `tests/test_dashboard_exporter.py` and add production-run assertions: prove new output says `WEBULL`.
- Modify Webull/Quick Flip/live/research tests that still pass obsolete `data_feed` or `feed` arguments.
- Delete Alpaca-client-only tests after replacement boundaries prove their behavior is obsolete.
- Preserve historical `ALPACA` fixtures in `tests/test_scanner_master_dataset.py` and `tests/test_v1_top2_forward_integration.py`.

---

### Task 1: Remove Alpaca From Runtime and Scanner Routing

**Files:**
- Modify: `trading_bot/config.py:10-65`
- Modify: `trading_bot/bot.py:1-120,1010-1210,2107-2190`
- Modify: `tests/test_webull_primary_scanner.py`
- Modify: `tests/test_scanner_integration.py`
- Modify: `tests/test_native_live_architecture.py`

**Interfaces:**
- Consumes: `TradingBot._get_webull_strategy_market_data()` and `WebullStrategyMarketData.get_scanner_statistics()` / `.get_opening_reliability()` / `.test_connection()`.
- Produces: `WEBULL_DATA_SOURCE = "webull"` and a Webull-only `TradingBot.refresh_symbols_for_date(date_str: str) -> list[str]` runtime boundary.

- [ ] **Step 1: Write failing Webull-only construction and scanner tests**

In `tests/test_native_live_architecture.py`, add:

```python
def test_trading_bot_has_no_alpaca_runtime_client():
    bot = TradingBot()

    assert not hasattr(bot, "alpaca")
```

In `tests/test_webull_primary_scanner.py`, remove `FailingAlpaca`, `FallbackAlpaca`, and all `MARKET_DATA_PROVIDER` monkeypatches. Replace the two routing tests with these behaviors:

```python
def test_production_scanner_uses_webull_only(capsys):
    bot = TradingBot()
    webull = FakeWebull()
    bot.webull_strategy_market_data = webull

    selected = bot.refresh_symbols_for_date("2026-08-13")

    assert bot.scanner_data_source == "WEBULL"
    assert webull.statistics_calls == 1
    assert webull.reliability_calls == 1
    assert selected[:len(TICKERS)] == TICKERS
    assert len(selected) == len(TICKERS) + bot.scanner.rules.candidate_limit
    assert "Primary market data: WEBULL" in capsys.readouterr().out


def test_webull_failure_keeps_configured_symbols_without_fallback(capsys):
    bot = TradingBot()
    original = list(bot.scanner.current_symbols)
    bot.webull_strategy_market_data = FailingWebull()

    selected = bot.refresh_symbols_for_date("2026-08-13")

    assert selected == original
    assert bot.scanner_data_source is None
    output = capsys.readouterr().out
    assert "WEBULL scanner statistics failed" in output
    assert "all configured market-data sources" not in output
```

In `tests/test_scanner_integration.py`, delete the module-level Alpaca-provider fixture. Rename its fake to `FakeWebull`, install it as `bot.webull_strategy_market_data`, and assert its requested symbols. The failure test must use only `FailingWebull`; it must not create or assign `bot.alpaca`.

- [ ] **Step 2: Run the runtime tests and verify RED**

Run:

```bash
../PythonProjects/bin/python -m pytest -q \
  tests/test_native_live_architecture.py::test_trading_bot_has_no_alpaca_runtime_client \
  tests/test_webull_primary_scanner.py \
  tests/test_scanner_integration.py
```

Expected: the construction test fails because `TradingBot` still creates `self.alpaca`; scanner tests fail because provider selection can still call Alpaca.

- [ ] **Step 3: Implement the minimal Webull-only runtime path**

Add to `trading_bot/config.py`:

```python
WEBULL_DATA_SOURCE = "webull"
```

In `trading_bot/bot.py`:

- remove `from .alpaca_client import AlpacaClient`;
- remove `self.alpaca = AlpacaClient()`;
- stop importing `MARKET_DATA_PROVIDER`;
- leave the still-needed legacy `MARKET_DATA_FEED` import temporarily for Task 2 so intermediate commits remain runnable;
- replace the provider loop in `refresh_symbols_for_date()` with one Webull request;
- retain the exact existing scanner mathematics, reliability filtering, `self.scanner_statistics`, `self.symbol_reliability`, alternative display rows, and stock-universe update logic after data retrieval;
- on Webull statistics failure, set statistics/reliability/source to `None`, print a sanitized Webull failure, and use `fallback_symbols`;
- if reliability alone fails, continue with the successfully retrieved Webull statistics and no reliability filter;
- set `self.scanner_data_source = "WEBULL"` only after valid statistics are returned.

Use this request shape:

```python
market_data = self._get_webull_strategy_market_data()

try:
    statistics = market_data.get_scanner_statistics(
        symbols_csv=candidate_csv,
        date_str=date_str,
    )
    if not statistics:
        raise RuntimeError("No scanner statistics were returned.")
except Exception as error:
    print(f"WEBULL scanner statistics failed: {error}")
    statistics = None

reliability = None
if statistics is not None:
    try:
        reliability = market_data.get_opening_reliability(
            symbols_csv=reliability_csv,
            date_str=date_str,
        )
    except Exception as error:
        print(
            "WEBULL reliability check failed. "
            "Continuing without reliability filtering. "
            f"Reason: {error}"
        )
```

In `TradingBot.run()`, always use:

```python
recent_bars = (
    self._get_webull_strategy_market_data()
    .test_connection(self.symbols_csv)
)
```

Print `WEBULL` directly for the connection label. Do not retain a configurable provider branch.

- [ ] **Step 4: Run focused and runtime routing tests and verify GREEN**

Run:

```bash
../PythonProjects/bin/python -m pytest -q \
  tests/test_native_live_architecture.py \
  tests/test_webull_primary_scanner.py \
  tests/test_scanner_integration.py \
  tests/test_live_strategy_order.py \
  tests/test_production_workflow.py
```

Expected: all tests pass with no warnings.

- [ ] **Step 5: Commit Task 1**

```bash
git add \
  trading_bot/config.py \
  trading_bot/bot.py \
  tests/test_native_live_architecture.py \
  tests/test_webull_primary_scanner.py \
  tests/test_scanner_integration.py
git commit -m "Make runtime market data Webull only"
```

---

### Task 2: Replace Alpaca Feed Plumbing With Webull Source Metadata

**Files:**
- Modify: `trading_bot/dashboard_exporter.py:1-20,400-565`
- Modify: `trading_bot/sheets_client.py:2440-2490,2780-2820`
- Modify: `trading_bot/webull_strategy_market_data.py:430-1080`
- Modify: `trading_bot/bot.py:680-820,1000-1025,1450-1520,2340-2570,2920-3135,4075-4110,4380-4800,5530-5680`
- Modify: `trading_bot/quick_flip_monitor.py:35-155`
- Modify: `tests/test_dashboard_exporter.py`
- Modify: `tests/test_quick_flip_live_monitor.py`
- Modify: `tests/test_quick_flip_parallel_integration.py`
- Modify: `tests/test_manipulation_selling_pressure_shadow_bot.py`
- Modify: `tests/test_scanner_realized_research.py`
- Modify: `tests/test_webull_paper_analytics_dashboard.py`
- Modify: Webull strategy-market-data tests that pass `feed=`
- Create: `tests/test_webull_source_reporting.py`

**Interfaces:**
- Consumes: Task 1's `WEBULL_DATA_SOURCE` constant and Webull-only runtime routing.
- Produces: `DashboardExporter.build_payload` and `DashboardExporter.publish` without a `data_feed` argument; Webull market-data methods without ignored `feed` arguments; new output with `dataFeed == "WEBULL"`.

- [ ] **Step 1: Write failing source-reporting regressions**

Update the first dashboard regression in `tests/test_dashboard_exporter.py`:

```python
def test_complete_invest_includes_levels():
    payload = DashboardExporter.build_payload(
        date_str="2026-07-23",
        source="REPLAY",
        stocks={"TEST": complete_stock()},
        processed_bars={"TEST": 15},
    )

    assert payload["status"] == "COMPLETE"
    assert payload["dataFeed"] == "WEBULL"
```

Remove every explicit `data_feed="iex"` argument in dashboard tests and expect the request payload's `dataFeed` to equal `WEBULL`.

Create `tests/test_webull_source_reporting.py`:

```python
from trading_bot.sheets_client import SheetsClient


def test_production_run_records_webull_as_data_source():
    client = object.__new__(SheetsClient)
    worksheet = object()
    captured = {}
    client.get_or_create_worksheet = lambda **kwargs: worksheet
    client._replace_date_rows = lambda **kwargs: captured.update(kwargs)

    client.write_production_run("2026-08-20")

    row = captured["replacement_rows"][0]
    assert row[3] == "WEBULL"
```

Add a signature regression that calls each public Webull data method without `feed` and verifies the fake `_history` boundary receives the same symbol/timeframe request as before. Existing Webull adapter tests should provide the fixture; do not add a new fake Alpaca object.

- [ ] **Step 2: Run the source and signature tests and verify RED**

Run:

```bash
../PythonProjects/bin/python -m pytest -q \
  tests/test_dashboard_exporter.py \
  tests/test_webull_source_reporting.py \
  tests/test_webull_strategy_market_data.py
```

Expected: dashboard and Sheets assertions report `IEX`/`SIP` instead of `WEBULL`; obsolete signatures still expose or receive feed values.

- [ ] **Step 3: Remove feed parameters from Webull-native production APIs**

In `trading_bot/dashboard_exporter.py`:

- import `WEBULL_DATA_SOURCE` instead of `MARKET_DATA_FEED`;
- remove `data_feed` from `build_payload()` and `publish()`;
- remove the IEX/SIP validation;
- emit `"dataFeed": WEBULL_DATA_SOURCE.upper()`;
- remove `data_feed=data_feed` from the internal call.

In `trading_bot/sheets_client.py`, replace the production-run environment lookup with:

```python
WEBULL_DATA_SOURCE.upper()
```

Import `WEBULL_DATA_SOURCE` from config. Change the old “Alpaca bar” timestamp docstring to “market-data bar” without changing timestamp behavior.

In `trading_bot/webull_strategy_market_data.py`, remove `feed: str | None = None` and `del feed` from these exact methods:

```text
get_scanner_statistics
get_opening_reliability
get_historical_opening_15min_bars
get_opening_15min_bars
get_previous_day_ranges_all
get_historical_5min_bars
get_historical_1min_bars
```

Do not change Webull request construction, parsing, bar normalization, sorting, or validation.

In `trading_bot/bot.py`, remove `data_feed` parameters and forwarded arguments from these exact methods:

```text
run_scanner_realized_research
refresh_symbols_for_date
build_manipulation_selling_pressure_shadows
run_quick_flip_monitor
_publish_dashboard_session
_calculate_quick_flip_strategy
calculate_parallel_strategies
calculate_strategy
evaluate_active_strategy
```

For `evaluate_active_strategy()`, keep the one-argument compatibility behavior for `evaluation_end is None`:

```python
if evaluation_end is None:
    self.calculate_strategy(date_str)
else:
    self.calculate_strategy(
        date_str=date_str,
        evaluation_end=evaluation_end,
    )
```

Remove every `feed=data_feed`, `data_feed=MARKET_DATA_FEED`, and `data_feed=data_feed` call associated with those methods. Update user-facing Quick Flip and live comments to say Webull-native bars. In `trading_bot/quick_flip_monitor.py`, replace Alpaca-specific commentary with provider-neutral or Webull wording only; do not change candle aggregation behavior.

Update affected tests by deleting obsolete `data_feed="iex"` and `feed="iex"` arguments. Remove unused fake parameters rather than accepting `**kwargs` solely for compatibility. Preserve literal historical source values such as `"ALPACA"` when the test is reading an old stored row.

- [ ] **Step 4: Run affected reporting, Webull, Quick Flip, and live tests**

Run:

```bash
../PythonProjects/bin/python -m pytest -q \
  tests/test_dashboard_exporter.py \
  tests/test_webull_source_reporting.py \
  tests/test_webull_strategy_market_data.py \
  tests/test_manipulation_selling_pressure_shadow_bot.py \
  tests/test_quick_flip_live_monitor.py \
  tests/test_quick_flip_parallel_integration.py \
  tests/test_scanner_realized_research.py \
  tests/test_webull_paper_analytics_dashboard.py \
  tests/test_live_strategy_order.py \
  tests/test_production_workflow.py
```

Expected: all tests pass and new output consistently reports `WEBULL`.

- [ ] **Step 5: Commit Task 2**

Stage only the named tracked files, inspect the staged list, and commit:

```bash
git add \
  trading_bot/dashboard_exporter.py \
  trading_bot/sheets_client.py \
  trading_bot/webull_strategy_market_data.py \
  trading_bot/bot.py \
  trading_bot/quick_flip_monitor.py \
  tests/test_dashboard_exporter.py \
  tests/test_webull_source_reporting.py \
  tests/test_webull_strategy_market_data.py \
  tests/test_manipulation_selling_pressure_shadow_bot.py \
  tests/test_quick_flip_live_monitor.py \
  tests/test_quick_flip_parallel_integration.py \
  tests/test_scanner_realized_research.py \
  tests/test_webull_paper_analytics_dashboard.py
git diff --cached --name-only
git commit -m "Report Webull as the sole data source"
```

---

### Task 3: Retire New Alpaca-Backed Research Acquisition

**Files:**
- Modify: `main.py:1-115,160-185`
- Modify: `trading_bot/bot.py:220-820`
- Modify: `trading_bot/manipulation_selling_pressure_dataset.py`
- Modify: `tests/test_scanner_realized_research.py`
- Modify: `tests/test_manipulation_selling_pressure_dataset.py`
- Create: `tests/test_scanner_research_routing.py`

**Interfaces:**
- Consumes: Task 1's Webull-only data adapter and Task 2's feed-free Webull method signatures.
- Produces: private `TradingBot._write_webull_scanner_research(start_date_str: str, end_date_str: str) -> dict` for realized research; no public `scanner-research` CLI mode; provider-neutral ATR helpers remain importable.

- [ ] **Step 1: Write failing CLI and Webull-only research tests**

Create `tests/test_scanner_research_routing.py`:

```python
import sys

import main as main_module


def test_cross_provider_scanner_research_mode_is_retired(monkeypatch, capsys):
    class FakeBot:
        pass

    monkeypatch.setattr(main_module, "TradingBot", FakeBot)
    monkeypatch.setattr(
        sys,
        "argv",
        ["main.py", "scanner-research", "2026-08-01", "2026-08-20"],
    )

    assert "scanner-research" not in main_module.AVAILABLE_MODES
    assert main_module.main() == 2
    assert "Unknown mode" in capsys.readouterr().out
```

In `tests/test_scanner_realized_research.py`, replace the injected public cross-provider method with:

```python
def fake_webull_scanner_research(start_date_str, end_date_str):
    scanner_calls.append((start_date_str, end_date_str))
    return {"output_path": str(scanner_path)}


bot._write_webull_scanner_research = fake_webull_scanner_research
```

Call `run_scanner_realized_research()` without `data_feed` and assert the two-element call tuple.

Keep the existing ATR tests in `tests/test_manipulation_selling_pressure_dataset.py`. Add:

```python
def test_dataset_module_preserves_provider_neutral_atr_helpers():
    assert callable(build_atr_by_date)
```

- [ ] **Step 2: Run research tests and verify RED**

Run:

```bash
../PythonProjects/bin/python -m pytest -q \
  tests/test_scanner_research_routing.py \
  tests/test_scanner_realized_research.py \
  tests/test_manipulation_selling_pressure_dataset.py
```

Expected: the old mode remains available; realized research still calls `run_scanner_research`; the private Webull-only helper is absent.

- [ ] **Step 3: Implement Webull-only research boundaries**

In `main.py`:

- remove `"scanner-research"` from `AVAILABLE_MODES`;
- remove its dispatch branch and usage string;
- update the native-timeframe comments to identify Webull rather than Alpaca.

In `trading_bot/bot.py`, rename `run_scanner_research()` to `_write_webull_scanner_research()` and remove every Alpaca statistics request and failure branch. The method must generate rows only from `webull.scanner_statistics_from_daily_history` and continue writing the existing CSV schema with `source == "WEBULL"`. Preserve the model-ranking functions, output path, field names, deterministic ordering, and historical CSV reader compatibility.

Use this source assignment inside the per-date loop:

```python
statistics = webull.scanner_statistics_from_daily_history(
    daily_history=webull_history,
    date_str=date_str,
    lookback_days=30,
)
source_statistics = {"WEBULL": statistics}
```

If Webull history cannot be loaded, raise a sanitized `RuntimeError("WEBULL_SCANNER_RESEARCH_UNAVAILABLE")` before the date loop rather than producing an empty cross-provider file.

Update `run_scanner_realized_research()` to call:

```python
scanner_result = self._write_webull_scanner_research(
    start_date_str,
    end_date_str,
)
```

In `trading_bot/manipulation_selling_pressure_dataset.py`, delete only `build_research_dataset()` and now-unused imports. Preserve `daily_bar_date()` and `build_atr_by_date()` unchanged because `scanner_master_dataset.py` consumes them to read/analyze historical records.

- [ ] **Step 4: Run research and historical-reader tests and verify GREEN**

Run:

```bash
../PythonProjects/bin/python -m pytest -q \
  tests/test_scanner_research_routing.py \
  tests/test_scanner_realized_research.py \
  tests/test_manipulation_selling_pressure_dataset.py \
  tests/test_scanner_master_dataset.py \
  tests/test_v1_top2_forward_integration.py \
  tests/test_scanner_outcome_research.py \
  tests/test_scanner_research.py
```

Expected: all tests pass; historical `ALPACA` source fixtures remain accepted; no test performs an Alpaca request.

- [ ] **Step 5: Commit Task 3**

```bash
git add \
  main.py \
  trading_bot/bot.py \
  trading_bot/manipulation_selling_pressure_dataset.py \
  tests/test_scanner_realized_research.py \
  tests/test_manipulation_selling_pressure_dataset.py \
  tests/test_scanner_research_routing.py
git commit -m "Retire Alpaca research acquisition"
```

---

### Task 4: Delete the Alpaca Client and Runtime Configuration

**Files:**
- Delete: `trading_bot/alpaca_client.py`
- Modify: `trading_bot/config.py:1-65`
- Delete: `tests/test_optional_alpaca.py`
- Delete: `tests/test_dynamic_symbols.py`
- Delete: `tests/test_native_5min_bars.py`
- Delete: `tests/test_opening_15min_selection.py`
- Delete: `tests/test_scanner_statistics.py`
- Modify: `tests/test_native_live_architecture.py`
- Modify: `tests/test_preview_one_share_cap.py`
- Modify: Quick Flip tests that retain unused `FakeAlpaca` objects or `bot.alpaca` assignments
- Modify: active executable comments that still describe Alpaca as a current provider

**Interfaces:**
- Consumes: Tasks 1-3, which remove all executable consumers of Alpaca configuration and client behavior.
- Produces: no importable `trading_bot.alpaca_client`; no Alpaca credential/provider/feed configuration; preserved historical records; unchanged Webull safety constants.

- [ ] **Step 1: Write failing absence and safety regressions**

In `tests/test_native_live_architecture.py`, add:

```python
import importlib.util


def test_alpaca_network_client_module_is_removed():
    assert importlib.util.find_spec("trading_bot.alpaca_client") is None
```

Create or extend `tests/test_webull_config_safety.py` with:

```python
import trading_bot.config as config


def test_alpaca_runtime_configuration_is_removed():
    for name in (
        "API_KEY",
        "API_SECRET",
        "BASE_URL",
        "ALPACA_DATA_FEED",
        "MARKET_DATA_FEED",
        "MARKET_DATA_PROVIDER",
    ):
        assert not hasattr(config, name)
```

In `tests/test_preview_one_share_cap.py`, retain or add the exact final boundary:

```python
assert WEBULL_ORDER_SUBMISSION_ENABLED is False
assert WEBULL_TRADING_KILL_SWITCH is True
assert WEBULL_CAPITAL_DEPLOYMENT_FRACTION == 0.9
```

Remove unused `FakeAlpaca` classes and every assignment to `bot.alpaca` from Quick Flip tests. Do not remove Quick Flip strategy, research, backtest, or historical assertions.

- [ ] **Step 2: Run absence tests and verify RED**

Run:

```bash
../PythonProjects/bin/python -m pytest -q \
  tests/test_native_live_architecture.py::test_alpaca_network_client_module_is_removed \
  tests/test_webull_config_safety.py::test_alpaca_runtime_configuration_is_removed \
  tests/test_preview_one_share_cap.py
```

Expected: the module-existence and configuration-absence tests fail because the client and old settings still exist.

- [ ] **Step 3: Delete the integration and obsolete dedicated tests**

Delete `trading_bot/alpaca_client.py` and these tests whose only subject is that client:

```text
tests/test_optional_alpaca.py
tests/test_dynamic_symbols.py
tests/test_native_5min_bars.py
tests/test_opening_15min_selection.py
tests/test_scanner_statistics.py
```

Equivalent Webull behaviors remain covered by `tests/test_webull_strategy_market_data.py`, `tests/test_webull_primary_scanner.py`, and the scanner unit tests. Do not delete those replacements.

Remove from `trading_bot/config.py`:

```text
API_KEY
API_SECRET
BASE_URL
ALPACA_DATA_FEED
MARKET_DATA_FEED
MARKET_DATA_PROVIDER
```

Keep `WEBULL_DATA_SOURCE = "webull"`. Remove now-unused `os` imports only if no remaining setting uses them.

Clean active comments/docstrings in `main.py`, `trading_bot/bot.py`, `trading_bot/quick_flip_monitor.py`, `trading_bot/sheets_client.py`, and `trading_bot/webull_strategy_market_data.py` when they inaccurately describe Alpaca as a current source. Preserve historical-research documentation and stored fixtures that describe old Alpaca evidence.

- [ ] **Step 4: Verify tracked executable references and affected suites**

Run:

```bash
if rg -n \
  'AlpacaClient|self\.alpaca|ALPACA_API_KEY|ALPACA_API_SECRET|ALPACA_DATA_FEED|MARKET_DATA_PROVIDER|from \.alpaca_client|import trading_bot\.alpaca_client' \
  main.py trading_bot; then
  exit 1
fi

../PythonProjects/bin/python -m pytest -q \
  tests/test_webull_config_safety.py \
  tests/test_native_live_architecture.py \
  tests/test_webull_strategy_market_data.py \
  tests/test_webull_primary_scanner.py \
  tests/test_scanner_integration.py \
  tests/test_scanner_realized_research.py \
  tests/test_scanner_master_dataset.py \
  tests/test_quick_flip_live_monitor.py \
  tests/test_quick_flip_parallel_integration.py \
  tests/test_live_strategy_order.py \
  tests/test_production_workflow.py \
  tests/test_preview_one_share_cap.py
```

Expected: the reference scan is empty and all affected tests pass with no warnings.

- [ ] **Step 5: Run the complete suite and explicit safety checks**

Run:

```bash
../PythonProjects/bin/python -m pytest -q
../PythonProjects/bin/python -c 'from trading_bot.config import WEBULL_ORDER_SUBMISSION_ENABLED, WEBULL_TRADING_KILL_SWITCH, WEBULL_CAPITAL_DEPLOYMENT_FRACTION; assert WEBULL_ORDER_SUBMISSION_ENABLED is False; assert WEBULL_TRADING_KILL_SWITCH is True; assert WEBULL_CAPITAL_DEPLOYMENT_FRACTION == 0.9; print("submission=False kill_switch=True deployment_fraction=0.9")'
git diff --check
git status --short
```

Expected: the complete suite passes; the invariant command prints the three expected values; `runtime/` and `.env` are absent from the staged changes.

- [ ] **Step 6: Commit Task 4 without runtime data or credentials**

Stage the explicit tracked paths, inspect the staged list, and commit:

```bash
git add \
  trading_bot/alpaca_client.py \
  trading_bot/config.py \
  trading_bot/bot.py \
  trading_bot/quick_flip_monitor.py \
  trading_bot/sheets_client.py \
  trading_bot/webull_strategy_market_data.py \
  main.py \
  tests/test_optional_alpaca.py \
  tests/test_dynamic_symbols.py \
  tests/test_native_5min_bars.py \
  tests/test_opening_15min_selection.py \
  tests/test_scanner_statistics.py \
  tests/test_native_live_architecture.py \
  tests/test_webull_config_safety.py \
  tests/test_preview_one_share_cap.py \
  tests/test_quick_flip_live_monitor.py \
  tests/test_quick_flip_parallel_integration.py
git diff --cached --name-only
git commit -m "Remove Alpaca client and configuration"
```

Confirm the staged list contains no `.env`, `runtime/`, historical report, or historical dataset path.

---

## Post-Review Local Credential Scrub

This is a controller action against the primary local checkout after every task and the whole-branch review are clean. It is not delegated to a worktree implementer because `.env` is ignored and intentionally absent from isolated worktrees.

From `/Users/cameronrichardson/PycharmProjects/Professional-Day-Trading-Live`, remove only the four obsolete assignments without printing their values:

```bash
perl -i -ne 'print unless /^\s*(?:export\s+)?(?:ALPACA_API_KEY|ALPACA_API_SECRET|ALPACA_DATA_FEED|MARKET_DATA_PROVIDER)\s*=/' .env
```

Verify by key name only:

```bash
if rg -n \
  '^(export[[:space:]]+)?(ALPACA_API_KEY|ALPACA_API_SECRET|ALPACA_DATA_FEED|MARKET_DATA_PROVIDER)[[:space:]]*=' \
  .env >/dev/null; then
  echo "Alpaca keys remain" >&2
  exit 1
fi
echo "Alpaca credential/config keys removed"
git status --short
```

Expected: the success line prints; `.env` remains ignored and unstaged; unrelated credentials/settings are unchanged.

## Completion Checklist

- [ ] Every production behavior change was introduced only after its failing regression was observed.
- [ ] `TradingBot` has no Alpaca client or provider fallback.
- [ ] Webull failure retains existing configured symbols.
- [ ] New dashboard and Sheets output says `WEBULL`.
- [ ] Cross-provider and Alpaca-backed research acquisition routes are retired.
- [ ] Historical research artifacts and stored `ALPACA` source labels remain unchanged and readable.
- [ ] `trading_bot.alpaca_client` is not importable.
- [ ] Alpaca credentials, URL, feed, and provider switches are absent from tracked code.
- [ ] Alpaca assignments are removed from the local ignored `.env` without exposing values.
- [ ] Quick Flip research/history remains intact and Quick Flip remains retired from production routing.
- [ ] Webull submission stays disabled, the kill switch stays active, and deployment fraction stays `0.9`.
- [ ] Affected tests and the complete suite pass freshly.
- [ ] Independent review has no unresolved Critical or Important findings.
- [ ] `.env` and `runtime/` remain untracked and unstaged.
