# Project outcome — BTC short-horizon momentum feasibility study

**Concluded:** 2026-05-28  ·  **Verdict:** No tradeable directional edge.  ·  **Tag:** `gate-2-not-cleared`

This document is the durable record of what was asked, what was answered, how
the answer was reached, and what survives as reusable. It is the close-out;
no further work is scheduled on this project.

---

## The central question

> *Can a computer program predict whether Bitcoin's price will be higher or
> lower five minutes from now — often enough, and by a wide enough margin,
> to overcome trading costs on a real prediction market like Polymarket's
> "BTC Up or Down" 5-minute series?*

From the project brief. The hypothesis under test, more specifically:

> *When Bitcoin's price has already moved by a certain amount partway
> through a five-minute window, it tends to keep going in that same
> direction — often enough, and by a wide enough margin, to make money
> after the platform's spread and fees are subtracted.*

## The answer

**No.** Under the rigorous test we agreed on (the (C) framework in
`docs/phase_2_plan.md §7`), with Bonferroni correction for multiple
hypotheses and the §4 Chainlink feed-divergence penalty applied:

**0 of 160 tested (source × strategy × decision_minute × threshold) cells
clear Gate 2.** Neither Momentum nor its mean-reversion mirror; neither on
Bitstamp nor on Kraken.

The roadmap predicted this base case ahead of time:

> *"The most probable outcome is failing the Phase 2 or Phase 3 gate — the
> momentum edge washing out once fees are subtracted. The roadmap is built
> so that this is a cheap, fast, informative result."*

That is the outcome realised. Per the roadmap, this is **a successful
project result, not a failure** — we have a truthful answer for days of
work, no live capital at risk, and a reusable research toolkit.

## Why the answer is what it is — the load-bearing argument

BTC's 5-minute momentum **exists in raw correlation** — the conditional
probability `P(outcome='up' | move > threshold)` rises monotonically with
both observation time and threshold size, reaching 99%+ at high
thresholds and late decision minutes. *That fact is real and reproduces
exactly on independent verification.*

But on a real prediction market that prices contracts at the implied
probability, an efficient market gives:

> `E[net per trade] = WR · stake · (1−p)/p − (1−WR) · stake − cost`
> If `p = WR` (market prices the true probability), this collapses to
> `E[net] = −cost`.

A strategy that predicts the conditional probability **exactly** earns
exactly the negative cost drag. To clear the variable-payout break-even
`WR > implied × (1 + cost_rate)`, the strategy must predict **more
accurately than the conditional probability the market would have priced
in**. Our Momentum signal is, by construction, a direct estimator of the
conditional probability — it has no informational advantage over an
efficient market pricing that same conditional.

The (C) test we ran asks: did the conditional probability drift between
training (2014–Apr 2022) and validation (Apr 2022–Jun 2024), enough to
clear the cost bar? The drift IS positive (+3 pp average) — momentum got
stronger over the past 2 years — but not nearly enough.

## How the answer was reached

Twelve tasks across two phases, every commit gated on a discrete check.

| Commit | Task | What it landed |
|---|---|---|
| `5110747` | Task 0 + 0.5 | Project setup, pinned deps, full config.yaml schema |
| `6c24ad6` | — | Python 3.12 via uv, libomp dep |
| `0d6cadd` | Task 1.1 | Bitstamp (primary) + Kraken (cross-check) raw data, schemas verified live |
| `0f197d0` | Task 1.2 | Cleaning + per-source gap detection (Bitstamp: zero-vol runs; Kraken: missing minutes); unified gaps schema |
| `adb74f5` | Task 1.4 | 5-min window reconstruction + `visible_data()` lookahead barrier |
| `d048e89` | Task 1.3 | Polymarket calibration sample (500 markets); Chainlink + tie-convention caveats added to plan |
| `af4d05e` | Task 1.5 | Backtester engine, typed Strategy Protocol, ledger schema |
| `23ad75f` | Task 1.6 | Cost models A (formula) and B (calibrated from Polymarket) |
| `e6a0840` | Task 1.7 | Metrics & reporting; break-even-after-costs as the headline |
| `9adf31d` | Task 1.8 | Gate 1 validation suite — 13/13 pass on both sources [tag: `gate-1-passed`] |
| `a08fdb8` | Task 2.1 | Time-ordered split with locked-box test loader |
| `7cb6e60` | Task 2.2 | Momentum + mean-reversion mirror, parameters from config |
| `4ba3a36` | Task 2.3 (C-reframed) | (C) framework: 0/160 cells clear Gate 2 [tag: `gate-2-not-cleared`] |
| `5a729b7` | Exploration | 15-min diagnostic — exploratory, not Gate evidence |

