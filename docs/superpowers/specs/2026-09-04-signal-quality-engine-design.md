# Manipulation Signal Quality Engine Design

**Date:** 2026-09-04

**Status:** Approved in conversation; pending user review of this written specification

## Objective

Build a long-only, shadow-only Signal Quality Engine for existing Manipulation `INVEST` signals. The engine predicts expected percentage return, converts that prediction into an auditable 0–100 quality score, and records the result without changing signal generation, scanner selection, preview sizing, capital allocation, Google Sheets, or broker behavior.

The first version is a research instrument. Any future use of its score to filter signals or size positions requires a separate design, validation gate, and explicit approval.

## Non-goals

- Do not create new signals or score `NO INVEST` observations.
- Do not change Manipulation mathematics, entries, targets, stops, or outcomes.
- Do not change the V2 scanner formula, top-three candidate limit, permanent symbols, affordability ceiling, or reliability rules.
- Do not write Signal Quality data to Google Sheets or the dashboard.
- Do not change preview quantities, committed allocations, paper orders, approvals, or live-order boundaries.
- Do not add short selling, options, leverage, or a second strategy.
- Do not train on the current or any future trading date.
- Do not add an external numerical or machine-learning runtime dependency in version 1.

## Existing system context

The repository already provides the required foundations:

- Manipulation produces immutable pre-trade geometry from the native Webull 09:30–09:45 New York opening candle and prior-only ATR.
- V2 scanner research provides causal scores and ranks for candidate symbols.
- Opening-history research provides prior opening volumes for relative-volume calculations.
- Webull daily history provides prior closes, volatility, and trend inputs.
- Scanner realized master data provides clean Manipulation outcomes and return labels.
- Existing live-shadow wrappers demonstrate nonfatal, observation-only integration and atomic local research output.

The current historical master files contain roughly 1,050 Manipulation signals with usable realized returns. This supports a regularized, interpretable model but does not justify an unrestricted black-box model.

## Architecture

The engine is divided into six focused components.

### Feature builder

`signal_quality_features.py` builds an immutable `SignalQualityFeatures` value from one existing Manipulation `INVEST` signal. It accepts the opening bar, ATR, prior opening bars, prior daily bars, and optional V2 scanner context. It never mutates a `Stock` object and never reads future bars.

### Dataset builder

`signal_quality_dataset.py` joins clean historical Manipulation outcomes with causal feature inputs. It produces deterministic rows ordered by trading date and symbol. Raw legacy scanner-master files remain unchanged.

### Model

`signal_quality_model.py` implements deterministic L2-regularized Huber regression using the Python standard library. It owns feature standardization, robust fitting, prediction clipping, empirical-percentile calibration, and factor-contribution reporting.

### Walk-forward evaluator

`signal_quality_walk_forward.py` fits only on earlier dates and scores each later date. It produces observation-level and daily-equal-weight validation reports plus frozen model artifacts.

### Live shadow writer

`signal_quality_live_shadow.py` loads the newest frozen model whose training cutoff precedes the live trading date, builds features for current Manipulation `INVEST` signals, and atomically writes one idempotent local session record.

For current features, it receives in-memory opening bars and scanner statistics from the bot, then makes at most two read-only batch Webull history requests for the current `INVEST` symbols: native opening-bar history for relative volume and daily history for prior-close trend. Both histories are filtered to dates strictly before the live date. These requests occur after the operational workflow, and failure produces an unscored local status without retrying inside the strategy path.

### Bot boundary

`TradingBot._run_signal_quality_shadow_safely()` runs after the existing live workflow and other operational writes. It catches every Signal Quality error, logs a warning, and returns without affecting the trading session. The wrapper passes read-only inputs and receives no object capable of submitting orders or writing Sheets.

## Causal data flow

For historical date `D`:

1. Select rows with `evaluation_status=OK`, `manipulation_signal=INVEST`, a clean post-opening outcome, and a numeric `manipulation_return_pct`.
2. Build every feature using the opening candle for `D` and data strictly earlier than `D`, except current opening-candle values known at 09:45.
3. Train using eligible observations whose date is strictly less than `D`.
4. Score all eligible `INVEST` observations on `D` with that frozen model.
5. Add the outcomes for `D` only to models for later dates.

For live date `D`, the engine loads an artifact with `training_end_date < D`. It never fits a model from incomplete current-day data and never reads intraday bars after 09:45 to create features.

## Feature schema

All continuous features are finite floats. Ratios with zero or invalid denominators are marked missing rather than silently replaced with zero. Missing-value indicators are explicit model inputs.

