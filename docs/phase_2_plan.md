# Phase 2 plan — known caveats inherited from Phase 1

This file accumulates carry-forward notes from Phase 1 tasks that Phase 2
strategy evaluation MUST address. Add to this file at the close of each
Phase 1 task that surfaces a research-significant nuance.

This file is committed (unlike `results/*`, which is regeneratable). If a
concern surfaces here, it is permanent until explicitly addressed.

---

## 1. Survivorship-bias risk on quarantined high-volatility minutes

**Origin:** Task 1.2 (data cleaning).

**Headline:** The 10% one-minute-jump quarantine flagged **15 rows over 12
years** that, on inspection, are real BTC market events — not data errors.
At the 1-minute scale these are plausibly bad ticks or liquidity artifacts,
so quarantine is defensible at the cleaning step. But the windows
containing them are now systematically excluded from the backtest.

The events:

| Date | Source | Context |
|---|---|---|
| 2014-04-11 | Kraken (2 rows) | Post-Mt-Gox-collapse volatility |
| 2014-04-15 | Kraken | Same era |
| 2014-09-18, -22, -22, 11-13 | Kraken (4 rows) | Sept–Nov 2014 BTC slump |
| 2014-12-18 | Kraken | Year-end 2014 |
| 2015-01-06, -13, -14 | Kraken (3) + Bitstamp (1) | **Jan 2015 flash crash** ($300 → $170); both sources independently flagged it — the cross-check working as designed |
| 2015-01-28, 2015-08-18 | Kraken (2) | 2015 volatility |
| 2019-05-17 | Bitstamp | **May 2019 rally start** |

**Reasoning correction (important):** the momentum hypothesis is about
price moves continuing. A flash event is a real move the strategy has an
opinion about — it is NOT noise the strategy is indifferent to.
Systematically excluding only the wildest moments would let the backtest
look calmer than reality. Quarantining is reasonable for cleaning hygiene;
the windows must not silently vanish from the project.

**What Phase 2 must do:**

- Explicitly evaluate strategy behavior on a "high-volatility" subset of
  the window table — e.g. windows where the intra-window high-low range
  divided by open exceeds the (say) 99th percentile. These represent the
  wild market conditions adjacent to the quarantined minutes.
- Report what happens during real flash events *near but not in* the
  quarantined minutes (the windows immediately before and after).
- Treat the quarantined timestamps as a known list (`data/clean/{source}
  _bad_rows.parquet` retains them) and consider, late in Phase 2, a
  "what-if we kept them" sensitivity run with a higher jump threshold
  (e.g. 25%) — purely to bound the survivorship-bias effect, not as the
  primary evaluation.
- Do not let "excluded in Task 1.2" silently become "never looked at
  again."

---

## 2. Kraken cross-check has roughly half the effective sample size of Bitstamp

**Origin:** Task 1.2 (cleaning) projection, confirmed in Task 1.4 (windows).

**Headline (measured):**

| | Bitstamp | Kraken |
|---|---|---|
| 5-min windows built | **986,960** | **799,417** |
| Window-loss rate (vs aligned candidates) | 24.32% | 36.67% |
| Up rate (ties → down, spec convention) | 49.76% | 48.80% |
| Up rate (ties excluded from denominator) | 50.50% | 50.42% |
| Date range | 2014-01-01 → 2026-05-26 | 2014-01-02 → 2025-12-31 |

Kraken's window count is ~81% of Bitstamp's — closer than the 50%
projection but still meaningfully smaller. The ~12 percentage-point
loss-rate gap is real and stems from Kraken's sparse representation
(missing-minute runs cluster in early years).

**What Phase 2 must do:**

- Kraken's win-rate **confidence intervals will be wider** than Bitstamp's
  on identical strategies. Phase 2 must compute and report CIs for both,
  not just point estimates. (Task 1.7 reporting already plans to do this.)
- **Bitstamp is the primary evidence; Kraken confirms direction, not
  precision.** A signal that works on Bitstamp and is *weakly positive on
  Kraken with overlapping CIs* is consistent and counts as a confirmed
  signal. A signal that *flips sign on Kraken* is a single-exchange
  artifact and must be rejected.
