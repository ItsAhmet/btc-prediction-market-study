# btc-prediction-market-study

A two-week investigation into whether a popular Polymarket trader's
strategy could be replicated. The honest answer turned out to be no —
supported four different ways.

## The story

It started with screenshots. A Polymarket trader called JetFadil
appeared to be making thousands of dollars a day on 5-minute Bitcoin
up-or-down markets. The mechanic looked simple: bet "up" or "down" on
whether BTC closes higher or lower in five minutes. The P&L curves
looked real. The screenshots circulated widely. The obvious question:
is this something a careful person could replicate?

Before risking any money, I wanted a rigorous answer. So I built one.

Over the next two weeks I built a quantitative backtesting framework
from scratch, tested it against twelve years of BTC price data,
reviewed the most popular publicly available competing implementations,
analyzed the proposed alternative explanation (latency arbitrage rather
than directional prediction), and ran an 8-hour live measurement of the
proposed mechanism. Each of the four lines of evidence pointed the same
direction.

<p align="center">
  <img src="assets/01_latency_observation_headline.png"
       alt="Histograms of Polymarket order-book lag, baseline vs triggered by Coinbase BTC moves, showing heavy overlap with triggered median lower than baseline (ratio 0.59 — the proposed stale-order-book mechanism not visible at home-connection scale)." />
</p>

*Eight-hour live observation, June 1st 2026. Polymarket's order book
lag relative to Coinbase BTC spot, split by whether BTC was actually
moving (triggered) vs flat (baseline). The proposed stale-order-book
mechanism — Polymarket prices going stale during real BTC moves —
would show triggered lag much larger than baseline. The opposite
happened: ratio 0.59. The mechanism isn't visible at the scale a home
connection can observe.*

## The verdict

No replicable directional edge exists on this market for someone
trading from a home connection. The momentum signal is real but
already priced in. The latency-arbitrage alternative requires
sub-millisecond infrastructure that home internet can't match. The
full evidence — four independent confirmations — is below, but the
short version is: this project succeeded at exactly what it was
designed to do, which was to deliver a truthful answer cheaply rather
than an expensive lesson learned by losing money.

## Headline

The honest answer is **no profitable edge is accessible from a home
connection on this market**, supported by four independent
confirmations:

### Confirmation 1 — backtest verdict (binding)

Under the (C)-framework test the project ran —
`validation_WR > training_implied_probability × (1 + cost_rate)` with
Bonferroni correction across 160 candidate (decision_minute ×
threshold × source × strategy) cells and a Chainlink feed-divergence
penalty — **0 of 160 cells clear the cost bar.**

The momentum signal is real in raw correlation (and even strengthened
~3 percentage points from 2014–2022 to 2022–2024 in training), but it
is already priced in by an efficient market; after costs and
multiple-testing correction, no signal clears break-even on the
validation period. The locked test split was never opened — a negative
result on validation does not earn a test-set look.

<p align="center">
  <img src="assets/02_phase2_gate2_verdict.png"
       alt="Heatmap of Bitstamp Momentum edge over break-even, across decision minutes 1–4 and thresholds 0.05% to 1.80%. Cells colored by edge in percentage points (red = positive, blue = negative). Zero cells have a navy frame indicating they cleared the Bonferroni-corrected Wilson CI test. Every cell shows a negative edge." />
</p>

*Bitstamp Momentum sweep, the binding Gate-2 verdict figure. Each cell
shows the strategy's validation win rate minus the break-even win rate
under Model B (calibrated cost model) with the Chainlink penalty
applied. Cells that statistically cleared the cost bar would be framed
in navy — **there are no navy frames in this figure, or in any of the
other three matching figures** (`results/sweeps/charts/`) for the other
strategy × source combinations. The numerical edge values range from
−5.8 pp to −0.5 pp; not a single cell out of 160 across the full
(strategy × source × cost-model) matrix passes the corrected test.*

### Confirmation 2 — independent review of publicly available competing implementations

The most popular publicly available implementation in this space (an
open-source bot at 249 stars at time of review) exhibits exactly the
failure modes our framework was designed to catch:

- it tracks BTC spot price instead of Polymarket share prices,
  ignoring variable-payout economics;
- it models no fees, spread, or slippage;
- it has no historical backtest, only forward paper-trading;
- it benchmarks "win rate" against 50% rather than against the
  market's implied probability at time of bet.

A contributor empirically tested one of the bot's three core signals on
**4,678 samples** and reported a **35.3% win rate**, in a public issue
thread, with the contributor's own conclusion that the signal is "not
usable." This is independent corroboration that strategies built
without the cost-bar and implied-probability discipline this project
applies do not produce a profitable edge on this market.

### Confirmation 3 — third-party microstructure analysis

A separate analysis of the market microstructure on Polymarket's
short-window BTC contracts concluded that the visible profitable
trading pattern on this market is best explained as **latency
arbitrage**, not directional prediction — specifically, exploiting the
brief lag between live spot-exchange prices and slower-updating
Polymarket order books. That analysis explicitly identified the
infrastructure requirement: **sub-millisecond colocation, or a
Dublin/London VPS at 1–5 ms round-trip to Polymarket's London servers.**

This positions any profitable activity on this market as a structural
infrastructure edge rather than a strategic forecasting edge — visible
to participants with the right network position, not to a researcher
or trader operating from a home connection at typical
North-American latencies.

### Confirmation 4 — live 8-hour observation (rules out home-connection access to the latency mechanism)

The third-party microstructure analysis says the mechanism is real but
requires sub-millisecond network access. This project tested the
contrapositive: if a home connection sits a long round-trip away from
both feeds, does the lag mechanism look real on data captured at home?

An **8-hour live capture** (2026-06-01 03:35–11:35 UTC, during US
morning crypto hours), 1.5 million events across 5 active markets ×
Up/Down tokens, ran the matched-count baseline-vs-triggered test
described in the hero figure. **Triggered/baseline ratio: 0.59.**
Polymarket responded slightly *faster* during volatile Coinbase
periods than during flat ones — the opposite of "stale order book
lagging behind spot."

<p align="center">
  <img src="assets/03_session_three_panel.png"
       alt="Three stacked time-series panels covering the full 8-hour session. Top: Coinbase BTC-USD spot price. Middle: Polymarket Up-token midprice for the focal asset. Bottom: instantaneous lag in seconds. The lag panel oscillates around zero with both positive and negative excursions; no systematic positive tilt." />
</p>

*The full 8-hour session view. Top panel: Coinbase BTC-USD spot. Middle:
Polymarket Up midprice for the focal asset. Bottom: instantaneous lag,
defined as `age(PM mid) − age(last meaningful CB move)`. Positive and
growing would mean Polymarket is stale relative to a recent CB move.
The series oscillates around zero with no systematic positive tilt —
visual confirmation that there is no measurable lag-arbitrage window
at this connection's scale.*

Combined: confirmation 3 establishes that the mechanism would require
infrastructure most observers lack; confirmation 4 demonstrates that
without that infrastructure the mechanism is invisible. The two
together close the loop: **even if a profitable opportunity exists on
this market, it is structurally inaccessible without sub-millisecond
co-location or a low-latency VPS to Polymarket's London servers —
infrastructure beyond what a home connection can provide.**

## Methodology — the four pieces of the pipeline

The substance of the project is the test design. Each piece is small,
self-contained, and validated.

### Data pipeline

Public, read-only fetchers for Bitstamp (1-minute BTC/USD via a
maintained GitHub mirror) and Kraken (OHLCVT via Google Drive). Source
schemas were verified against live bytes before any parser was written.
Both sources are cleaned into a unified per-minute table with a
shared gaps-file abstraction (Bitstamp: zero-volume runs; Kraken:
missing minutes) so window construction is source-agnostic.

A separate calibration sample of 500 closed Polymarket
`btc-up-or-down-5m` markets was fetched via the read-only Gamma API
for Model B (calibrated cost model).

### Backtester