### Opening-candle geometry

- `opening_range_atr`: `(high - low) / atr_14`
- `red_body_fraction`: `(open - close) / (high - low)`
- `close_location`: `(close - low) / (high - low)`
- `upper_wick_fraction`: `(high - max(open, close)) / (high - low)`
- `lower_wick_fraction`: `(min(open, close) - low) / (high - low)`
- `atr_price_fraction`: `atr_14 / prior_close`

Only valid red Manipulation candles with positive range, ATR, and prices are eligible for scoring.

### Volume and liquidity

- `log_opening_dollar_volume`: `log1p(opening_volume * opening_typical_price)`
- `relative_opening_volume_20`: current opening volume divided by the mean of up to 20 valid opening volumes strictly before the current date

Relative opening volume requires at least five valid prior opening sessions. Otherwise the value is missing and `relative_opening_volume_missing=1`.

### Scanner context

- `v2_score`: the existing production V2 score when the symbol participated in the candidate scanner
- `v2_rank_percentile`: the symbol's causal percentile within that date's eligible V2 candidate ranks

Permanent production symbols can lack V2 candidate context. They remain scoreable with `v2_context_missing=1`; no scanner value is imputed as a real zero.

### Prior-close trend

- `prior_close_trend_20`: prior close divided by the mean of the latest 20 closes strictly before the current date, minus one

It requires 20 valid prior closes. Otherwise the value is missing and `prior_close_trend_20_missing=1`.

### Identity exclusion

Ticker symbols, calendar dates, and post-09:45 prices are not model features. Excluding symbol identity prevents the first model from memorizing ticker-specific outcomes in a modest sample.

## Outcome label

The target is `manipulation_return_pct` from the preserved realized-outcome evaluator.

- Target and stop outcomes retain their realized signed returns.
- A clean `NOT_FILLED` observation retains the evaluator's zero return.
- Rows with incomplete post-opening data or missing return labels are excluded from model training and evaluation.
- Each eligible signal receives one equal observation weight during fitting.
- Validation additionally aggregates signals into equal-weight daily returns so dates with many signals do not dominate performance reporting.

## Model specification

### Standardization

For each training fold, every continuous feature is standardized using that fold's mean and population standard deviation. Constant features receive a standard deviation of one. Missing continuous values are replaced by the training mean only after their missing-indicator feature is set, yielding a standardized value of zero.

The target remains in percentage-return units so predictions and factor contributions are directly interpretable.

### Robust regularized fit

The model minimizes Huber loss plus an L2 coefficient penalty. The intercept is not penalized. Version 1 uses fixed, versioned hyperparameters rather than selecting them on the full dataset:

- Huber transition parameter: `1.35` robust target-scale units
- L2 penalty: `1.0`
- Maximum iteratively reweighted least-squares iterations: `100`
- Convergence tolerance: `1e-8`

The implementation uses deterministic iteratively reweighted least squares and a pivoted linear-system solver. Singular, non-finite, or non-convergent fits fail closed with `MODEL_ERROR`; they never produce a score.

### Training window

- Minimum history: 40 distinct earlier trading sessions and 250 eligible signals
- Window: expanding history until 252 sessions are available, then the newest 252 earlier sessions
- One frozen model per prediction date in walk-forward evaluation
- Live scoring uses the latest stored model artifact with a cutoff earlier than the live date

### Prediction and calibration

Raw predicted returns are clipped to the training label's empirical first and ninety-ninth percentiles. The 0–100 score is the clipped prediction's empirical percentile among the training model's fitted predictions, using mid-ranks for ties.

Quality bands are:

- `LOW`: score below 25
- `MEDIUM`: score from 25 through less than 50
- `HIGH`: score from 50 through less than 75
- `VERY_HIGH`: score from 75 through 100

These bands are descriptive in version 1 and cannot block or resize a preview.

### Explainability

Each scored signal records the intercept and every feature contribution, calculated as the fitted coefficient multiplied by the standardized feature value. Contributions sum to the unclipped raw prediction within floating-point tolerance. The record also identifies whether clipping changed the displayed predicted return.

## Artifact formats

All artifacts live under `runtime/research/signal_quality/` and remain untracked.

### Dataset

`datasets/signal_quality_<start>_to_<end>.csv` contains one deterministic row per eligible signal, including raw features, missing flags, label, data cutoffs, and schema version.

### Frozen model

`models/model_through_<training-end-date>.json` contains:

