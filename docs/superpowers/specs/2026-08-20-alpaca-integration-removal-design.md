# Alpaca Integration Removal Design

Date: 2026-08-20

Status: Approved for implementation planning

## Purpose

Make the executable trading project Webull-only by removing the Alpaca network integration, its runtime configuration, and its local credentials. Preserve historical research evidence and historical source labels so earlier results remain understandable and reproducible as records.

This change removes the ability to fetch new Alpaca data. It does not delete or rewrite historical research outputs that were produced from Alpaca data.

## Safety Invariants

The following behavior remains unchanged:

- `WEBULL_ORDER_SUBMISSION_ENABLED` remains hard-coded to `False`.
- `WEBULL_TRADING_KILL_SWITCH` remains hard-coded to `True`.
- `WEBULL_CAPITAL_DEPLOYMENT_FRACTION` remains `0.9`.
- Google Sheets remains reporting-only and is not an order source.
- Quick Flip remains retired from production routing, while its research and history remain intact.
- No file under `runtime/` is staged or committed.
- No real Webull order placement, replacement, modification, cancellation, preview routing, or submission is added.
- The approved Webull order reconciliation work remains paused and unchanged until this cleanup is complete.

## Chosen Boundary

Remove Alpaca from all code paths that can execute, authenticate, make network requests, select a market-data provider, or generate new research data. Webull becomes the only supported market-data provider for live, production, scanner, smoke, preflight, and connection-test workflows.

Preserve historical evidence rather than scrubbing the word `ALPACA` globally. Existing reports, datasets, documentation, committed fixtures, and historical source labels may continue to identify Alpaca as the source that produced old data. Those preserved records must not import the Alpaca client, require Alpaca credentials, or initiate Alpaca requests.

## Alternatives Considered

### Disable Alpaca but retain the client

This would remove live routing while leaving credentials, network code, and a future accidental activation surface. It does not satisfy the request to remove the integration.

### Move the client into a research-only package

This would preserve the ability to fetch new Alpaca research data, but it would still retain the integration and credentials. It also leaves two market-data implementations to maintain.

### Remove executable integration and preserve records

This is the selected approach. It produces a clear Webull-only runtime while keeping historical research evidence intact.

## Executable Code Changes

### Delete the Alpaca network client

Delete `trading_bot/alpaca_client.py`. Remove all imports, construction, attributes, and calls to `AlpacaClient` from executable modules.

Delete tests whose sole purpose is to validate the Alpaca client or Alpaca fallback. Migrate tests for provider-neutral scanner calculations to Webull or provider-neutral fixtures. Tests must not retain a fake Alpaca object merely to satisfy an obsolete interface.

### Make scanner routing Webull-only

`TradingBot` no longer creates `self.alpaca`. `refresh_symbols_for_date()` requests statistics and opening reliability only from `WebullStrategyMarketData`.

If Webull scanner data fails, the existing safe behavior remains: log the failure and continue with the existing configured tickers. There is no second network-provider fallback.

The scanner still uses the current ranking formulas, candidate universe, reliability rules, and fallback symbol list. Removing Alpaca must not alter selection mathematics.

### Make validation and connection modes Webull-only

The general connection test, smoke checks, preflight checks, live mode, live dry-run, and production mode use Webull only. User-facing messages identify Webull directly rather than interpolating a configurable provider.

The old `MARKET_DATA_PROVIDER` switch is removed so environment configuration cannot reactivate Alpaca.

### Retire new Alpaca-backed research acquisition

Research analysis code that operates only on already-stored rows remains available. Code whose purpose is to fetch new Alpaca bars or compare fresh Alpaca results with Webull is removed or converted to Webull-only acquisition when the same research behavior is already supported by `WebullStrategyMarketData`.

Remove the cross-provider `scanner-research` command from `AVAILABLE_MODES` and remove its executable acquisition method. Preserve its existing historical outputs and research conclusions. Do not add a replacement command that silently claims cross-provider comparison.

The Alpaca-backed selling-pressure dataset fetcher is removed from executable code. Existing selling-pressure research records, analyzers, and historical output files remain untouched.

## Configuration and Credential Removal

