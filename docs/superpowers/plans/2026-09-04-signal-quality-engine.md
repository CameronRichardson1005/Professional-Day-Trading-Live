# Manipulation Signal Quality Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a causal, long-only, shadow-only engine that predicts expected percentage return and assigns an auditable 0–100 quality score to existing Manipulation `INVEST` signals.

**Architecture:** Build immutable pre-09:45 features, join them to clean realized Manipulation outcomes, fit a deterministic standard-library Huber-ridge model, and evaluate it through chronological walk-forward folds. Persist versioned local research artifacts and add a nonfatal live shadow hook that runs only after the existing operational workflow.

**Tech Stack:** Python 3.13 standard library, dataclasses, CSV/JSON, pytest, existing Webull market-data adapter. No NumPy, SciPy, scikit-learn, pandas, or new runtime dependency.

**Spec:** `docs/superpowers/specs/2026-09-04-signal-quality-engine-design.md`

## Global Constraints

- Score only existing long-only Manipulation `INVEST` signals.
- Optimize expected `manipulation_return_pct`; clean `NOT_FILLED` signals retain zero return.
- Every feature must be known by 09:45 New York time or come from a date strictly before the scored date.
- Training dates must be strictly earlier than the prediction date.
- Default warmup is 40 prior sessions and 250 eligible observations.
- Use expanding history up to 252 sessions, then retain the newest 252 prior sessions.
- Use deterministic L2-regularized Huber regression with epsilon `1.35`, L2 penalty `1.0`, at most `100` IRLS iterations, and tolerance `1e-8`.
- Do not add external numerical or machine-learning dependencies.
- Signal Quality output is local and shadow-only. It must not write Google Sheets or the dashboard.
- It must not mutate `Stock`, scanner state, previews, allocations, approvals, paper orders, or live-order state.
- Signal Quality failures must never interrupt the existing production workflow.
- Preserve the V2 scanner, Top-3, permanent universe, reliability rules, affordability behavior, Manipulation geometry, and all order-safety constants.
- Keep `REAL_ORDER_SUBMISSION_ENABLED = False`.
- Do not stage `.env`, `preview.log`, `runtime/`, logs, credentials, or unrelated user changes.
- Use `/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest` from the isolated worktree.

---

## File Structure

- Create `trading_bot/signal_quality_features.py`: immutable causal feature construction.
- Create `trading_bot/signal_quality_dataset.py`: historical joins, eligibility filtering, deterministic CSV input/output, and covering-master discovery.
- Create `trading_bot/signal_quality_model.py`: standardization, Huber-ridge fitting, prediction, contributions, calibration, and strict model serialization.
- Create `trading_bot/signal_quality_walk_forward.py`: chronological folds, observation records, validation metrics, bootstrap confidence intervals, and report writers.
- Create `trading_bot/signal_quality_live_shadow.py`: causal model discovery, current feature assembly, status payloads, and atomic live JSON.
- Create `trading_bot/signal_quality_backfill.py`: offline Webull research orchestration.
- Modify `trading_bot/bot.py`: thin backfill delegate and isolated end-of-workflow live shadow wrapper.
- Modify `main.py`: add only the `signal-quality-backfill START_DATE END_DATE` research command.
- Create focused tests matching each module.
- Modify `tests/test_live_strategy_order.py`, `tests/test_production_workflow.py`, and `tests/test_strategy_configuration.py`: assert non-interference and safety boundaries.
- Modify `docs/operations.md`: document the new local shadow observer.

### Task 1: Build immutable causal features

**Files:**
- Create: `trading_bot/signal_quality_features.py`
- Create: `tests/test_signal_quality_features.py`

**Interfaces:**
- Consumes: `date | str`, an existing `Stock`, prior native opening bars, prior daily bars, and optional V2 context.
- Produces:
  - `FEATURE_SCHEMA_VERSION = "SIGNAL_QUALITY_FEATURES_V1"`
  - `CONTINUOUS_FEATURE_NAMES: tuple[str, ...]`
  - `MISSING_INDICATOR_NAMES: tuple[str, ...]`
  - `MODEL_FEATURE_NAMES: tuple[str, ...]`
  - `SignalQualityFeatureError(ValueError)`
  - `SignalQualityFeatures` frozen dataclass
  - `build_signal_quality_features(*, trading_date, stock, prior_opening_bars, prior_daily_bars, v2_score=None, v2_rank=None, v2_eligible_count=None) -> SignalQualityFeatures`
  - `SignalQualityFeatures.model_mapping() -> dict[str, float | None]`

