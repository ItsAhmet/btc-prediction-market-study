# btc-prediction-market-study

A research study testing whether short-horizon (5-minute) Bitcoin price
direction can be predicted well enough to beat the prices a prediction
market would offer, after costs. Public historical data only; no trading
or live capital involved.

## Motivation

Short-horizon crypto prediction markets — 5-minute Bitcoin up/down
contracts — have drawn attention, with claims circulating that automated
strategies generate consistent profits. This project tests the
underlying premise: is there a predictable, tradeable edge, or is the
apparent profitability something else — momentum that's already priced
in, market-making rather than prediction, or selection bias in which
results get publicized? The goal was a truthful answer from public data,
not a flattering one.

## The question

> *Does Bitcoin's price exhibit short-horizon momentum strong enough to
> profit from on a prediction market — when the market's contract prices
> already reflect the same information you would use to bet?*

## The answer

**No.** Under the rigorous test the project ran — `validation_WR >
training_implied × (1 + cost_rate)`, with Bonferroni correction across
160 candidate (decision_minute × threshold × source × strategy) cells
and a feed-divergence penalty — **0 cells clear the cost bar.** The
momentum is real in raw correlation, and even strengthened ~3 percentage
points from 2014–2022 to 2022–2024, but it is already priced in by an
efficient market; after costs and multiple-testing correction, no signal
clears break-even.

A rigorous "no" was the goal. The project was designed to produce a
truthful answer cheaply rather than a flattering one expensively. The
honest negative is the deliverable.

## Why this result is trustworthy

The first run of the Phase 2 sweep produced 99% training win rates and
apparent $232k profit at high thresholds. The numbers were mathematically
correct — independent computation matched the backtester row-for-row;
no leak. But the engine settled every trade with a 1:1 payout (win →
+$1, loss → −$1), which is equivalent to buying every share at $0.50
regardless of the actual market price. **In an efficient prediction
market, a contract that wins 99% of the time prices near $0.99, where
a win pays ~$0.01 and a loss costs $1 — netting zero before costs.**

The discipline that caught this:

> *"Treat a too-good backtest as a bug. First hypothesis is a data leak
> or a costing error. Investigate before celebrating."*

The framework was then reframed from *"does the strategy make money
under 1:1 payout?"* to *"is the strategy's validation win rate
significantly higher than the training-implied probability of the same
signal bucket, by enough to clear the variable-payout cost bar?"* Under
that reframed test, with proper multiple-testing correction, no cell
clears. The apparent edge dissolves under realistic prediction-market
economics — exactly as the original brief predicted as the base case.

This self-correction — catching a false-positive trap before shipping
it as a result — is the most important thing the project does.

## Methodology

The substance of the project is the test design, not the conclusion.

### Structurally-enforced lookahead barrier

Strategies receive a `VisibleData` object. By dataclass definition, that
object has no `close_price` field — the post-decision price is
unreachable through this API at the type level, not merely by
convention. The shuffle test in the Gate 1 validation suite verifies
this empirically: shuffling outcome labels produces statistically
indistinguishable win rates, exactly the signature of a true no-leak
implementation.

### Two cost models, bracketing reality in opposite directions

- **Model A (formula):** conservative on fees (3.5% peak), modest on
  spread (1¢). Always available; no external data required.
- **Model B (calibrated):** real fee curve from a 500-market Polymarket
  sample (`rate=0.07, exponent=1`); spread inflated 5× from the snapshot
  tick to estimate the active-window value pessimistically.

The "trust the more pessimistic" rule applies per strategy and per cell.

### Time-ordered train / validation / locked-test split

- **Training:** 2014-01-01 → 2022-04-01 (~60% of windows on the primary
  source).
- **Validation:** 2022-04-01 → 2024-06-01 (~20%). Dominated by the
  2022 bear market — a real regime stress test.
- **Test:** 2024-06-01 onward. **Locked.** Read only once, in Task 2.4,
  via a `load_locked_test_set(source, *, unlock_test_set=True)` loader
  that requires keyword-only opt-in and prints a multi-line warning on
  every access. The test split was never opened: the validation-period
  result was negative, so unlocking the test split would only have added
  multiple-testing problems without changing the verdict.

### Bonferroni-corrected multi-cell test

The (C) framework tests 160 candidate cells (4 decision minutes × 10
thresholds × 2 sources × 2 strategies). A per-cell 95% Wilson CI gives
a ~50% chance of at least one false positive under the null. The
binding Gate 2 criterion uses a Bonferroni-corrected per-cell alpha of
`0.05 / 160 ≈ 0.000313` (one-sided, `z ≈ 3.40`).

### Gate system

Discrete pass/fail checkpoints, with a tag at each gate:

- **Gate 1 (`gate-1-passed`):** the backtester itself is correct. Verified
  by a five-test pytest suite (13 parametrised IDs across both sources):
  AlwaysUp known-answer, deterministic cost-drag pin, zero-cost random
  Wilson CI, cost monotonicity, and the shuffle-test lookahead trip-wire.
- **Gate 2 (`gate-2-not-cleared`):** the question. Tag records the
  honest negative.

## Reusable toolkit

What survives independent of the verdict:

- **Data pipeline.** Public-read-only fetchers for Kraken (OHLCVT via
  Google Drive) and Bitstamp (1-min via a maintained GitHub mirror).
  Each fetcher is scope-locked at the code level: no auth, no orders,
  no account creation. Re-runnable; cached. Both sources' schemas were
  verified against live bytes before any parser code was written.