The locked test set is **untouched.** Phase 2.4 — the single test-period
run — does not execute. There is no signal worth validating.

## The 1:1-payout trap — the moment the discipline paid off

The first Task 2.3 run, before the (C) reframing, produced 93–99% training
win rates and apparent $200k+ profits at high (decision_minute, threshold)
cells. The numbers were mathematically correct — independent computation
directly from `windows.parquet` matched the engine row-for-row. No leak.

But the engine's settlement convention was `+$1 win / −$1 loss` — a
1:1 fair-coin payout, equivalent to buying every share at p=0.50.
That convention was flagged in Task 1.5's commit as a Phase-1 placeholder.
**It became silently load-bearing when Phase 2 produced non-50% win rates.**

Section 0.4's standing rule —

> *"Treat a too-good result as a bug. If any backtest looks strongly
> profitable, the FIRST assumption is a data leak or a costing error.
> Investigate before celebrating. Report it to the human rather than
> proceeding."*

— was the trip-wire. The diagnosis was that a 99% WR strategy on a real
prediction market would buy shares at p≈0.99, where wins pay ~1¢ and
losses cost $1 — net effect zero before costs, negative after.

The reframing from "net P&L under 1:1" to "WR vs training-implied
probability under variable-payout settlement" caught the false positive
before it became "Gate 2 cleared with $232k profit." Without the
discipline of Section 0.4, the project would have shipped a wrong answer.

## Secondary observations worth preserving

These aren't Gate-2 evidence, but they're durable findings that could
seed future work in adjacent areas.

### Train→validation drift: BTC 5-min momentum has strengthened

Mean WR drift validation_WR − training_WR across the threshold grid:

| Source | Mean Δ across all dm/th | At dm=1 | At dm=4 |
|---|---|---|---|
| Bitstamp | +3.23 pp | +4.40 pp | +2.56 pp |
| Kraken | +3.37 pp | +5.06 pp | +1.99 pp |

The conditional probability has risen ~3 percentage points from 2014–2022
to 2022–2024. Possible causes (out of scope here): more algorithmic flow,
post-FTX retail mix shift, regime-specific volatility structure. The drift
is real but not large enough to clear the variable-payout cost bar.

### 15-min horizon: microstructure decays, doesn't help

Raw conditional WR at 15-min, matched to 5-min at the same fractional
decision position:

| dm-fraction | Mean Δpp (15-min − 5-min) |
|---|---|
| 1/5 (5min dm=1 / 15min dm=3) | −1.6 |
| 2/5 | −1.8 |
| 3/5 | −1.0 |
| 4/5 | +0.0 |

15-min momentum is WEAKER than 5-min momentum at the dm-fractions most
informative for a real strategy. The 5-min signal is partly driven by
short-horizon microstructure that decays by 15 min. A longer horizon
does not open an obvious second thread; the underlying autocorrelation
structure of BTC at these scales is short-lived.

(Polymarket does run `btc-up-or-down-15m`, so the venue exists. (C) cannot
be applied at 15-min without first fetching a 15-min Polymarket
calibration sample — out of scope for this close-out.)

### Polymarket vs our backtest — two structural gaps documented in `phase_2_plan.md`

- **§3a:** Polymarket resolves `close >= open → Up` (ties to Up); our windows
  use strict `close > open` (ties to "down"). The bias shifts the source
  baseline up-rate from 49.76% / 48.80% → 50.50% / 50.42% if reframed for
  Polymarket payouts.
- **§4:** Polymarket pays on Chainlink BTC/USD; our windows compute outcomes
  on Bitstamp/Kraken. Different feeds diverge on close-call windows. Even
  a real edge over training-implied erodes by `2 × feed_disagreement_rate`;
  4/500 middle-priced markets in our Task 1.3 sample is a lower bound.

## Durable deliverables

What remains in the repo, useful for any future work on related questions:

### Code

- **`src/data_pipeline/`** — download (Bitstamp + Kraken, scope-locked, polite,
  cached, re-runnable), clean (per-source gap detection + unified gaps schema),
  windows (5-min reconstruction + the `visible_data()` lookahead barrier),
  Polymarket fetcher (read-only Gamma API client).
