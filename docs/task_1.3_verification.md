# Task 1.3 — Polymarket Verification

Verified live on 2026-05-27 before writing the fetcher, per Section 0.4
("verify external sources before writing code against them"). All
findings here are from live HTTP probes against public read-only
endpoints; no authentication, no orders, no account.

## What the current 5-min BTC market looks like

| Field | Value |
|---|---|
| Series slug | `btc-up-or-down-5m` |
| Per-event slug pattern | `btc-updown-5m-{epoch_seconds}` |
| Outcomes | `["Up", "Down"]` (binary) |
| Tick size | $0.01 (1¢) |
| Min order size | $5 |
| Payout | $1 per winning share, $0 per losing share |
| Trading window | ~24 hours BEFORE the 5-min observation window |
| Observation window | 5 minutes, anchored to clock boundaries (:00, :05, :10…) |
| Resolution lag | ~23 seconds after window end (one settled market observed) |

### Resolution rules (verbatim from event response)

> *"This market will resolve to 'Up' if the Bitcoin price at the end of
> the time range specified in the title is greater than or equal to the
> price at the beginning of the time range."*

**Two important deltas from our backtester:**

1. **Polymarket: `close >= open → Up`. Our windows: `close > open → 'up'`.**
   Ties resolve oppositely. See `docs/phase_2_plan.md §3a`.
2. **Polymarket resolves on Chainlink BTC/USD; we compute outcomes on
   Bitstamp/Kraken.** Different feeds will diverge mid-window on tie /
   tiny-move windows. The backtest measures Bitstamp's outcome; the money
   rides on Chainlink's. See `docs/phase_2_plan.md §4`.

## API endpoints — verified live

| Endpoint | Status | Use |
|---|---|---|
| `GET https://gamma-api.polymarket.com/events` | ✓ 200, public, no auth | Series-filtered market discovery; pagination depth ≥ 10,000 verified |
| `GET https://clob.polymarket.com/book?token_id=...` | ✓ 200 for live, **404 for closed markets** | Cannot retrieve historical order books; live polling only if needed (Option B, deferred) |
| `GET https://clob.polymarket.com/prices-history?market=...&interval=1d&fidelity=1` | ✓ 200 | ~1 price point per minute; useful for per-market evolution if Phase 2 needs it |
| `GET https://data-api.polymarket.com/trades?...` | ✓ 200 but not filterable per-market as tried | Not used in Task 1.3 |

## Trading vs observation window — the key research finding

A 5-min btc-updown market is **created ~24 hours before** its 5-minute
Bitcoin observation window. Bettors trade against each other for the
entire 24h pre-window, then for the 5-min observation window. Probed one
representative market's prices-history:

| Period | Points (fidelity=1) | Price range observed |
|---|---|---|
| Pre-window trading (~24h) | 1,418 | 0.5050 – 0.5150 — essentially 50/50, no edge |
| Observation window (5 min) | 5 | 0.665 → 0.835 → 0.815 → 0.985 → 0.995 — fast, monotonic toward winner |

**Implication for Model B and Phase 2 strategy design:** the relevant
spreads/fees for our strategy are those during the 5-min observation
window — when information is flowing fast — not the calm 24h before. A
strategy that bets at `decision_minute=2` will typically enter at
p ≈ 0.7–0.85, not 0.5.

## Decoded fee model — current btc-updown-5m markets

Sampled 500 closed markets (most recent 500 ≈ Apr 28 – May 27 2026,
roughly 41h of consecutive 5-min markets).

**Fee schedule — uniform across all 500 markets in the sample:**

```
feeType:    crypto_fees_v2
rate:       0.07
exponent:   1
takerOnly:  True
rebateRate: 0.2
```

**Fee formula** (confirmed in docs + community parsers):

> `fee_per_share(p) = p × rate × (p × (1 − p))^exponent`
>
> `total_fee_pct(p) = rate × (p × (1 − p))^exponent`

**Fee as a percentage of stake at various entry prices:**

| Share price p | Fee % |
|---|---|
| 0.50 (peak) | 1.75% |
| 0.30 / 0.70 | 1.47% |
| 0.20 / 0.80 | 1.12% |
| 0.10 / 0.90 | 0.63% |
| 0.05 / 0.95 | 0.33% |
| 0.01 / 0.99 | 0.07% |

The fee actually *drops* as the price moves away from 0.50 — favourable
for any momentum strategy that enters at a stronger conviction price.

## Snapshot spread observations (500-market sample)

| Snapshot spread | Count |
|---|---|
| $0.001 (sub-tick) | a few |
| $0.01 (1 tick) | majority |
| $0.03 | a few |
| $0.04 | a few |
| **Median: $0.01** | |

