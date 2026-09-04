# Trading Bot Operations

## Active strategy

Manipulation is the sole active strategy. It uses the 09:30-09:45 New York opening candle and the existing Webull-backed scanner and preview workflow.

## Retired strategy history

Quick Flip is retired. The bot does not monitor, calculate, preview, allocate to, publish, backfill, or write new research for Quick Flip. Existing Quick Flip spreadsheet tabs and stored CSV/JSON/report records are preserved as unmanaged historical evidence and are not rewritten by current workflows.

## Order safety

Real broker order submission remains disabled. Google Sheets is reporting-only and is never an order source.
