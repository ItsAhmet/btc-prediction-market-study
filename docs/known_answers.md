# Known-answer reference values

Deterministic outputs from Phase 1 fixed-strategy + fixed-cost-model runs.
Task 1.8's regression tests assert against these values. Any later
refactor that changes a number here is a real change in behavior and
must be reviewed deliberately — pin-fail equals "stop and investigate."

Numbers are reported to the cent / minute / row because they are
mechanically derived from public data + open code; the entire chain is
reproducible.

## `AlwaysUp(decision_minute=1, stake=$1)` on Bitstamp windows

Source data: `data/windows/bitstamp_windows.parquet` from Task 1.4
(986,960 rows; up rate 49.7622% under spec tie convention).

| Cost model | Trades | Wins | Win rate | Gross P&L | Cost drag | Net P&L |
|---|---|---|---|---|---|---|
| zero_costs  | 986,960 | 491,133 | **49.7622%** | −$4,694.00 | $0.00 | **−$4,694.00** |
| formula     | 986,960 | 491,133 | 49.7622% | −$4,694.00 | $55,269.76 | **−$59,963.76** |
| calibrated  | 986,960 | 491,133 | 49.7622% | −$4,694.00 | $67,606.76 | **−$72,300.76** |

**Pin invariants for Task 1.8:**

1. `wins == 491,133` (must equal the Bitstamp up-count from Task 1.4 exactly).
2. `trades == 986,960` (= window count; AlwaysUp never abstains).
3. `gross_pnl_usd == −4,694.00` (= 2 × wins − trades, deterministic).
4. `cost_drag_usd(formula)    == 55,269.76 ± 0.005` (formula × trades).
5. `cost_drag_usd(calibrated) == 67,606.76 ± 0.005` (Model B formula × trades).
6. `net_pnl_usd == gross_pnl_usd − cost_drag_usd` (engine identity).

**Why these specific numbers reproduce:**

- AlwaysUp is deterministic — given the same window table, every trade is a
  `bet_up` of $1.
- ZeroCostModel returns `Costs(0, 0, 0)` for every trade, exactly.
- FormulaCostModel at the engine's assumed share price p=0.50 gives:
  - spread = (1/0.5) × (0.02/2) = $0.02
  - fee = $1 × 0.035 = $0.035
  - slippage = $1 × 0.001 = $0.001
  - total = $0.056 per trade × 986,960 trades = $55,269.76
- CalibratedCostModel at p=0.50:
  - spread = (1/0.5) × (0.05/2) = $0.05
  - fee = $1 × (0.07 × 0.25^1) = $0.0175
  - slippage = $1 × 0.001 = $0.001
  - total = $0.0685 per trade × 986,960 trades = $67,606.76

If any of these values shifts in a later refactor, the cause is one of:
- The Bitstamp dataset changed (added a day of new updates → `trades` grew).
- The cost-model parameters in config.yaml changed.
- The assumed share price changed.
- An engine or settlement bug.

The known-answer test is the trip-wire that surfaces all four loudly.

## Spec-list regression tests (Task 1.8 — to be implemented)

Pinned alongside the cost-drag values above. From the spec:

| Test | What it proves |
|---|---|
| Known-answer | AlwaysUp win rate equals the actual fraction of 'up' windows (the `wins/trades` row above — already passes in Task 1.5 demo). |
| Zero-cost random | With costs=0, a random strategy lands near the source's up rate (no lookahead leak). |
| Cost monotonicity | Raising any cost-model parameter can only lower net P&L. |
| Shuffle test | With outcome labels randomly shuffled, every strategy lands near chance. |
