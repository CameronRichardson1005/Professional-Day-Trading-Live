# Quick Flip Retirement Design

Date: 2026-09-03

Status: Approved for implementation planning

## Purpose

Fully retire Quick Flip from executable trading, research acquisition,
broker-preview preparation, capital allocation, dashboard publication,
and Google Sheets updates. Preserve all existing Quick Flip records as
unchanged historical evidence.

This is the first subproject in the approved quantitative-program
roadmap. After this cleanup is implemented and verified, the next
subproject will design and build a shadow-only Manipulation Signal
Quality Engine. The long-only Momentum Swing Engine follows in its own
design and implementation cycle.

## Current State

The scheduled production workflow currently runs Manipulation and does
not call the Quick Flip live monitor. Quick Flip nevertheless remains an
executable capability in the project:

- `TradingBot` constructs Quick Flip state and imports the strategy and
  monitor;
- live-monitor, parallel-evaluation, and preview methods remain callable;
- historical backfill calculates Quick Flip and rewrites its Sheets
  rows;
- scanner-realized research calculates new Quick Flip outcomes;
- the risk-adjusted shadow and committed allocator retain Quick Flip
  opportunities and capital sequencing;
- the Sheets client can create, write, format, and reorder Quick Flip
  worksheets;
- dashboard and preview representations can publish new Quick Flip data.

Retirement therefore means removing the remaining executable surfaces,
not merely leaving the production scheduler as it is.

## Safety Invariants

The following behavior must remain unchanged:

- Manipulation signal mathematics, entries, targets, and stops do not
  change.
- The V2 scanner formula, top-three setting, candidate universe, and
  affordability behavior do not change.
- Webull remains the only market-data and broker-preview provider.
- Real broker order submission remains disabled.
- Existing local paper-trading approval and protective-exit safeguards
  remain unchanged for Manipulation.
- Google Sheets remains a reporting destination, never an order source.
- Existing Quick Flip rows, tabs, CSV files, JSON files, reports, and
  documentation are not deleted, rewritten, migrated, or backfilled.
- Files under `runtime/` remain unstaged and uncommitted.
- Existing untracked files remain untouched.

The retirement is delivered atomically. No partially retired build may
be treated as deployable; verification must fail if an executable Quick
Flip surface or new Quick Flip write path remains.

## Chosen Boundary

Remove all code whose purpose is to generate, monitor, preview,
allocate, publish, or newly calculate Quick Flip activity. Keep only the
minimum backward-compatible reading behavior required to display or
analyze already-stored historical records without recalculating them.

Historical preservation means stored evidence remains readable. It does
not mean retaining a callable strategy, a live monitor, a backfill
calculator, or a broker-preview builder.

## Alternatives Considered

### Leave dormant Quick Flip code in place

This would be the smallest edit, but it would leave callable strategy,
preview, research, and Sheets-write paths that could be reactivated
accidentally. It does not satisfy full retirement.

### Hide Quick Flip behind a feature flag

A disabled flag would remove current use while preserving the same
maintenance burden and reactivation surface. The user selected full
retirement, so no Quick Flip runtime flag will be introduced.

### Remove executable Quick Flip and preserve historical evidence

This is the selected approach. It provides a clean Manipulation-only
runtime while retaining the historical record.

## Executable Code Changes

### Remove strategy, monitor, and preview implementations

Delete the active Quick Flip implementation modules:

- `trading_bot/quick_flip_strategy.py`
- `trading_bot/quick_flip_monitor.py`
- `trading_bot/quick_flip_webull_preview.py`
- `trading_bot/quick_flip_webull_preview_service.py`

Remove their imports, construction, state, configuration values, and
callable wrappers from `TradingBot` and other executable modules.

Delete tests whose sole purpose is to validate these retired
implementations. Replace them with focused negative regression tests at
the production, backfill, Sheets, dashboard, and allocation boundaries.

### Make `TradingBot` Manipulation-only

Remove Quick Flip attributes and helpers, including:

- strategy-monitor state and status dictionaries;
- preview lists and signal de-duplication;
- Quick Flip desktop notifications;
- WebSocket/REST reconciliation for the Quick Flip monitoring window;
- live and historical parallel strategy evaluation;
- Quick Flip capital-funded state;
- Quick Flip-specific summary and dashboard payload assembly.

The live workflow remains centered on the 09:30-09:45 opening window and
the existing Manipulation calculation. User-facing workflow text must
describe Manipulation only.

### Retire new Quick Flip historical calculations

The `backfill` command remains available for Manipulation. It must stop
calculating Quick Flip and must never replace, clear, or append rows in
the historical `Quick Flip Signals` or `Quick Flip Previews` tabs.

The scanner-realized research flow must stop generating new Quick Flip
signals or outcomes. Manipulation research remains supported. New
Manipulation datasets must not require the deleted Quick Flip strategy
or monitor.

Where existing combined dataset types are tightly coupled to historical
Quick Flip columns, split the active Manipulation calculation from a
legacy reader. The legacy reader may accept optional Quick Flip fields
from old files, but it must not import or execute Quick Flip strategy
code.

### Simplify allocation and shadow research