- [ ] **Step 1: Write failing geometry and volume tests**

Create literal fixtures in `tests/test_signal_quality_features.py`. The primary fixture must use:

```python
stock = Stock(symbol="TEST")
stock.signal = "INVEST"
stock.atr = 1.0
stock.opening_bar = {
    "t": "2026-08-14T13:30:00Z",
    "o": 10.50,
    "h": 11.50,
    "l": 10.00,
    "c": 10.20,
    "v": 100_000,
}
features = build_signal_quality_features(
    trading_date="2026-08-14",
    stock=stock,
    prior_opening_bars=opening_bars(
        dates_before="2026-08-14",
        volumes=[50_000] * 20,
    ),
    prior_daily_bars=daily_bars(
        dates_before="2026-08-14",
        closes=[10.0] * 20,
    ),
    v2_score=12.5,
    v2_rank=2,
    v2_eligible_count=5,
)
assert features.opening_range_atr == pytest.approx(1.5)
assert features.red_body_fraction == pytest.approx(0.2)
assert features.close_location == pytest.approx(2 / 15)
assert features.upper_wick_fraction == pytest.approx(2 / 3)
assert features.lower_wick_fraction == pytest.approx(0.0)
assert features.atr_price_fraction == pytest.approx(0.1)
assert features.relative_opening_volume_20 == pytest.approx(2.0)
assert features.v2_rank_percentile == pytest.approx(0.75)
assert features.prior_close_trend_20 == pytest.approx(0.0)
```

Also assert `log_opening_dollar_volume == log1p(100_000 * ((11.5 + 10.0 + 10.2) / 3))`, exact `MODEL_FEATURE_NAMES` ordering, and explicit zero missing flags.

- [ ] **Step 2: Write failing causal-boundary and missing-context tests**

Add one test per boundary. In each causal test, build a baseline feature vector, add a current/future bar containing an extreme literal value, rebuild, and assert the complete dataclasses are equal. In the history thresholds, assert five prior openings produce the hand-calculated ratio while four produce `None` plus missing flag `1.0`; assert nineteen prior closes produce `None` plus the trend missing flag; assert absent V2 values produce `None` for both V2 features plus `v2_context_missing == 1.0`.

Use literal expected values, not helpers from production. Add rejection tests for `NO INVEST`, non-red candles, zero range, missing prior close, non-positive ATR, non-finite inputs, rank less than one, and rank greater than eligible count.

- [ ] **Step 3: Run tests to verify RED**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_signal_quality_features.py -q
```

Expected: collection fails because `trading_bot.signal_quality_features` does not exist.

- [ ] **Step 4: Implement the feature module**

Use an explicit frozen dataclass with these fields:

```python
@dataclass(frozen=True)
class SignalQualityFeatures:
    trading_date: str
    symbol: str
    opening_range_atr: float
    red_body_fraction: float
    close_location: float
    upper_wick_fraction: float
    lower_wick_fraction: float
    atr_price_fraction: float
    log_opening_dollar_volume: float
    relative_opening_volume_20: float | None
    v2_score: float | None
    v2_rank_percentile: float | None
    prior_close_trend_20: float | None
    relative_opening_volume_missing: float
    v2_context_missing: float
    prior_close_trend_20_missing: float