**Important caveat:** these are **snapshot spreads at market close**, not
active-window spreads. The bid-ask gap during the 5-min observation
window — when information is flowing and the price is moving — is
**unobservable from closed-market data** (the /book endpoint returns 404
on settled markets). The snapshot is a *floor*.

## Spread inflation factor — Model B's pessimism budget

Since active-window spreads can't be observed without live polling, Model
B inflates the snapshot median by a factor declared in `config.yaml`:

```yaml
costs:
  calibrated:
    snapshot_spread_inflation: 5.0
```

5× the snapshot puts Model B's spread at $0.05 (5¢ on a contract with a
$1 max payout). This is genuinely pessimistic — wider than most plausible
intra-window spreads observed elsewhere on Polymarket. The discipline:
when estimating an unobservable cost, estimate it pessimistically — same
rule as "trust the more pessimistic model."

**Trigger to revisit:** if Phase 2 backtest results turn out
spread-sensitive — i.e., the conclusion flips when the inflation factor
is varied — switch to Option B (live book polling on currently-active
markets during the observation window) to capture real intra-window
spreads. Polite GET polling of public endpoints is fine; the only reason
to defer Option B now is that Option A is good enough until proven
otherwise.

## Inclusion filter

`config.yaml costs.calibrated.inclusion` originally listed two cutoffs:

| Filter | Status |
|---|---|
| `min_total_volume_usd: 100` | **Applied.** 500/500 sampled markets passed; lowest volume in the sample was $327. |
| `min_trade_count: 50` | **Dropped.** The Gamma `/events` response does not expose a per-market trade-count field, and `/trades` is not filterable per market in the way that would let us compute one cheaply. Volume of $100+ at the $5 order minimum already implies real trading activity (≥20 orders, likely many more). Decision documented in `config.yaml`. |

**Markets excluded from the 500-market sample: 0.** The lowest-volume
market kept was $327, well above the threshold. This means the filter
isn't doing useful work on the recent 500-market window — every recent
btc-updown-5m market has been actively traded. A larger or older
historical sample might surface dead markets that the filter would
exclude.

## 500-market sample statistics

| Metric | Value |
|---|---|
| Markets kept | 500 |
| Markets scanned | 500 (no exclusions) |
| Date span | 2026-05-25 08:25 UTC → 2026-05-27 02:05 UTC |
| Volume per market: min / median / max | $327 / **$74,267** / $228,246 |
| Snapshot spread: unique values | $0.001, $0.01, $0.03, $0.04 |
| Snapshot spread: median | **$0.01** |
| Fee rate / exponent | all 500: rate=0.07, exponent=1, feeType=crypto_fees_v2 |
| lastTradePrice distribution | 246 settled ≤ $0.05 (Up lost), 250 settled ≥ $0.95 (Up won), 4 in the middle (tight calls) |

The bimodal `lastTradePrice` distribution confirms: by the end of the
5-min observation window the market has typically resolved into a clear
winner with the price within 5¢ of $0 or $1. The 4 middle markets are
the ones where the move was so small that bettors stayed uncertain
through to settlement — exactly the windows most vulnerable to the
Bitstamp↔Chainlink feed disagreement (`phase_2_plan.md §4`).

## What Model B will use

From this verification, the calibrated cost model will load:

- **Fee:** `0.07 × (p × (1 − p))^1` of stake (confirmed identical across 500 markets)
- **Spread (active-window estimate):** `median(snapshot) × 5 = $0.01 × 5 = $0.05` per share
- **Slippage:** falls back to the formula model's `slippage_per_unit_stake` (no observed
  slippage data; we don't claim to calibrate it)
- **Assumed share price for cost computation (Phase 1):** $0.50 — matches the engine's
  1:1 fair-coin P&L convention. Phase 2 strategies that report a non-0.50 entry price
  will pay the price-dependent fee directly.

## Sources

- [Polymarket — 5-Minute Crypto markets](https://polymarket.com/crypto/5M)
- [Polymarket Documentation — Gamma Markets API](https://docs.polymarket.com/developers/gamma-markets-api/overview)
- [Polymarket Documentation — Get prices history](https://docs.polymarket.com/api-reference/markets/get-prices-history)
- [Polymarket Documentation — Get order book](https://docs.polymarket.com/api-reference/market-data/get-order-book)
- [Polymarket Documentation — Trading fees](https://docs.polymarket.com/trading/fees)
- [CoinMarketCap — Polymarket 5-min Bitcoin Markets with Instant Settlement](https://coinmarketcap.com/academy/article/polymarket-debuts-5-minute-bitcoin-prediction-markets-with-instant-settlement)
