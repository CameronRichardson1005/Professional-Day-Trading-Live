# Trading Bot Operations

## Active strategy

Manipulation is the sole active strategy. It uses the 09:30-09:45 New York opening candle and the existing Webull-backed scanner and preview workflow.

## Retired strategy history

Quick Flip is retired. The bot does not monitor, calculate, preview, allocate to, publish, backfill, or write new research for Quick Flip. Existing Quick Flip spreadsheet tabs and stored CSV/JSON/report records are preserved as unmanaged historical evidence and are not rewritten by current workflows.

## Order safety

Real broker order submission remains disabled. Google Sheets is reporting-only and is never an order source.

## Signal Quality shadow

The Signal Quality Engine scores existing long-only Manipulation `INVEST` signals after the operational workflow. It predicts expected percentage return and writes local research artifacts under `runtime/research/signal_quality`. Scores are observation-only: they do not create or reject signals, change scanner ranks, resize previews, allocate capital, write Google Sheets, or submit orders.

Build the dataset, chronological walk-forward evaluation, validation summary, and latest frozen model with:

```bash
python main.py signal-quality-backfill START_DATE END_DATE
```

This command is an explicit offline research job and may read Webull market history. It does not run automatically. A frozen model's training cutoff must be strictly earlier than every live date it scores.