```

Set `MODEL_FEATURE_NAMES` to the eleven continuous fields followed by the three missing flags in the same order. `model_mapping()` returns exactly those names.

Normalize all dates with `date.fromisoformat`. Parse bar timestamps into New York trading dates. Filter both histories with `bar_date < trading_date`, sort oldest to newest, and take the newest 20 valid observations. Require one prior close for `atr_price_fraction`; require 20 for trend; require five for relative volume.

Define rank percentile as:

```python
(count - rank) / (count - 1) if count > 1 else 1.0
```

When an optional feature is missing, store `None` and set its indicator to `1.0`. Core invalidity raises `SignalQualityFeatureError`.

- [ ] **Step 5: Run tests to verify GREEN**

Repeat the Task 1 pytest command.

Expected: all feature tests pass.

- [ ] **Step 6: Commit**

```bash
git add trading_bot/signal_quality_features.py tests/test_signal_quality_features.py
git commit -m "feat: build causal signal quality features"
```

### Task 2: Build the historical training dataset

**Files:**
- Create: `trading_bot/signal_quality_dataset.py`
- Create: `tests/test_signal_quality_dataset.py`

**Interfaces:**
- Consumes: unfiltered scanner-master dictionaries, native opening history keyed by symbol, and daily history keyed by symbol.
- Produces:
  - `DATASET_SCHEMA_VERSION = "SIGNAL_QUALITY_DATASET_V1"`
  - `SignalQualityExample` frozen dataclass
  - `build_signal_quality_examples(*, master_rows, opening_history, daily_history) -> tuple[SignalQualityExample, ...]`
  - `find_covering_realized_master(*, start_date, end_date, research_dir="runtime/research") -> Path`
  - `write_signal_quality_dataset(*, examples, output_path) -> Path`
  - `load_signal_quality_dataset(path) -> tuple[SignalQualityExample, ...]`

`SignalQualityExample` fields are `trading_date`, `symbol`, `features`, `realized_return_pct`, and `outcome`.

- [ ] **Step 1: Write failing eligibility and join tests**

Use master rows containing valid `INVEST`, `NO INVEST`, incomplete, missing-return, and legacy Quick Flip columns. Assert only the valid current Manipulation rows survive:

```python
examples = build_signal_quality_examples(
    master_rows=rows,
    opening_history={"TEST": opening_history},
    daily_history={"TEST": daily_history},
)
assert [(row.trading_date, row.symbol) for row in examples] == [
    ("2026-08-14", "TEST"),
]
assert examples[0].realized_return_pct == pytest.approx(-2.5)
assert examples[0].outcome == "STOP"
assert examples[0].features.relative_opening_volume_20 == pytest.approx(2.0)
```

Assert legacy `quick_flip_*` values are ignored, `NOT_FILLED` with numeric zero is retained, malformed numeric labels are excluded, and output is sorted by date then symbol independent of input order.

- [ ] **Step 2: Write failing scanner-percentile, file-discovery, and round-trip tests**

For one date with V2 ranks 1, 2, and 3, assert percentiles `1.0`, `0.5`, and `0.0`. A permanent symbol with blank rank/score must carry the V2 missing flag.

Create several `scanner_realized_master_START_to_END.csv` fixtures. `find_covering_realized_master()` must require `file_start <= requested_start` and `file_end >= requested_end`, then choose the narrowest date span, breaking ties by latest end and path name. Raise `FileNotFoundError` if none covers the interval.

Round-trip one example through CSV and assert exact dates, symbol, feature mapping, label, outcome, and schema version. Reject missing columns, unknown schema versions, duplicate date/symbol keys, and non-finite numbers.

- [ ] **Step 3: Run tests to verify RED**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_signal_quality_dataset.py -q
```

Expected: collection fails because `trading_bot.signal_quality_dataset` does not exist.

- [ ] **Step 4: Implement deterministic joins and CSV**

Index opening bars by New York date and symbol without modifying source dictionaries. Compute the V2 eligible count from numeric V2 ranks on each master date. Reconstruct a new `Stock` for each eligible row, set only `signal`, `atr`, and `opening_bar`, and call `build_signal_quality_features()`.

Eligibility must be exactly:

```python
row["evaluation_status"] == "OK"
and row["manipulation_signal"] == "INVEST"
and row["post_opening_outcome_clean"] == "YES"
and finite_float(row["manipulation_return_pct"]) is not None
```

Catch `SignalQualityFeatureError` per row and exclude that row. Do not catch programmer errors globally.

CSV columns are schema version, date, symbol, outcome, realized return, then `MODEL_FEATURE_NAMES`. Represent optional missing values as blank cells and require their corresponding indicator fields.

- [ ] **Step 5: Run tests to verify GREEN**