A typed `Strategy` Protocol whose `decide()` method takes only a
`VisibleData` — a dataclass with no `close_price` field by
construction. The lookahead barrier is enforced at the type level, not
by convention. Two cost models in opposite-directional brackets
(Model A formula-conservative on fees, Model B calibrated-conservative
on spread). Metrics report break-even-after-costs side-by-side with
achieved win rate; Wilson 95% CIs on every win-rate number.

<p align="center">
  <img src="assets/04_alwaysup_cost_drag.png"
       alt="Cumulative net P&L equity curve for the AlwaysUp baseline strategy on Bitstamp under the calibrated Model B cost model. A monotonically declining line ending at approximately −$72,000, illustrating that even a fair-coin-equivalent strategy bleeds significant value to costs over 986,960 trades." />
</p>

*The cost bar in dollars: the AlwaysUp baseline (bets up on every
window) on Bitstamp under the calibrated Model B cost model, all
986,960 windows in the validation suite's reach. The monotonic decline
to roughly −$72,000 is the cost drag from spread + fee + slippage on a
strategy with no informational edge. Beating this requires a
demonstrable edge over the market's implied probability — the bar the
Phase 2 sweep above tried to clear and could not.*

### Hypothesis test

The strategy under test is momentum: at a chosen decision minute
within a 5-minute window, bet with the partial move if it exceeds a
threshold, against it if mirror-symmetric. The (C) reframing of Gate 2
replaces the 1:1-payout question ("does the strategy beat 50% after
costs?") with the variable-payout question ("does the strategy beat
the implied probability the market would have priced for the same
signal bucket, by enough to clear the cost bar?"). The framework
applies Bonferroni correction across the full candidate grid and a
penalty for the Chainlink vs. Bitstamp feed-divergence rate. Gate 2
verdict: 0 of 160 cells clear.

### Live latency observation

A read-only WebSocket observer connects to Coinbase Advanced Trade
public ticker (BTC-USD) and Polymarket CLOB market channel (Up tokens
of active markets), timestamps every event with `time.monotonic_ns()`
at process arrival, and appends to a session CSV. A live Dash dashboard
shows three panels (spot / PM mid / instantaneous lag) and auto-rolls
the focal asset when one resolves. Post-session analysis computes the
baseline-vs-triggered comparison (the hero figure above), per-asset
distributions, and a written `summary.md`. The 8-hour session above is
the one whose outputs ship in this repo.

## Repository structure

```
btc-prediction-market-study/
├── README.md                       this file
├── LICENSE                         MIT
├── config.yaml                     all parameters (no magic numbers in code)
├── requirements.txt                pinned exact versions
├── .python-version                 3.12
│
├── docs/
│   ├── project_outcome.md          ← canonical written close-out
│   ├── phase_2_plan.md             eight-section caveats document
│   ├── known_answers.md            deterministic regression pins
│   ├── task_1.1_verification.md    Kraken + Bitstamp schemas, verified live
│   └── task_1.3_verification.md    Polymarket schemas, verified live
│
├── reports/
│   └── btc_project_final_report.docx  ← prose narrative report
│
├── src/
│   ├── data_pipeline/   download · clean · windows · polymarket
│   ├── backtest/        engine · costs · report · split
│   ├── strategies/      baselines · momentum · experiments
│   └── exploration/     15-min momentum diagnostic
│
├── experiments/
│   └── latency_observation/        ← read-only WebSocket experiment + its own README
│       ├── discover.py · observe.py · analyze.py · live_dashboard.py
│       └── results/session_20260601T033502Z/summary.md  ← session results
│
├── tests/
│   └── test_backtester_validation.py   Gate 1 validation suite — 13/13 must pass
│
└── assets/                         README inline figures
```

`data/`, `results/`, and `experiments/latency_observation/data/` are
gitignored. Large CSVs, downloaded raw OHLCV, the Kraken bundle, and
captured session files are reproducible from the code; they are not
tracked.

## Reading order

Four documents tell the story; pick by what you need:

1. **This README** — the four-confirmations case in the form intended
   for public reading.
2. **`docs/project_outcome.md`** — the canonical written outcome
   document, including the load-bearing mathematical argument, the
   1:1-payout self-correction story, the durable deliverables, and
   what a future revisit would change.
3. **`experiments/latency_observation/results/session_20260601T033502Z/summary.md`** —
   the live-observation session's own auto-generated summary with the
   exact distribution statistics.
4. **`reports/btc_project_final_report.docx`** — the prose narrative
   report (single file).

## Milestone tags

- **`gate-1-passed`** — the backtester itself is validated. `git
  checkout gate-1-passed` puts the repo at the state where the
  pytest suite (13 tests / 13 parametrised IDs, ~90 s) first passed
  end-to-end on both sources. The Gate 1 known-answer pins from
  `docs/known_answers.md` reproduce exactly at this tag.
- **`gate-2-not-cleared`** — the binding Gate 2 verdict. `git checkout
  gate-2-not-cleared` puts the repo at the state where the
  (C)-framework test concluded 0 of 160 cells clear the cost bar; the
  honest negative is recorded here.

## How to reproduce

Reproducibility was a design constraint; the validated pins reproduce
to the cent.

### Prerequisites

- Python 3.12 (pinned in `.python-version`).
- [`uv`](https://docs.astral.sh/uv/) for Python install + venv.
- macOS users: `libomp` for `xgboost` (`brew install libomp`). On
  Linux, `libgomp` is often present; install via the package manager
  if `xgboost` fails to import.

### Setup

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
# brew install libomp                                 # macOS only
uv python install 3.12
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

### Reproduce the validated pipeline

```sh
# Raw data fetch (~150 MB Bitstamp + multi-GB Kraken Google Drive bundle)
.venv/bin/python -m src.data_pipeline.download

# Polymarket calibration sample for Model B (500 markets)
.venv/bin/python -m src.data_pipeline.polymarket

# Clean + detect gaps; reconstruct 5-min windows
.venv/bin/python -m src.data_pipeline.clean
.venv/bin/python -m src.data_pipeline.windows

# Gate 1 validation suite — 13 / 13 must pass before any Phase 2 result
# is trustworthy. ~90 seconds.
.venv/bin/python -m pytest tests/test_backtester_validation.py -v

# Time-ordered split report (does not unlock the test set)
.venv/bin/python -m src.backtest.split --report

# Phase 2 sweep + (C) framework analysis (reproduces the Gate 2 verdict)
.venv/bin/python -m src.strategies.experiments

# Optional: 15-minute exploratory diagnostic
.venv/bin/python -m src.exploration.sweep_15
```

### Reproduce a latency observation session

```sh
.venv/bin/python experiments/latency_observation/discover.py
.venv/bin/python experiments/latency_observation/observe.py --duration 28800     # 8 hours
# in another terminal while observe.py runs:
.venv/bin/python experiments/latency_observation/live_dashboard.py
# after observe.py finishes:
.venv/bin/python experiments/latency_observation/analyze.py --session session_<UTC-start>
```

See `experiments/latency_observation/README.md` for the experiment's
own scope-lock, architecture, and the actual-session-ran-and-found
section.

## License

MIT. See [LICENSE](LICENSE).

## What this project is — and isn't

- **It is research that produced a negative result.** The toolkit
  (data pipeline, backtester, two cost models, lookahead-safe window
  reconstruction, validation suite, read-only latency observer) and
  the four-confirmation rebuttal of the "tradeable edge on this
  market" claim are the deliverables. **The negative result is
  itself the contribution** — published cheaply and honestly so others
  can build on it or refute it.
- **It is not a trading system.** No live capital was risked. There
  is no order-placement code anywhere in the repository. The
  WebSocket observer carries a top-of-file scope-lock comment in
  every module forbidding auth, signing, orders, or money paths.
- **It is not actively maintained.** The codebase is reusable for
  related questions on related data — the engine takes any
  `Strategy` Protocol implementation, the cost models are pluggable,
  the latency observer can be pointed at any pair of public WS feeds
  with minor parser changes. The verdict on the specific question
  this project asked is final.
