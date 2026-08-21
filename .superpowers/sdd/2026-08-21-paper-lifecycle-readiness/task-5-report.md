# Task 5: Complete Local Readiness Proof

## Files changed

- `tests/test_webull_paper_lifecycle_readiness.py` (new): composes the real
  local preview store, approval queue, paper-order service/store, lifecycle
  tracker, and daily-performance builder.
- `.superpowers/sdd/2026-08-21-paper-lifecycle-readiness/task-5-report.md`
  (new): task handoff record.

No production files changed. The readiness proof passed against the reviewed
implementation, so no integration correction was warranted.

## Readiness result

PASS. The test persists a `PREVIEW READY` OPEN proposal for 10 shares at
`$7.00`, with target `$7.50`, stop `$6.75`, and `$70.00` exposure; approves
the exact proposal; creates deterministic paper order `paper-order-1`; blocks
the duplicate submission; restarts from the persisted ledger; fills and exits
at target; reports one approved, closed `$5.00` P&L trade; and confirms
replaying both completed bars leaves the ledger bytes unchanged.

The test passed immediately against the existing local components:

```
1 passed in 0.20s
```

No production change followed this result.

## Secret and safety checks

The readiness test reads the generated preview and paper-order JSON as
lowercase text and asserts neither contains `approval_token`, the actual
approval-token value, `app_secret`, `account_id`, or `raw_response`.

The required runtime configuration assertion passed:

```
submission=False kill_switch=True
```

`git status --short` before staging showed only the new readiness test. No
`runtime/` file, credential file, or `preview.log` was changed or staged.

## Verification

Affected suite:

```
64 passed in 0.57s
```

Full suite:

```
896 passed in 2.77s
```

`git diff --check` exited cleanly.

## Commit

`Prove local paper order lifecycle readiness`

## Self-review

- Uses real persistence, approval, service, lifecycle, and performance
  components; the sole fake is the permitted deterministic account-snapshot
  boundary.
- Uses hand-checked literals for entry, target, stop, P&L, and daily report
  expectations.
- Tests externally observable replay idempotency through the durable store's
  bytes, rather than mocks or implementation details.
- Preserves real-order safety settings and makes no broker or scheduling call.

## Concerns

No functional concerns. The brief's relative interpreter path
`../PythonProjects/bin/python` does not resolve from this worktree; all tests
were run with the required absolute interpreter path instead. Sandboxed pytest
cannot write its local cache and produces a cache-only warning, so the final
test runs used normal worktree cache access and completed with zero warnings.

## Fix Round 1

Strengthened the readiness characterization to make the durable lifecycle
transition observable. The test now processes the entry bar separately, reloads
through a newly instantiated `WebullPaperOrderStore`, and asserts `OPEN`, fill
price `$7.00`, entry-bar fill time, high `$7.20`, and low `$6.95`. A new tracker
backed by a newly instantiated store then processes the target bar before the
test reloads and asserts `CLOSED`.

The added assertions passed immediately, so this was a characterization
strengthening rather than a demonstrated production defect. No production file
changed.

Exact commands and results:

```
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle_readiness.py -q
1 passed in 0.18s

/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_webull_paper_lifecycle.py tests/test_webull_paper_lifecycle_readiness.py tests/test_webull_paper_order_service.py tests/test_webull_paper_lifecycle_persistence.py tests/test_webull_paper_performance.py tests/test_webull_integrated_paper_approval.py tests/test_production_workflow.py -q
64 passed in 0.52s
```