- model and feature-schema versions
- training start and end dates
- training session and observation counts
- ordered feature names
- means and standard deviations
- intercept and coefficients
- label clipping bounds
- fitted-prediction calibration distribution
- hyperparameters and convergence diagnostics

Model writes are atomic. Loading validates every required field, exact feature order, finite number, version, and date boundary.

### Walk-forward observations

`walk_forward/signal_quality_walk_forward_<start>_to_<end>.csv` records date, symbol, prediction, score, band, realized return, outcome, factor contributions, training cutoff, and status.

### Validation summary

`walk_forward/signal_quality_summary_<start>_to_<end>.json` records:

- scored and unscored counts
- coverage by status
- mean and median return by score quintile
- target, stop, and not-filled rates by quintile
- Spearman rank correlation between score and realized return
- top-quintile mean-return lift over all scored signals
- equal-weight daily returns for all signals and the top quintile
- monthly performance
- deterministic bootstrap confidence intervals using a fixed seed and date-level resampling

### Live session

`live/YYYY-MM-DD.json` contains one record per current Manipulation `INVEST` symbol with prediction, score, band, raw features, missing flags, contributions, model cutoff, sample size, and status. Writing the same date replaces the file atomically rather than appending duplicates.

## Status and failure handling

The public scoring boundary returns records rather than raising for expected data limitations:

- `SCORED`
- `NO_INVEST_SIGNALS`
- `INCOMPLETE_FEATURES`
- `INSUFFICIENT_HISTORY`
- `NO_CAUSAL_MODEL`
- `MODEL_VERSION_MISMATCH`
- `MODEL_ERROR`

Malformed artifacts, non-finite values, causal-boundary violations, or numerical failures are rejected. The bot wrapper logs the reason and continues. Research CLI commands may exit nonzero for malformed inputs because they are explicit offline jobs.

## Command-line workflows

Add explicit research commands without changing the existing production default:

- `python main.py signal-quality-backfill START_DATE END_DATE` builds the feature dataset, chronological walk-forward results, validation summary, and latest frozen model.

The production workflow invokes only the nonfatal live-shadow writer. It does not automatically backfill missing history or retrain from current-day outcomes.

## Live integration order

The existing live workflow remains authoritative and completes first:

1. V2 scanner and affordability filtering
2. Manipulation calculation
3. Existing preview and operational workbook writes
4. Existing dashboard publication
5. Existing risk-adjusted shadow
6. Signal Quality live shadow

This order prevents Signal Quality latency or failure from delaying current operational output. The Signal Quality subsystem receives no Sheets client, preview client, approval queue, paper-order service, or live-order service.

## Validation requirements

### Unit tests

- Hand-calculated tests for every feature and missing-data rule
- Tests proving current-day and future bars are excluded
- Huber and L2 behavior on small literal datasets
- Deterministic model serialization and strict validation
- Prediction clipping, percentile calibration, bands, and contribution sums
- Minimum-history and numerical-failure statuses

### Walk-forward tests

- Every model cutoff is strictly earlier than its scored date
- Adding or changing future outcomes cannot change earlier scores
- Expanding and capped-window boundaries use the intended dates
- Daily aggregation weights each date equally
- Bootstrap output is deterministic for the fixed seed

### Integration tests

- Only Manipulation `INVEST` signals are passed to the engine
- Scoring does not mutate `Stock`, preview, scanner, or allocation state
- Missing models and malformed artifacts do not interrupt live tracking
- Repeated live writes for one date are idempotent and atomic
- No Signal Quality path calls Google Sheets or any order boundary
- Existing scanner, strategy, preview-safety, and full repository suites remain green

## Research interpretation and promotion boundary

Version 1 reports evidence; it does not declare the model production-ready. The primary diagnostic is out-of-sample top-quintile expected-return lift relative to all scored Manipulation signals. Supporting diagnostics are rank correlation, quintile ordering, monthly stability, coverage, and date-bootstrap confidence intervals.

No score threshold is promoted into live filtering or sizing in this project. A later proposal must use the accumulated out-of-sample shadow record, define minimum evidence across at least 60 scored sessions, assess turnover and concentration, and receive explicit approval before changing any trading behavior.

## Operational safeguards

- Manipulation remains the sole active long-only strategy.
- `REAL_ORDER_SUBMISSION_ENABLED` remains false.
- Google Sheets remains reporting-only and receives no Signal Quality writes in version 1.
- Webull remains the market-data and preview provider.
- Signal Quality artifacts are local research data and never an order source.
- The running production bot is not restarted or modified during isolated development.