Repeat the Task 2 command, then run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_signal_quality_features.py tests/test_signal_quality_dataset.py tests/test_scanner_master_dataset.py tests/test_scanner_performance_summary.py -q
```

Expected: all pass; legacy master readers remain tolerant.

- [ ] **Step 6: Commit**

```bash
git add trading_bot/signal_quality_dataset.py tests/test_signal_quality_dataset.py
git commit -m "feat: build signal quality research dataset"
```

### Task 3: Fit and serialize the robust expected-return model

**Files:**
- Create: `trading_bot/signal_quality_model.py`
- Create: `tests/test_signal_quality_model.py`

**Interfaces:**
- Consumes: ordered `SignalQualityExample` observations.
- Produces:
  - `MODEL_VERSION = "HUBER_RIDGE_EXPECTED_RETURN_V1"`
  - `HuberRidgeConfig(epsilon=1.35, l2_penalty=1.0, max_iterations=100, tolerance=1e-8)`
  - `SignalQualityModel` frozen dataclass
  - `SignalQualityPrediction` frozen dataclass
  - `SignalQualityModelError(ValueError)`
  - `fit_signal_quality_model(examples, *, config=HuberRidgeConfig()) -> SignalQualityModel`
  - `predict_signal_quality(model, features) -> SignalQualityPrediction`
  - `signal_quality_model_to_dict(model) -> dict`
  - `signal_quality_model_from_dict(payload) -> SignalQualityModel`
  - `write_signal_quality_model_atomic(model, output_path) -> Path`
  - `load_signal_quality_model(path) -> SignalQualityModel`

- [ ] **Step 1: Write failing standardization and fitting tests**

Build small literal `SignalQualityExample` sets without reusing model logic for expectations. Assert:

- constant columns receive standard deviation `1.0`;
- missing continuous values are imputed to their training means after missing flags are retained;
- a monotonic feature/return sample produces a positive coefficient and increasing predictions;
- increasing `l2_penalty` reduces the coefficient magnitude;
- one extreme return has less influence under Huber weighting than an explicit ordinary least-squares fixture;
- identical input produces byte-for-byte identical serialized model JSON.

Keep numerical assertions tolerant with `pytest.approx`; do not assert private iteration steps.

- [ ] **Step 2: Write failing prediction and validation tests**

Assert:

```python
prediction = predict_signal_quality(model, features)
assert 0.0 <= prediction.quality_score <= 100.0
assert prediction.quality_band in {"LOW", "MEDIUM", "HIGH", "VERY_HIGH"}
assert (
    prediction.intercept
    + sum(value for _, value in prediction.contributions)
) == pytest.approx(prediction.raw_unclipped_return_pct)
```

Use separate fixtures to prove first/99th percentile clipping, mid-rank percentile handling for ties, and all four band boundaries. Reject feature-schema mismatch, coefficient-length mismatch, non-finite numbers, invalid training dates, negative counts, invalid hyperparameters, singular/non-convergent fits, and model JSON with unknown or missing fields.

- [ ] **Step 3: Run tests to verify RED**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_signal_quality_model.py -q
```

Expected: collection fails because `trading_bot.signal_quality_model` does not exist.

- [ ] **Step 4: Implement standard-library Huber-ridge fitting**

Build the design matrix in exact `MODEL_FEATURE_NAMES` order. Calculate training means and population standard deviations from non-missing continuous values. Mean-impute optional missing continuous fields, standardize all continuous fields, and include missing flags as supplied.

Fit an unpenalized intercept plus penalized feature coefficients with deterministic iteratively reweighted least squares:

```python
coefficients = solve_weighted_ridge(
    x,
    y,
    weights=(1.0,) * len(y),
    l2_penalty=config.l2_penalty,
)
for iteration in range(config.max_iterations):
    residuals = y - predict(x, coefficients)
    robust_scale = max(1.4826 * median_absolute_deviation(residuals), 1e-12)
    cutoff = config.epsilon * robust_scale
    weights = tuple(
        1.0 if abs(residual) <= cutoff
        else cutoff / abs(residual)
        for residual in residuals
    )
    updated = solve_weighted_ridge(x, y, weights, config.l2_penalty)
    if max_abs_difference(updated, coefficients) <= config.tolerance:
        converged = True
        break
```

Use partial-pivot Gaussian elimination for the normal equations. Never penalize the intercept. Require at least one example and at least one nonconstant outcome. Fail on non-finite intermediates, pivots at or below `1e-12`, or failure to converge.

Store training metadata, standardizers, coefficients, label percentile bounds, sorted fitted predictions for calibration, hyperparameters, iteration count, and convergence state.

- [ ] **Step 5: Implement prediction and strict artifacts**

Prediction returns raw unclipped return, clipped return, score, band, intercept, ordered contributions, and a `clipped` boolean. Calculate empirical percentile with `bisect_left` and `bisect_right`, using the midpoint of the tied rank range.

