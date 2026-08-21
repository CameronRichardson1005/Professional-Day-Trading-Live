# Final Fix Wave Report: Paper Lifecycle Readiness

Date: 2026-08-21

Status: DONE

## Outcome

All final-review findings were fixed without adding scheduling, broker operations,
or any live-order capability. Completed bars now normalize to UTC, the lifecycle
record durably carries the end time of the latest accepted completed bar, and an
OPEN order accepts a successor only when the bar starts at or after that watermark
and ends after it. Overlapping, replayed, stale, and cross-restart out-of-order
bars return `STALE_BAR` without changing the ledger.

The tracker now sanitizes initial store read/validation failures as
`PaperLifecycleError("LIFECYCLE_STORE_UNAVAILABLE")`. Extrema are rounded to the
store's four-decimal representation before comparison and persistence, so a
sub-four-decimal observation does not repeatedly trigger writes on replay.

The readiness proof reloads the complete ledger after duplicate rejection,
asserts exactly one record, passes all durable records to the performance builder,
and checks target exit price, close time, MFE, MAE, return, realized P&L, and all
relevant exactly-once counters. Its secret scan removes separators and lowercases
the complete serialized text before checking token variants, camelCase/snake_case
`appSecret`, `accountId`, and `rawResponse`, plus the actual approval-token value.

`WEBULL_ORDER_SUBMISSION_ENABLED` remains `False` and
`WEBULL_TRADING_KILL_SWITCH` remains `True`.

## Files Changed

- `trading_bot/webull_paper_lifecycle.py`
  - Normalizes aware `CompletedBar` timestamps to UTC.
  - Wraps initial store errors with the sanitized stable lifecycle code.
  - Seeds and advances the observation watermark.
  - Rejects bars whose end does not advance the watermark or whose start overlaps
    the prior accepted completed bar.
  - Compares four-decimal normalized extrema before classifying metric changes.
- `trading_bot/webull_paper_order_store.py`
  - Adds optional `last_observed_bar_end` to the paper-order record.
  - Validates timezone awareness and ordering against fill and close timestamps.
  - Serializes the watermark as UTC and parses it as an optional field.
- `tests/test_webull_paper_lifecycle.py`
  - Adds UTC normalization, same-entry-bar target/stop, overlapping successor,
    restart/out-of-order, watermark replay, corrupt initial store, watermark-only
    observation, and rounded-extrema replay coverage.
- `tests/test_webull_paper_lifecycle_persistence.py`
  - Adds watermark persistence, validation, timezone, and legacy compatibility
    coverage.
- `tests/test_webull_paper_lifecycle_readiness.py`
  - Strengthens complete-ledger, exact metric, exactly-once, and canonical secret
    assertions.

## Schema and Backward Compatibility

The JSON schema version remains `1`. `last_observed_bar_end` is an optional UTC
timestamp. Existing version-1 records that omit it still load with `None`. For a
legacy OPEN record, the tracker uses `filled_at` as the initial effective
watermark, so an overlapping successor cannot be applied even before the record
has been rewritten in the new shape. New entries persist the entry bar's end as
the watermark, and every later accepted OPEN observation advances it atomically
with extrema or exit state.

The new dataclass field was appended after all existing optional fields, preserving
their positional order. No existing method signature or broker-facing interface
changed. Pending and legacy closed records may omit the watermark; a present
watermark must be timezone-aware, cannot exist without a fill, cannot precede the
fill, and cannot follow the close.

## TDD Record

### Baseline

Command:

```text
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py tests/test_webull_paper_lifecycle_persistence.py tests/test_webull_paper_lifecycle_readiness.py -q
```

Result before new regressions: `24 passed, 1 warning in 0.30s`. The warning was
only the sandbox preventing pytest cache writes.

### RED

After adding the regression tests, the same command produced:

```text
10 failed, 23 passed, 2 warnings in 0.39s
```

The intended failures demonstrated:

- non-UTC timestamps were not normalized;
- the persisted record had no watermark;
- a target bar overlapping the entry bar closed the order;
- a pre-watermark bar submitted after restart closed the order;
- replay of an already observed open bar was treated as a new observation;
- the initial corrupt-store error escaped as `WebullPaperOrderStoreError`;
- watermark schema, restart, and validation support were absent.

One rounded-extrema test initially errored because its fixture's high was below
its inherited open, correctly exercising bar validation rather than the intended
behavior. The fixture was corrected to valid OHLC input before GREEN.

### GREEN

Command:

```text
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py tests/test_webull_paper_lifecycle_persistence.py tests/test_webull_paper_lifecycle_readiness.py -q
```

Result: `33 passed, 1 warning in 0.28s`.

The focused lifecycle plus complete store suite then passed:

```text
44 passed, 1 warning in 0.35s
```

Command:

```text
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py tests/test_webull_paper_lifecycle_persistence.py tests/test_webull_paper_lifecycle_readiness.py tests/test_webull_paper_order_store.py -q
```

## Affected-Suite Verification

Command:

```text
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py tests/test_webull_paper_lifecycle_persistence.py tests/test_webull_paper_lifecycle_readiness.py tests/test_webull_paper_order_store.py tests/test_webull_paper_order_service.py tests/test_webull_paper_performance.py tests/test_webull_integrated_paper_approval.py tests/test_production_workflow.py -q
```

Result: `84 passed, 1 warning in 0.54s`. The warning was only the sandboxed pytest
cache write.

## Full Verification

The first sandboxed full-suite run executed all tests but eight CLI tests could
not create the normal worktree log file. Its exact result was
`8 failed, 898 passed in 2.65s`, with every failure caused by
`PermissionError` for `logs/2026-08-21.log`.

The required rerun with normal worktree write access used:

```text
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest -q -p no:cacheprovider
```

Result: `906 passed in 2.22s`.

Safety constants and diff integrity:

```text
WEBULL_ORDER_SUBMISSION_ENABLED=False
WEBULL_TRADING_KILL_SWITCH=True
```

`git diff --check` exited `0` with no output before the implementation commit.
`git diff HEAD^ --check` also exited `0` after the commit.

## Commit

- `03b07befca4f250237edda0e6aa9c51ae6900d79` —
  `Harden paper lifecycle temporal ordering`

## Self-Review

- Re-read the approved design and checked every final-review finding against the
  code and tests.
- Confirmed the tracker still makes no order submission, cancellation,
  replacement, preview, approval, account, or broker call.
- Confirmed stop-first conservative precedence remains unchanged for valid
  successor bars and the entry bar can only open, never exit.
- Confirmed the store remains the sole restart state and every accepted OPEN bar
  persists its watermark before a later bar can be considered.
- Confirmed stale/overlapping bars are rejected before extrema or exit evaluation
  and do not call `update`.
- Confirmed store-normalized extrema are used in the durable replacement, while
  watermark-only progress remains explicit and replay-safe.
- Confirmed the new optional field does not shift existing optional positional
  constructor arguments.
- Confirmed the readiness builder receives the full durable ledger rather than a
  hand-selected record.
- Mutation check: removing watermark persistence, either temporal comparison,
  UTC normalization, load-error wrapping, extrema rounding, complete-ledger use,
  or canonical secret normalization would fail a focused regression or the
  strengthened readiness proof.

## Concerns

No functional concerns. The environment restricts pytest cache and worktree log
writes in the default sandbox; verification was rerun with normal worktree access
and passed all 906 tests. No runtime credential, preview log, or broker payload
was added or committed.