- **`src/backtest/`** — engine with typed Strategy Protocol, two cost models
  (Model A formula, Model B calibrated to Polymarket), metrics+reporting with
  Wilson 95% CI and break-even-after-costs as the headline, locked-box test
  split loader requiring explicit keyword-only unlock.
- **`src/strategies/`** — baselines (AlwaysUp, AlwaysDown, RandomBet) and
  the momentum + mean-reversion mirror with parameters from config.
- **`src/exploration/sweep_15.py`** — 15-min diagnostic harness.
- **`tests/test_backtester_validation.py`** — Gate 1 validation suite: 5 tests,
  13 parametrised test IDs across both sources, including the key shuffle-test
  lookahead trip-wire. All 13 pass and reproduce the pinned values in
  `docs/known_answers.md` exactly.

### Documentation

- `docs/task_1.1_verification.md` — Kraken + Bitstamp source verification.
- `docs/task_1.3_verification.md` — Polymarket schema + fee model + venue.
- `docs/known_answers.md` — pinned deterministic outputs (cost drag,
  net P&L, win counts) for regression testing.
- `docs/phase_2_plan.md` — eight numbered sections of inherited caveats and
  the Gate-2 verdict.
- `docs/project_outcome.md` (this file).

### Reusable patterns

- **Scope-locked external integrations** — `download.py` for Kraken/Bitstamp,
  `polymarket.py` for Polymarket — each documented as read-only-public-GETs,
  no auth, no orders. Pattern transferable to any future external-data work.
- **Two-cost-model "trust the pessimistic" rule** — bracketing real costs
  with a conservative formula and a data-calibrated model, taking the
  worse number as binding.
- **Structural lookahead barrier** — `VisibleData` has no `close_price`
  field at all. Type-level enforcement, not convention. The shuffle test
  in Phase 1.8 verifies the structural separation empirically.
- **Time-ordered split with keyword-only test-set unlock** — `load_locked_test_set(source, *, unlock_test_set=True)` with a loud
  stderr warning every time it's called. Test set untouched at close-out.
- **Section 0.4 discipline as project policy** — "Treat any too-good result
  as a bug, not a triumph" caught the 1:1-payout trap. This is the single
  most important principle the project used.

## What would change a future revisit

If a future project revisits short-horizon BTC prediction:

1. **Use empirical Polymarket prices, not the efficient-market proxy.** The
   (C) test we ran asks "is val_WR > training-implied WR" — a drift test.
   The richer question is "is the strategy's WR > Polymarket's actual
   implied price at decision-minute K". That requires per-window matched
   Polymarket data, which exists only from ~2025 onward for the
   `btc-up-or-down-5m` series. Build the matched dataset first.
2. **The variable-payout engine refactor (option A from the close-out
   discussion).** No longer urgent — (C) confirmed no edge — but if a real
   edge ever appears in a richer prediction model, the engine needs to
   settle at the entry price, not the 1:1 placeholder.
3. **Investigate the train→val drift.** A +3 pp shift over 2 years is
   substantial. Is BTC's microstructure changing in a structural way?
   That's a research thread of its own, separate from "can we trade it."
4. **The 15-min thread is closed.** Microstructure decays at the longer
   horizon; the signal is weaker, not stronger. Not worth pursuing.

## Final repo state

```
$ git log --oneline
5a729b7 Exploration: 15-min momentum diagnostic (NOT Gate-2 evidence)
4ba3a36 Task 2.3 (C-reframed): Gate-2-not-cleared verdict      [tag: gate-2-not-cleared]
7cb6e60 Task 2.2: define momentum signal + mean-reversion mirror
a08fdb8 Task 2.1: time-ordered split + locked-box test loader
9adf31d Task 1.8: Gate 1 validation suite — 13/13 pass         [tag: gate-1-passed]
e6a0840 Task 1.7: metrics & reporting
23ad75f Task 1.6: cost models A (formula) and B (calibrated)
d048e89 Task 1.3: Polymarket calibration sample fetcher
af4d05e Task 1.5: backtester engine
adb74f5 Task 1.4: 5-min windows + visible_data lookahead barrier
0f197d0 Task 1.2: clean & validate Bitstamp/Kraken
0d6cadd Task 1.1: download raw BTC OHLCV
6c24ad6 Pin Python 3.12 via uv
5110747 Task 0 + 0.5: project setup
```

Phase 1.8 validation suite: 13/13 pass on both sources, all known-answer
pins reproduce. Test split: untouched, locked, never read.

The project is complete on the research question. The toolkit is the
durable deliverable.