Use sorted-key indented JSON plus a newline and `Path.with_suffix(path.suffix + ".tmp").replace(path)`. Deserialization validates exact model version, exact feature order, finite numbers, ISO dates, `training_start_date <= training_end_date`, positive observation/session counts, and calibration length equal to observation count.

- [ ] **Step 6: Run tests to verify GREEN**

Repeat the Task 3 command, then run Tasks 1–3 tests together.

Expected: all pass.

- [ ] **Step 7: Commit**

```bash
git add trading_bot/signal_quality_model.py tests/test_signal_quality_model.py
git commit -m "feat: fit robust signal quality model"
```

### Task 4: Add causal walk-forward evaluation and statistics

**Files:**
- Create: `trading_bot/signal_quality_walk_forward.py`
- Create: `tests/test_signal_quality_walk_forward.py`

**Interfaces:**
- Consumes: ordered or unordered `SignalQualityExample` observations.
- Produces:
  - `WalkForwardConfig(minimum_sessions=40, minimum_observations=250, maximum_sessions=252, bootstrap_samples=2000, bootstrap_seed=20260904)`
  - `SignalQualityWalkForwardObservation`
  - `SignalQualityWalkForwardResult`
  - `walk_forward_signal_quality(examples, *, config=WalkForwardConfig()) -> SignalQualityWalkForwardResult`
  - `build_signal_quality_summary(result, *, config=WalkForwardConfig()) -> dict`
  - `write_signal_quality_walk_forward_csv(result, output_path) -> Path`
  - `write_signal_quality_summary_json(summary, output_path) -> Path`

- [ ] **Step 1: Write failing chronological-fold tests**

Use a small config in fixtures, such as two minimum sessions and four observations. Assert the first scoreable date uses only earlier examples and records its exact training start/end dates and counts.

Create a copy with a later outcome changed from `-5.0` to `50.0`. Assert every earlier prediction, score, contribution, and model cutoff remains identical. Add a capped-window fixture proving a fourth prediction date uses only the newest three earlier dates when `maximum_sessions=3`.

Warmup rows must be emitted with `status="INSUFFICIENT_HISTORY"` and blank prediction fields rather than silently dropped.

- [ ] **Step 2: Write failing metric tests**

Use hand-derived scored observations to assert:

- quintile assignment includes scores 0 and 100;
- per-quintile mean, median, target, stop, and not-filled rates;
- Spearman correlation with tied ranks;
- top-quintile lift over all scored signals;
- daily equal weighting differs from signal weighting in an intentionally unbalanced fixture;
- monthly grouping uses `YYYY-MM`;
- date-level bootstrap is deterministic for the configured seed and returns ordered lower/upper bounds;
- empty and one-date samples return explicit unavailable metrics rather than NaN.