Remove Quick Flip adapters, opportunity construction, reserve fractions,
confirmation sequencing, and fallback capital decisions from:

- the committed live allocator;
- the risk-adjusted live shadow;
- risk-adjusted strategy adapters and reports;
- walk-forward allocation code used for new research.

The retained allocator becomes Manipulation-only. Historical combined
reports remain files on disk; they are not regenerated or rewritten by
the retirement.

This cleanup must not pre-implement the future Signal Quality Engine.
The existing Manipulation-only risk score may remain as a historical or
shadow baseline until that separate design is approved.

## Google Sheets Preservation

The code must make no future write, clear, replacement, formatting, or
reordering request targeted at:

- `Quick Flip Signals`
- `Quick Flip Previews`

Existing tabs and their rows stay in the workbook exactly as historical
records. The retirement does not delete, rename, hide, protect, or move
those remote tabs.

Remove Quick Flip tabs from active workbook-creation, layout, formatting,
and ordering policies. A workbook that already contains them remains
valid; the bot simply stops managing them.

Rename Manipulation-facing descriptions that currently call the clean
workbook a “Manipulation + Quick Flip” workbook. Do not rename the remote
workbook itself unless separately requested.

## Dashboard and Stored-Record Compatibility

New live and backfill dashboard payloads contain Manipulation data only.
No new Quick Flip cards, previews, allocations, or status values are
published.

Backward-compatible dashboard parsing may continue to recognize Quick
Flip fields in stored historical sessions. That compatibility must be
read-only and must not synthesize current Quick Flip output.

Generic historical trade and P&L readers may continue to display a
stored strategy label of `Quick Flip`. Validation logic may accept old
Quick Flip-shaped records when reading history, but new order, preview,
or paper-trade records cannot be created with that strategy label.

## Configuration and Documentation

Remove Quick Flip runtime configuration, including its monitor start,
cutoff, and polling interval. Remove comments and help text that imply
Quick Flip is an available current strategy.

Add a concise retirement note to relevant operational documentation:

- retired effective with this release;
- no future monitoring, previews, Sheets writes, or research acquisition;
- historical records intentionally preserved;
- Manipulation is the sole active strategy.

Historical research documents remain unchanged. Add the retirement note
to current operational documentation instead of modifying old research
reports.

## Error Handling

- Production initialization must not import or construct any Quick Flip
  component.
- Missing historical Quick Flip tabs or files never interrupt
  Manipulation because active code no longer depends on them.
- Old records with Quick Flip fields remain readable without importing a
  deleted module.
- A new request that attempts to create a Quick Flip preview or paper
  record is rejected as an unsupported retired strategy.
- Manipulation research failures remain isolated from production, as
  they are today.

## Testing Strategy

Implementation uses red-green-refactor TDD. Tests must first expose each
retired executable boundary before the implementation removes it.

Focused tests cover:

- constructing `TradingBot` creates no Quick Flip component or state;
- live, live-dry-run, and production routes execute Manipulation only;
- no CLI mode or public bot method can start Quick Flip monitoring;
- historical backfill returns and writes Manipulation only;
- backfill never calls a Quick Flip worksheet writer and never clears
  historical Quick Flip rows;
- workbook initialization and finalization do not create, format,
  reorder, or otherwise manage Quick Flip tabs;
- new dashboard payloads contain no Quick Flip result, preview, or
  allocation data;
- committed and risk-adjusted allocation accept Manipulation
  opportunities only;
- scanner-realized research calculates Manipulation without importing
  Quick Flip modules;
- historical CSV/JSON rows containing Quick Flip fields remain readable
  where a retained historical reader requires them;
- new preview or paper records labeled Quick Flip are rejected;
- Manipulation signal results and preview behavior are unchanged on
  representative fixtures;
- scanner selection and affordability tests remain unchanged;
- executable source contains no import of the deleted Quick Flip
  modules;
- the affected suites and complete test suite pass;
- `runtime/`, local logs, credentials, and existing untracked files are
  not staged.

## Acceptance Criteria

The retirement is complete when:

1. No executable module can construct, evaluate, monitor, or preview
   Quick Flip.
2. No active route calculates new Quick Flip research or backfill
   results.
3. No Google Sheets request creates, writes, clears, formats, reorders,
   or deletes a Quick Flip tab.
4. No new dashboard session publishes Quick Flip data.
5. New allocation and shadow calculations are Manipulation-only.
6. Historical Quick Flip records remain unchanged and readable without
   executing Quick Flip code.
7. Manipulation behavior, scanner behavior, Webull safety settings, and
   order-submission safeguards remain unchanged.
8. TDD evidence and a complete passing test run are recorded before the
   implementation is committed.
9. No runtime artifact, credential, log, or unrelated user file is
   staged or committed.

## Explicit Non-Goals

- Deleting, rewriting, migrating, or recomputing historical Quick Flip
  records.
- Deleting or renaming existing Quick Flip Google Sheets tabs.
- Changing the Manipulation strategy rules.
- Changing scanner rankings, top-three selection, or affordability.
- Building the Signal Quality Engine in the retirement change.
- Building the Momentum Swing Engine in the retirement change.
- Building a multi-strategy capital allocator.
- Enabling real broker order submission or autonomous trading.