- **Cleaning + gap detection.** Per-source detectors (Bitstamp: zero-
  volume runs; Kraken: missing minutes) write into a unified gaps file
  schema so window construction is source-agnostic.
- **Window reconstruction.** 5-minute (and 15-minute, in exploration)
  windows anchored to real clock boundaries, with any window
  overlapping any gap entry excluded.
- **Backtester engine.** A typed `Strategy` Protocol whose `decide()`
  method takes only a `VisibleData`. Vectorised runner; ledger schema;
  zero-cost and two real cost models.
- **Metrics & reporting.** Win rate side-by-side with break-even-after-
  costs (computed from realised costs, not assumed); Wilson 95% CIs on
  everything; equity curve PNGs.
- **Validation suite.** The five Gate 1 tests above. `pytest tests/`
  reproduces all pinned values to the cent and proves the lookahead
  barrier is intact.
- **Locked-test loader.** Discipline at the code level — the test split
  cannot be read without keyword-only opt-in and a loud warning every
  time.
- **Documentation.** Verification reports for each external source, an
  eight-section Phase 2 plan capturing every inherited caveat, the
  deterministic known-answer pins, and the close-out summary.

## Secondary observations

These are not Gate 2 evidence but are documented as honest research
findings:

- **Train → validation drift.** The conditional probability
  `P(outcome='up' | move > th)` rose by approximately +3.2 percentage
  points on Bitstamp and +3.4 pp on Kraken from training (2014–2022)
  to validation (2022–2024), averaged across the threshold grid. 5-minute
  momentum strengthened over those 2 years. Not enough to clear the
  variable-payout cost bar, but worth recording.
- **15-minute microstructure decay.** At matched fractional decision
  positions (5-min `dm∈{1,2,3,4}` ↔ 15-min `dm∈{3,6,9,12}`), 15-minute
  win rates are 1–2 pp *weaker* at the informative dm-fractions. The
  5-min momentum effect is partly driven by short-horizon micro-
  structure that decays at the longer horizon — a real autocorrelation-
  structure observation, even though it doesn't open an alternative
  trading thread.

## Repository layout

```
btc-predictor/
  data/
    raw/        # downloaded files (gitignored)
    clean/      # cleaned parquets (gitignored)
    windows/    # reconstructed window tables (gitignored)
  src/
    data_pipeline/   download.py, clean.py, windows.py, polymarket.py
    backtest/        engine.py, costs.py, report.py, split.py
    strategies/      baselines.py, momentum.py, experiments.py
    exploration/     sweep_15.py (15-min diagnostic)
  tests/
    test_backtester_validation.py
  docs/
    project_outcome.md          ← read this first
    phase_2_plan.md             ← inherited caveats; the "why we believe the result"
    task_1.1_verification.md    ← Kraken + Bitstamp schemas, verified live
    task_1.3_verification.md    ← Polymarket schemas, verified live
    known_answers.md            ← deterministic regression pins
  config.yaml
  requirements.txt
  .python-version
```

## How to reproduce

This project pins exact versions for reproducibility; running on the
same inputs reproduces all numbers to the cent (the Gate 1 known-answer
test verifies this).

### Prerequisites

- Python 3.12 (pinned in `.python-version`).
- [`uv`](https://docs.astral.sh/uv/) for Python install + venv.
- macOS users: `libomp` for `xgboost` (`brew install libomp`). On Linux,
  `libgomp` is often present; install it via your package manager if
  `xgboost` fails to import.

### Setup

```sh
# one-time per machine
curl -LsSf https://astral.sh/uv/install.sh | sh
# (macOS only) brew install libomp

# per clone
uv python install 3.12
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

### Reproduce the pipeline end-to-end

```sh
# Fetch raw OHLCV (~150 MB Bitstamp + a multi-GB Kraken Google Drive bundle).
# Re-runnable; skips files that already exist unless --force.
.venv/bin/python -m src.data_pipeline.download

# Polymarket calibration sample for Model B (500 markets, ~30s).
.venv/bin/python -m src.data_pipeline.polymarket

# Clean, detect gaps, write cleaned parquets.
.venv/bin/python -m src.data_pipeline.clean

# Reconstruct 5-minute windows.
.venv/bin/python -m src.data_pipeline.windows

# Run the Gate 1 validation suite — should be 13/13 PASSED in ~90s.
.venv/bin/python -m pytest tests/test_backtester_validation.py -v

# Time-ordered split report (does not unlock the test set).
.venv/bin/python -m src.backtest.split --report

# Phase 2 sweep + (C) framework analysis.
.venv/bin/python -m src.strategies.experiments

# Optional: 15-minute exploratory diagnostic.
.venv/bin/python -m src.exploration.sweep_15
```

The Gate 1 suite must pass before any Phase 2 result is trustworthy.
The (C) framework analysis reproduces the Gate 2 verdict.

## License

MIT. See [LICENSE](LICENSE).

## What this project is — and isn't

- It is a personal research project applying careful methodology
  (typed lookahead barrier, pre-registered cost bar, Bonferroni-corrected
  multi-cell testing, gated pass/fail checkpoints) to a question whose
  honest answer was always more likely to be "no".
- It is not an investment recommendation, a trading system, or a claim
  about future market behavior. The result documents what the public
  historical data showed.
- It is not actively maintained. The toolkit (data pipeline,
  backtester, cost models, validation suite) is reusable for related
  questions on related data; the verdict on this specific question is
  final.