- [ ] **Step 3: Run tests to verify RED**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_signal_quality_walk_forward.py -q
```

Expected: collection fails because `trading_bot.signal_quality_walk_forward` does not exist.

- [ ] **Step 4: Implement walk-forward folds**

Sort examples by date and symbol, group by date, and for each prediction date select earlier groups only. Apply `maximum_sessions` after the strict earlier-date filter. Fit one model for the date and score every example in that date; one fit must be reused for all same-day examples.

After the final fold, fit `latest_model` on all eligible examples through the requested data end if the active configuration's history thresholds are met. Store it on the result for the backfill orchestrator.

- [ ] **Step 5: Implement metrics and report writers**

Compute metrics only from `status="SCORED"` observations. Use average ranks for Spearman ties. Define score quintiles as `min(5, int(score // 20) + 1)`, so scores from 0 through less than 20 are quintile 1 and score 100 is quintile 5. For daily comparison, average signal returns within each date first, then average dates.

Bootstrap whole dates with replacement using `random.Random(config.bootstrap_seed)`. For each resample, compute top-quintile daily mean minus all-signal daily mean. Store the 2.5th and 97.5th empirical percentiles.

CSV output is deterministic date/symbol order and contains contributions as canonical JSON. JSON writes use the same atomic temporary-file pattern.

- [ ] **Step 6: Run tests to verify GREEN**

Repeat Task 4 tests, then run Tasks 1–4 together.

Expected: all pass.

- [ ] **Step 7: Commit**

```bash
git add trading_bot/signal_quality_walk_forward.py tests/test_signal_quality_walk_forward.py
git commit -m "feat: add signal quality walk-forward validation"
```

### Task 5: Build the atomic live shadow scorer

**Files:**
- Create: `trading_bot/signal_quality_live_shadow.py`
- Create: `tests/test_signal_quality_live_shadow.py`

**Interfaces:**
- Consumes: live date, current `stocks`, scanner statistics/scanner, read-only Webull market data, and frozen model artifacts.
- Produces:
  - `find_latest_signal_quality_model_before(*, trading_date, models_dir) -> Path | None`
  - `build_live_signal_quality_payload(*, trading_date, stocks, scanner_statistics, scanner, opening_history, daily_history, model) -> dict`
  - `write_signal_quality_payload_atomic(*, payload, output_path) -> Path`
  - `write_live_signal_quality_snapshot(*, trading_date, stocks, scanner_statistics, scanner, market_data, research_dir="runtime/research/signal_quality", output_path=None) -> tuple[Path, dict]`

- [ ] **Step 1: Write failing model-discovery and status tests**

Create model files with cutoffs before, on, and after the live date. Assert only the newest strictly earlier cutoff is selected. Ignore malformed filenames; reject a selected malformed model payload during loading.

Assert `NO_INVEST_SIGNALS` writes an empty record without calling market data. Assert `NO_CAUSAL_MODEL` writes an empty record without calling market data. Assert invalid core features produce a per-symbol `INCOMPLETE_FEATURES` record while other valid symbols remain scored.

- [ ] **Step 2: Write failing live-feature and non-mutation tests**

Use a fake market-data object that records calls. For two `INVEST` symbols, assert exactly one batch `get_historical_opening_15min_bars` call and one batch `get_daily_history` call. Include current/future bars in both fake responses and assert they do not affect features.

Deep-copy stocks, previews, scanner statistics, and scanner state before the call. Assert all are equal afterward. Verify payload fields:

```python
assert payload["shadowOnly"] is True
assert payload["productionBehaviorChanged"] is False
assert payload["tradingDate"] == "2026-08-14"
assert payload["modelTrainingEndDate"] < payload["tradingDate"]
assert payload["records"][0]["status"] == "SCORED"
assert 0 <= payload["records"][0]["qualityScore"] <= 100
```

- [ ] **Step 3: Write failing atomic/idempotent tests**

Write the same date twice with different deterministic payloads. Assert one final valid JSON file exists, no `.tmp` remains, and the second complete payload replaces the first. A serialization failure must leave the existing destination unchanged.

- [ ] **Step 4: Run tests to verify RED**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_signal_quality_live_shadow.py -q
```

Expected: collection fails because `trading_bot.signal_quality_live_shadow` does not exist.

- [ ] **Step 5: Implement model lookup and payload assembly**

Model filenames are exactly `model_through_YYYY-MM-DD.json`. Compare parsed dates, never string prefixes. Build V2 ranks by calling the existing scanner's `rank_candidates(scanner_statistics or [])`; map candidate rank, score, and eligible count. Permanent symbols receive missing V2 context.

Filter current symbols to `stock.signal == "INVEST"` and dictionary opening bars. Sort symbols. Build all per-symbol records independently so one bad symbol does not hide valid scores.

- [ ] **Step 6: Implement bounded Webull reads and atomic output**

For nonempty signals with a causal model, request opening history from 60 calendar days before the trading date through the trading date and daily history with `count=60`, both in one batch for the comma-joined sorted symbols. Feature construction still filters every history bar to a strictly earlier date.

Default destination is `runtime/research/signal_quality/live/YYYY-MM-DD.json`. Expected availability statuses are payloads; malformed model files and Webull failures raise to the bot's outer isolation wrapper.

- [ ] **Step 7: Run tests to verify GREEN**

Repeat Task 5 tests, then run Tasks 1–5 together.

Expected: all pass.

- [ ] **Step 8: Commit**

```bash
git add trading_bot/signal_quality_live_shadow.py tests/test_signal_quality_live_shadow.py
git commit -m "feat: add live signal quality shadow"
```

### Task 6: Add offline backfill and isolated bot integration

**Files:**
- Create: `trading_bot/signal_quality_backfill.py`
- Create: `tests/test_signal_quality_backfill.py`
- Modify: `trading_bot/bot.py`
- Modify: `main.py`
- Create: `tests/test_signal_quality_bot.py`
- Modify: `tests/test_live_strategy_order.py`
- Modify: `tests/test_production_workflow.py`

**Interfaces:**
- Consumes: requested research dates, a covering realized master, Webull opening/daily history, and live in-memory state.
- Produces:
  - `SignalQualityBackfillResult`
  - `run_signal_quality_backfill(*, start_date, end_date, market_data, research_dir="runtime/research") -> SignalQualityBackfillResult`
  - `TradingBot.run_signal_quality_backfill(start_date_str, end_date_str) -> dict`
  - `TradingBot.write_signal_quality_live_shadow(date_str) -> tuple[Path, dict]`
  - `TradingBot._run_signal_quality_shadow_safely(date_str) -> None`
  - CLI mode `signal-quality-backfill START_DATE END_DATE`

- [ ] **Step 1: Write failing backfill orchestration tests**

Create a covering master CSV and fake Webull histories. Assert the orchestrator:

1. validates ISO dates and `start_date <= end_date`;
2. locates a covering master;
3. extracts only eligible signal symbols;
4. makes one batch opening-history request and one batch daily-history request;
5. writes dataset, walk-forward CSV, summary JSON, and latest model under the exact specified directories;
6. returns paths and row/scored/unscored counts;
7. never writes outside the supplied `research_dir`.

Use a short `WalkForwardConfig` injected into the orchestrator for tests. Missing covering master, missing latest model due to insufficient history, and Webull failures must raise explicit research errors without partial final artifacts.

- [ ] **Step 2: Write failing bot isolation tests**

In `tests/test_signal_quality_bot.py`, assert the safe wrapper calls the writer once and catches an injected exception with a warning containing `Signal Quality shadow failed`. Snapshot these attributes before and after both success and failure:

```python
(
    bot.stocks,
    bot.scanner_statistics,
    bot.scanner.maximum_affordable_price,
    stock.webull_preview,
)
```

Add a live-order test proving `_run_signal_quality_shadow_safely` runs after the existing risk shadow and after dashboard/Sheets events. Its fake must raise if any operational event occurs after Signal Quality.

- [ ] **Step 3: Write failing CLI tests**

Add tests that:

- `AVAILABLE_MODES` includes `signal-quality-backfill`;
- wrong argument count prints `Usage: python main.py signal-quality-backfill START_DATE END_DATE` and returns 2;
- invalid ISO dates or reversed range return 2;
- the valid command delegates exact strings and prints a local research summary;
- a fake bot whose Sheets and order methods raise still completes the valid Signal Quality command, proving that branch calls only the research delegate.

- [ ] **Step 4: Run tests to verify RED**

Run:

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest tests/test_signal_quality_backfill.py tests/test_signal_quality_bot.py tests/test_live_strategy_order.py tests/test_production_workflow.py -q
```

Expected: failures because orchestration, bot methods, and CLI mode do not exist.

- [ ] **Step 5: Implement the offline orchestrator**

The default artifact paths are:

```python
root = Path(research_dir) / "signal_quality"
dataset_path = root / "datasets" / f"signal_quality_{start}_to_{end}.csv"
walk_forward_path = root / "walk_forward" / f"signal_quality_walk_forward_{start}_to_{end}.csv"
summary_path = root / "walk_forward" / f"signal_quality_summary_{start}_to_{end}.json"
model_path = root / "models" / f"model_through_{end}.json"
```

Build every artifact in memory first. Write final files only after dataset construction, walk-forward scoring, summary creation, and latest-model availability all succeed. Write each file atomically.

- [ ] **Step 6: Implement thin bot methods and final live hook**

`run_signal_quality_backfill()` lazily imports the orchestrator and passes `self._get_webull_strategy_market_data()`. `write_signal_quality_live_shadow()` lazily imports `write_live_signal_quality_snapshot` and passes current stocks, scanner statistics, scanner, and market data.

The safe wrapper is:

```python
def _run_signal_quality_shadow_safely(self, date_str: str) -> None:
    try:
        path, payload = self.write_signal_quality_live_shadow(date_str)
        print(f"Signal Quality shadow: {payload['status']}")
        print(f"Signal Quality shadow file: {path}")
        print("Production behavior changed: NO")
    except Exception as error:
        print(
            "WARNING: Signal Quality shadow failed. "
            "Production behavior remains unchanged."
        )
        print(f"Signal Quality error: {error}")
```

Call it immediately after `_run_risk_adjusted_live_shadow_safely()` at the end of `run_live_tracker()`. Do not call it from scanner selection, strategy calculation, preview creation, Sheets writing, dashboard assembly, or any order workflow.

- [ ] **Step 7: Implement the CLI mode**

Add `signal-quality-backfill` to `AVAILABLE_MODES`. Validate both dates before calling the bot. Print artifact paths and counts, plus `SHADOW RESEARCH ONLY` and `NO PRODUCTION TRADING BEHAVIOR CHANGED`.

- [ ] **Step 8: Run tests to verify GREEN**

Repeat the Task 6 command, then run all Signal Quality tests and existing live/production workflow tests.

Expected: all pass.

- [ ] **Step 9: Commit**

```bash
git add trading_bot/signal_quality_backfill.py trading_bot/bot.py main.py tests/test_signal_quality_backfill.py tests/test_signal_quality_bot.py tests/test_live_strategy_order.py tests/test_production_workflow.py
git commit -m "feat: integrate signal quality shadow workflow"
```

### Task 7: Document operations and verify all safety boundaries

**Files:**
- Modify: `docs/operations.md`
- Modify: `tests/test_strategy_configuration.py` only if an explicit Signal Quality safety assertion is not already covered
- Verify: all changes since `c16a48d`

**Interfaces:**
- Consumes: completed Signal Quality subsystem.
- Produces: current operations guidance and final evidence that production behavior is unchanged.

- [ ] **Step 1: Update the operational note**

Add:

```markdown
## Signal Quality shadow

The Signal Quality Engine scores existing long-only Manipulation INVEST signals after the operational workflow. It predicts expected percentage return and writes local research artifacts under runtime/research/signal_quality. Scores are observation-only: they do not create or reject signals, change scanner ranks, resize previews, allocate capital, write Google Sheets, or submit orders.
```

Also document the backfill command and state that a frozen model's training cutoff must precede its scored date.

- [ ] **Step 2: Run focused Signal Quality verification**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest   tests/test_signal_quality_features.py   tests/test_signal_quality_dataset.py   tests/test_signal_quality_model.py   tests/test_signal_quality_walk_forward.py   tests/test_signal_quality_live_shadow.py   tests/test_signal_quality_backfill.py   tests/test_signal_quality_bot.py -q
```

Expected: all pass.

- [ ] **Step 3: Run production non-interference and safety verification**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest   tests/test_live_strategy_order.py   tests/test_production_workflow.py   tests/test_scanner.py   tests/test_webull_primary_scanner.py   tests/test_preview_one_share_cap.py   tests/test_strategy_configuration.py   tests/test_webull_approval.py   tests/test_webull_broker_risk_readiness.py   tests/test_webull_paper_lifecycle_readiness.py   tests/test_webull_protective_exit_readiness.py -q
```

Expected: all pass with the existing affordability, Top-3, preview-only, and real-order-disabled invariants.

- [ ] **Step 4: Run the complete suite**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest -q
```

Expected: zero failures.

- [ ] **Step 5: Inspect boundaries and protected files**

```bash
git diff --check
git diff --name-only c16a48d -- .env runtime logs
rg -n "SheetsClient|write_.*sheet|submit.*order|reserve.*order|REAL_ORDER_SUBMISSION_ENABLED\s*=\s*True" trading_bot/signal_quality_*.py
git status --short
git diff --stat c16a48d
```

Expected:

- no whitespace errors;
- no tracked changes under `.env`, `runtime/`, or `logs/`;
- no Sheets or order-boundary imports/calls in Signal Quality modules;
- no safety constant enabled;
- only intended source, tests, and operations documentation changed.

- [ ] **Step 6: Commit documentation**

```bash
git add docs/operations.md tests/test_strategy_configuration.py
git diff --cached --name-only
git commit -m "docs: document signal quality shadow"
```

Stage `tests/test_strategy_configuration.py` only if it changed.

- [ ] **Step 7: Run post-commit verification**

```bash
/Users/cameronrichardson/PycharmProjects/PythonProjects/bin/python -m pytest -q
git status --short
git log --oneline c16a48d..HEAD
```

Expected: the full suite passes, the worktree is clean, and the log contains only Signal Quality implementation commits.

Do not merge, push, restart the running production bot, generate live broker previews, write Google Sheets, or run the historical backfill against external Webull data without a separate explicit choice.
