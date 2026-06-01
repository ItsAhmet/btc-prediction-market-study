# Latency observation — Polymarket order-book lag vs Coinbase spot

A research-only sibling to the validated backtester in `src/`. Measures
how long Polymarket's BTC up/down order books lag behind the Coinbase
BTC/USD spot price during real market moves.

## Hard scope-lock — READ THIS FIRST

The Polymarket and Coinbase WebSocket clients in this experiment are
**read-only on public, unauthenticated endpoints**. The code has no
trading path:

- **No authentication** anywhere. No API keys, no JWT signing, no wallet
  connection, no proxy contracts, no relayer interaction.
- **No order placement.** No code path constructs, signs, sends, or
  persists any order object.
- **No money path.** No code path touches any chain, any wallet, any
  private key, or any signing module.

Every module file in this directory carries a top-of-file comment
restating these constraints. If a future addition violates any of them,
that addition does not belong in this directory.

## Why this experiment exists

The published project outcome (`docs/project_outcome.md`) shows that
under realistic prediction-market economics, BTC 5-minute momentum is
already priced in and earns no edge. That result tests the *prediction*
hypothesis. This experiment tests a different mechanism that's been
proposed for short-horizon prediction-market profitability:
**stale-order-book latency arbitrage** — the idea that Polymarket's
order book updates more slowly than the underlying spot reference, so
during a fast BTC move there's a window where the Polymarket price
hasn't yet caught up.

The experiment **measures whether that lag window exists, and if so how
large and how often.** It does not test whether the lag can be captured
profitably — capturing it would require infrastructure (low-latency
co-located connectivity, kernel-bypass networking, sub-millisecond
order routing) that this experiment does not have and does not pretend
to. **Quantifying the opportunity is not the same as having access to
it.** The output is a measurement, not a trading verdict.

## Architecture

Three pieces, each in a separate file with a top-of-file scope-lock
comment:

1. **`discover.py`** — Polymarket Gamma API client (HTTP GET only).
   Lists currently-active `btc-up-or-down-5m` and `btc-up-or-down-15m`
   markets and writes `active_markets.json` with their Up-outcome
   token IDs. Reuses the same Gamma endpoint pattern verified in
   `docs/task_1.3_verification.md`.

2. **`observe.py`** — Async WebSocket client. Two connections:
   - **Coinbase Advanced Trade public WS** for BTC-USD ticker.
     `wss://advanced-trade-ws.coinbase.com`. Public ticker channel; no
     auth.
   - **Polymarket CLOB WS** for the active markets' Up-token order
     books. `wss://ws-subscriptions-clob.polymarket.com/ws/market`.
     Read-only subscription to order-book updates.

   Every event arrival is stamped with `time.monotonic_ns()` at the
   moment our process sees it. **Message-embedded timestamps are NOT
   used for alignment** — they come from two different server clocks
   and cannot be compared directly. Local arrival time is the ground
   truth.

   Output: append-only CSV at `data/session_<UTC-start>.csv`.

3. **Visualization** — two modes:
   - **`live_dashboard.py`** — Plotly Dash app, 500 ms refresh, three
     panels (Coinbase spot, Polymarket midprice, instantaneous lag).
     For visual confirmation during a live capture.
   - **`analyze.py`** — post-session analysis. Loads a finished
     session CSV; produces the three-panel chart as a PNG plus a lag
     distribution, a (spot-move × lag) scatter, an hourly breakdown,
     and a written markdown summary.

## How to run a session

```sh
# (1) Discover currently-active markets, write active_markets.json
.venv/bin/python experiments/latency_observation/discover.py

# (2) Capture for N minutes; writes data/session_<UTC-start>.csv
.venv/bin/python experiments/latency_observation/observe.py --duration 60

# (3a) Live dashboard, in another terminal while observe.py runs
.venv/bin/python experiments/latency_observation/live_dashboard.py

# (3b) Post-session analysis
.venv/bin/python experiments/latency_observation/analyze.py --session <session-id>
```

## Verification mode

Before any real capture, run:

```sh
.venv/bin/python experiments/latency_observation/observe.py --verify
```

This connects to both feeds, captures ~3 messages from each, prints
them, then exits. No session CSV is created. Use this to confirm the
current message format from each feed before committing to a long
capture.

## Output schema

`data/session_<UTC-start>.csv`:

| column | type | notes |
|---|---|---|
| `local_ns` | int | `time.monotonic_ns()` at arrival in our process |
| `source` | str | `coinbase` or `polymarket` |
| `token_id` | str | Polymarket asset id; empty string for Coinbase |
| `event_type` | str | `ticker` (Coinbase), `book` (Polymarket book update), `price_change` (Polymarket price change), or `trade` |
| `price` | float | Coinbase ticker price; empty for Polymarket |
| `bid` | float | Polymarket best bid; empty for Coinbase |
| `ask` | float | Polymarket best ask; empty for Coinbase |

Append-only, flushed every 50 events for crash safety.

## Non-goals (intentional)

- **No trading conclusions.** The analysis quantifies the lag distribution
  and its dependence on move size; it does not claim the lag is capturable.
- **No model fitting.** No prediction; no calibration; no parameter
  sweeps. Pure observation.
- **No production telemetry.** The live dashboard is for visual
  confirmation, not monitoring.

## Relationship to the validated project

This directory is intentionally separate from `src/`. It does not
import from `src.backtest.*` or `src.strategies.*`. The validated Gate 1
test suite and the Gate 2 verdict are unaffected by anything that
happens here. The `experiments/latency_observation/data/` and
`results/` directories are gitignored; only code and the README are
tracked.