- Do not demand precision equivalence between the sources. Demand
  direction consistency.

---

## 3. The up/down balance is close to but not exactly 50/50, and ties matter

**Origin:** Task 1.4 (windows).

Both sources show:

- Slightly *down*-biased under the spec convention (ties → down): 49.76%
  / 48.80% up.
- Slightly *up*-biased with ties excluded from the denominator: 50.50% /
  50.42% up.

The gap is driven entirely by the 14k–26k zero-vol / low-liquidity ties
per source. **Implication for honest baselines (Task 2.3):** the "always
bet up" baseline win rate is 49.76% on Bitstamp and 48.80% on Kraken —
NOT 50%. Strategies must beat these source-specific baselines plus costs,
not a generic 50%. Hard-coding 50% as the bar to clear would mis-rate
strategies by ~0.2–1.2 percentage points.

### 3a. Ties may not be legitimate betting opportunities — and Polymarket resolves them oppositely from our convention

**Origin:** Task 1.4 (windows), refined during Task 1.5, hardened in Task 1.3.

A "tie" window has `close_price == open_price` exactly — no move to be
right about. There are ~14k of these on Bitstamp and ~26k on Kraken
(mostly zero-vol low-liquidity windows). Under the strict spec convention
they are silently counted as losses for every `bet_up` strategy.

**Polymarket's actual convention is different (verified live in Task 1.3,
verbatim from the event response):**

> *"This market will resolve to 'Up' if the Bitcoin price at the end of
> the time range specified in the title is greater than or equal to the
> price at the beginning of the time range."*

So Polymarket: `close >= open → Up`. Our windows: `close > open → 'up'`.
**Ties resolve to "Up" on Polymarket, "down" in our backtester** — a
direct, measurable convention conflict.

**What Phase 2 must decide and quantify:**

- For evaluation matching Polymarket payouts, ties must be reclassified
  as `up` outcomes (not down). This changes Bitstamp's baseline up rate
  from 49.76% → 50.50% and Kraken's from 48.80% → 50.42%.
- Alternatively: exclude ties from the betting universe entirely
  (treat as `no_bet`), making them P&L-neutral regardless of strategy
  direction. This is the more honest treatment for any real-platform
  evaluation where a tie is ambiguous.
- Don't pick the convention silently. Quantify the impact of each choice
  on the final strategy results.

---

## 4. The "outcome" in our windows is Bitstamp's, but Polymarket pays on Chainlink

**Origin:** Task 1.3 (Polymarket verification). **This is a structural
backtest-vs-reality gap** and must be named, not hidden in the cost
model.