Remove these runtime configuration surfaces from `trading_bot/config.py` and their consumers:

- `ALPACA_API_KEY`
- `ALPACA_API_SECRET`
- the Alpaca base URL
- `ALPACA_DATA_FEED`
- `MARKET_DATA_PROVIDER`

Replace generic provider/feed defaults only where a live consumer still needs a value. Webull-native components must not retain an Alpaca feed setting such as `iex` or `sip`.

Remove the four corresponding assignments from the local ignored `.env` file if present. This credential scrub must:

- never print credential values;
- preserve every unrelated `.env` line exactly;
- avoid staging or committing `.env`;
- verify by key name only that the Alpaca assignments are absent afterward.

No other credential is rotated, deleted, or rewritten by this change.

## Historical Research Preservation

Do not delete or rewrite:

- historical CSV, JSON, text, or report artifacts;
- research conclusions or documentation describing past Alpaca results;
- source fields in stored records whose historical value is `ALPACA`;
- generic analysis code that can read historical provider-labeled records without network access;
- Quick Flip research, backtests, tests, or historical evidence except where a test double is renamed to reflect the now-Webull-only executable interface.

Historical records may contain market-data values and provider names. They must not contain active credentials as part of this cleanup.

## Reporting Metadata

New live and dashboard output identifies Webull as the market-data source. Generic historical readers continue to display the source recorded in historical data.

Any sheet/dashboard field that currently reads `ALPACA_DATA_FEED` for new output must instead use the actual Webull source vocabulary already established by the Webull market-data adapter. It must not label new Webull data as `IEX`, `SIP`, or `ALPACA`.

## Error Handling

- A Webull scanner or connection failure is reported as a Webull failure.
- Scanner failure remains fail-safe by retaining the existing configured symbols; it does not trigger another provider.
- Removed Alpaca-only CLI routes return normal invalid-mode or usage behavior rather than attempting compatibility fallbacks.
- Historical record readers accept old `ALPACA` source labels without attempting a network request.
- No error output includes credentials or secret values.

## Testing Strategy

Implementation uses red-green-refactor TDD. A regression must first demonstrate each obsolete executable surface before it is removed.

Tests cover:

- constructing `TradingBot` creates no Alpaca client or Alpaca attribute;
- scanner refresh uses Webull once and never attempts provider fallback;
- Webull scanner failure safely retains configured symbols;
- live, production, smoke, preflight, and connection-test routing has no Alpaca call path;
- executable modules contain no Alpaca client import or provider switch;
- Alpaca-only CLI acquisition modes are removed or are demonstrably Webull-only;
- new dashboard and sheet output uses Webull source metadata;
- historical fixtures and stored source labels remain readable;
- dedicated Alpaca client/fallback tests are removed, while useful provider-neutral behavior remains tested at its new boundary;
- the three Webull safety settings retain their exact values;
- affected scanner, research, dashboard, Quick Flip, parallel, live, production, and Webull suites pass;
- the complete suite passes;
- no file under `runtime/` or `.env` is staged.

## Acceptance Criteria

The cleanup is complete when:

1. No executable module imports, constructs, or calls an Alpaca client.
2. No active route can authenticate to or request data from Alpaca.
3. Alpaca credentials and provider/feed switches are absent from code and the local `.env` file.
4. Webull is the sole live and scanner market-data provider.
5. Webull failure cannot fall through to Alpaca and retains the safe configured-symbol fallback.
6. New output does not label Webull data as Alpaca, IEX, or SIP.
7. Historical research records and their original source labels remain unchanged and readable.
8. All Webull trading safety invariants remain unchanged.
9. TDD evidence, affected tests, and the complete suite are recorded before the implementation commits.
10. `runtime/` and `.env` remain untracked and unstaged.

## Explicit Non-Goals

- Deleting or rewriting historical research records.
- Recomputing historical research with Webull data.
- Removing generic scanner/research analysis that does not contact Alpaca.
- Changing scanner ranking mathematics or the candidate universe.
- Changing Google Sheets trading inputs or enabling automated orders.
- Enabling Webull order submission.
- Deleting Quick Flip research or history.
- Implementing the paused Webull order reconciliation plan in the same change.