Polymarket's 5-minute Bitcoin Up/Down markets resolve against
`https://data.chain.link/streams/btc-usd` — the Chainlink BTC/USD data
stream. Our window outcomes are computed from Bitstamp's 1-minute close
(or Kraken's, for the cross-check). **These are different price feeds
and will diverge mid-window.**

The implication is not optional or fixable by tuning costs:

- For most windows the two feeds will agree on direction — the move is
  large enough that all feeds see the same sign.
- For **tie windows and windows where the move is tiny** (sub-tick, in
  the noise) the feeds will frequently disagree.
- For **volatile windows** where the price oscillates near `open` at
  the closing moment, the feeds can resolve oppositely depending on
  microsecond-level differences in their aggregation.

**Even a perfect Bitstamp-direction predictor has an irreducible error
floor when traded on Polymarket** — because some fraction of windows
where Bitstamp says "up" will actually pay "down" on Chainlink (and
vice versa). The backtest computes the Bitstamp number; the cash rides
on the Chainlink number.

**What Phase 2 must do:**

- Quantify the Bitstamp↔Chainlink-implied outcome disagreement rate,
  at least roughly. Possibilities for "Chainlink-implied":
  - Use Polymarket's actual settled `outcomePrices` on the matched
    5-min windows (Task 1.3 already collected this for the
    calibration sample).
  - Or use a known Chainlink mirror feed if one is available.
- Report this disagreement rate as a separate "feed-divergence
  penalty" alongside the cost drag. A 1-2 percentage point edge on
  Bitstamp could be entirely consumed by a 1-2% feed-disagreement
  rate.
- Be honest: the backtest measures Bitstamp's outcome. The trading-
  reality estimate is `backtest_winrate − feed_disagreement_rate × 2`
  (because each disagreement flips a win to a loss, costing 2x the
  win value in net-PnL terms).
- Treat feed-disagreement as the **second** rule under "trust the
  pessimistic model" — between Bitstamp and Chainlink outcomes, the
  one our money actually pays against is the one we believe.
- Don't paper over this with cost-model fudge factors. It deserves its
  own column in the metrics report.

---

## 5. The cost bar is several times larger than any plausible edge

**Origin:** Task 1.6 (cost models), confirmed during Task 1.7 sample reporting.

Total per-trade costs under our two models (at the Phase 1 $0.50 assumed
share price):

| Model | Spread | Fee | Slippage | **Total per $1 stake** |
|---|---|---|---|---|
| A (formula) | $0.020 | $0.035 (peak) | $0.001 | **5.60%** |
| B (calibrated) | $0.050 (5× tick) | $0.0175 (peak) | $0.001 | **6.85%** |

A real edge in 5-min BTC direction prediction is, charitably, 1–2
percentage points of win rate above 50%. **The cost bar — the win rate
needed to break even — is several times larger than that prize.**

Concretely: under Model B at p=0.50, break-even win rate is
`0.5 + 0.0685/2 = 53.43%`. To clear the cost bar after costs, the
strategy needs roughly a **3.4 percentage-point edge over the strict
50/50 baseline**, and more if ties are counted as losses (which moves
the source's baseline below 50%).

**This is not a bug in the work — it is the honest reality of this
market.** It is exactly why the spec made Gate 2 a hard pass/fail.
Strategies that look comfortably profitable in a zero-cost backtest will
routinely lose money once realistic costs are applied. The gap between
those two pictures is the entire point of having a cost-bar comparison.

**What Phase 2 must do:**

- The Phase 2 reporting (already built in Task 1.7) **always shows the
  break-even win rate alongside the achieved win rate**, computed from
  the actual cost model in use. Don't compare to 50%; compare to the
  cost-bar.
- When a strategy looks close to break-even, examine the Wilson
  confidence interval before concluding. A 53% win rate with a CI of
  [50%, 56%] is statistically indistinguishable from break-even — even
  if the point estimate is above the bar.
- A strategy that beats the cost bar at Model A but not Model B is NOT
  a confirmed winner — under the trust-the-pessimistic rule, Model B
  is the binding constraint when it is more pessimistic.

## 6. The splits span different BTC market regimes — read validation in that light

**Origin:** Task 2.1 (split), elevated during Task 2.2 commit.

Boundaries: `2022-04-01` / `2024-06-01`. Mapped to BTC's history:

| Split | Date span | Dominant regime(s) |
|---|---|---|
| **train** | 2014-01-01 → 2022-04-01 | **Mixed** — 2014–16 post-Mt-Gox lull, 2017 bull (Dec '17 ATH ~$19k), 2018 bear, 2019 recovery, 2020 COVID crash + recovery, 2021 mega-bull (Nov '21 ATH ~$69k), early 2022 fade |
| **validation** | 2022-04-01 → 2024-06-01 | **Dominated by the 2022 bear** (Luna May '22, FTX Nov '22), 2023 recovery, early 2024 ETF/post-halving rally |
| **test** (LOCKED) | 2024-06-01 → 2026-05-26 | **Post-2024 regime** — different conditions from training |

A 5-minute momentum signal's edge can be regime-dependent: micro-structure
that holds in a calm bear market may not survive a volatile bull, and vice
versa. The Phase 2 process **tunes parameters on train** (bull-heavy, with
some bear) **and confirms on validation** (predominantly bear-and-recovery).
That is a real out-of-sample stress test, not a weakness of the split.

**What Phase 2 must do, in two cases:**

- **If the signal survives validation:** strong evidence. It cleared a
  genuine regime shift. Proceed to the test-period run in Task 2.4 with
  the validation-confirmed parameters.
- **If the signal collapses on validation:** the result is **ambiguous**
  between:
  - *No real edge* — the apparent training signal was overfit to bull-era
    micro-structure that doesn't generalise.
  - *Real but regime-specific edge* — the signal works in bull conditions
    and fails in bear, but the test period may again be bull-like.

  Task 2.3 must distinguish these two cases — e.g., by **reporting
  training-period performance broken down by market regime** (annual
  buckets, or hand-tagged bull/bear sub-periods), not just an aggregate
  number. A signal that wins in bull years and loses in bear years is a
  different (and more honest) finding than one that wins everywhere.

**Don't change the split** to give validation a more favourable regime mix.
Spanning regimes is what makes it a real test. Read validation results with
regime in mind, not flatly.

## 7. Gate 2 — reframed around "WR > implied probability" (the (C) framework)

**Origin:** Task 2.3 initial sweep (now archived as a 1:1-payout artifact),
escalated when the engine's 1:1 fair-coin settlement produced 99%+ win
rates and apparent $200k+ profits that disappear under realistic Polymarket
economics. Settlement isn't changing — the engine's 1:1 P&L stays as a
mechanical baseline — but **Gate 2 no longer rests on dollars from the
1:1 model.** That number is informative (it surfaces the raw conditional
probability of the signal) but it cannot answer "does the strategy clear
the cost bar on a real prediction market."

### Why the 1:1 model fails as Gate-2 evidence

A strategy with win rate `p` would buy shares at implied price ≈ `p` on an
efficient market. Variable-payout settlement:

```
  win at price p:  stake/p − stake  =  stake·(1−p)/p
  loss at p:       −stake
  E[net per trade] = p·stake·(1−p)/p − (1−p)·stake − cost
                   = stake·(1−p) − stake·(1−p) − cost
                   = −cost
```

In an efficient market, **expected net per trade is exactly −cost**, regardless
of how high `p` gets. The 1:1 model said wins pay $1 always; in reality wins
pay shrinking amounts as `p` rises. A 99% WR strategy pays only $0.01 per
share won. The 1:1 model is wrong by exactly the gap between `(1−p)/p` and
`1`.

### The Gate-2 criterion under (C)

For each (decision_minute, threshold) bucket:

1. **Estimate implied probability on training only.**
   `implied = training_WR` for that bucket. This is the price the bucket would
   trade at on an efficient market.

2. **Compute a cost-aware break-even WR** (variable-payout version):
   `WR_break_even(p, c) = p · (1 + c)` where `c` is the per-trade cost rate
   (Model A: 0.056, Model B: 0.0685 under current config).
   Derivation: solve `E[net] = 0` for variable-payout settlement.

3. **Evaluate on the validation slice only.**
   Compute `validation_WR` and its Wilson 95% CI.

4. **Gate-2 pass criterion (binding):**
   `validation_WR_CI_lower > WR_break_even(implied, c_B)`
   under Model B (the pessimistic model). The bucket has a statistically
   significant edge over both the priced-in probability AND the cost drag.

5. **Multiple-testing correction.**
   With ~40 buckets per source per cost model, a per-bucket 95% CI gives a
   ~50% chance of at least one false positive under the null. Use a
   Bonferroni-corrected per-bucket alpha of `0.05 / 160 ≈ 0.0003`
   (one-sided, 160 = 4dm × 10thresholds × 2sources × 2models) — `z ≈ 3.40`
   on the Wilson CI. A bucket clears Gate 2 only at the corrected
   threshold.

### What this is, and is not

- **What it is:** a train→validation drift test. The strategy has an edge iff
  the validation-period conditional probability is meaningfully higher than
  the training-period conditional probability for the SAME bucket, by enough
  to clear the variable-payout cost bar.
- **What it isn't:** an edge against actual Polymarket prices. We do not
  have Polymarket data covering 2014–2024; we cannot test "did Polymarket
  systematically misprice this bucket." (C) is the closest honest proxy:
  if the validation-period conditional probability matches training,
  Polymarket-on-2014–2024 (if it had existed and priced efficiently) would
  have given zero edge.

### How §4 (Chainlink feed-divergence) compounds

Even a real edge over training-implied erodes by the feed-disagreement rate:

```
trading_reality_WR  ≈  Bitstamp_WR  −  2 × feed_disagreement_rate
```

Phase 2 reporting must subtract this from the validation_WR before applying
the Gate-2 test, OR equivalently, raise `WR_break_even(p, c)` by
`2 × feed_disagreement_rate`. The exact disagreement rate is itself a
Phase-2 estimate (per §4), and the 0.8% middle-priced markets in the
Task 1.3 sample is a lower bound on it.

### Phase 1.8 known-answer pins — status

The pinned values in `docs/known_answers.md` were computed under the engine's
1:1 settlement, which **is not being changed**. The pins still reproduce
exactly. The (C) framework adds NEW metrics on top of the existing engine
output; it does not modify gross_pnl / cost_drag / net_pnl in the ledger.
Phase 1.8 tests run unchanged and still pass. This is verified in the
commit that lands (C) and noted there.

## 8. Gate 2 verdict (2026-05-28): not cleared. Honest base case realized.

**Date:** 2026-05-28
**Commit:** see `gate-2-not-cleared` tag.

Under the (C) framework agreed in §7 — validation_WR vs training-implied
break-even at the variable-payout cost bar, Bonferroni-corrected for 160
tests, with the §4 Chainlink feed-divergence penalty applied — **zero
cells clear Gate 2** for either Momentum or its mean-reversion mirror,
on either Bitstamp or Kraken.

Closest-to-clearing under (C):
- Kraken Momentum, dm=1, threshold=0.0026: 2,722 validation trades,
  validation_WR=0.8619, training-implied=0.8028,
  break_even_C_b = 0.8028 × 1.0685 = 0.8578. The 95% CI lower bound
  (0.8484) misses break-even by 0.94 pp before any correction; after
  Bonferroni and Chainlink the gap widens to ~3 pp.
- All other "point-only" cells are at dm=1 with few trades and wide CIs.

What we know is real (in raw correlation, not as edge):
- BTC's 5-min momentum exists. `P(outcome='up' | move > th)` rises
  monotonically with both decision_minute and threshold.
- The conditional probability drifted UP by ~3 pp on average from
  training (2014→2022) to validation (2022→2024). Mean-reversion is
  not in evidence at this horizon.
- 15-min exploration (results/exploration/15min/) shows the 5-min
  momentum is partly microstructure that DECAYS at 15 min — same
  shape, slightly weaker WR at matched fractional dm-positions. The
  longer horizon does not open an obvious second thread.

Why it does not clear under (C):
- An efficient market prices a `p`-probability outcome at price `p`,
  giving E[net] = −cost before any prediction advantage. Strategies
  matching the conditional probability earn exactly the negative cost
  drag. To clear, the strategy must predict MORE accurately than the
  conditional probability training would have estimated — and the
  drift seen between train and val is not enough to overcome the
  variable-payout break-even `implied × (1 + cost_rate)`.

What this means for the project:
- The roadmap's predicted base case ("the edge will wash out under
  realistic costs") IS the outcome. Per the roadmap, this is a
  successful project result, not a failure.
- No Task 2.4. The locked test split was never accessed under (C);
  we do not unlock it on the basis of a negative training+validation
  result.
- Documented in `docs/project_outcome.md`.

## How this file is maintained

- Phase 1 tasks add a section here when they surface a research-significant
  caveat (not for every minor finding — only for things that change Phase 2
  conclusions if forgotten).
- Phase 2 sets up its evaluation plan by reading this file first.
- Each section should have: **Origin** (task), **Headline** (what's
  measurably true), and **What Phase 2 must do** (action items).
