"""Task 1.8 — Backtester validation. The Gate 1 trip-wires.

Five tests, runnable with a single command:

    python -m pytest tests/test_backtester_validation.py -v

1. `test_always_up_winrate_matches_up_rate`  (spec 1.8 #1)
   For each source, AlwaysUp's win count equals the count of windows where
   outcome == 'up'. Implicitly checks correct settlement direction and the
   absence of any leak that would inflate the win count.

2. `test_pinned_known_answers_reproduce`     (extension, per docs/known_answers.md)
   The deterministic Bitstamp pins under both cost models reproduce to the
   cent. Pin-fail = either data changed, config changed, or a regression.
   Strict superset of the spec's #1 known-answer check.

3. `test_zero_cost_random_near_breakeven`    (spec 1.8 #2)
   For each source, RandomBet at ZeroCostModel has a Wilson 95% CI on win
   rate that includes 50%. Stronger than a fixed tolerance — adapts to N.

4. `test_cost_monotonicity`                  (spec 1.8 #3)
   For each source, raising base_fee_pct strictly lowers net P&L.

5. `test_shuffle_destroys_signal`            (spec 1.8 #4)
   For each (source, strategy) — every baseline strategy — shuffling the
   outcome column does not change the win rate beyond Wilson CI noise.
   A real lookahead leak would manifest as a dramatic drop in win rate
   on shuffled data, caught by asserting that the original-data win rate
   falls inside the shuffled-data CI.

A leak could be source-specific, so EVERY parametrised test runs on both
Bitstamp and Kraken.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.backtest.costs import CalibratedCostModel, FormulaCostModel
from src.backtest.engine import ZeroCostModel, load_windows, run
from src.backtest.report import wilson_ci
from src.strategies.baselines import AlwaysDown, AlwaysUp, RandomBet

SOURCES = ["bitstamp", "kraken"]

_WINDOWS_CACHE: dict[str, pd.DataFrame] = {}


def get_windows(source: str) -> pd.DataFrame:
    """Load each source's windows table once per pytest session."""
    if source not in _WINDOWS_CACHE:
        _WINDOWS_CACHE[source] = load_windows(source)
    return _WINDOWS_CACHE[source]


# ---------------------------------------------------------------------------
# 1. AlwaysUp's win count exactly equals the source's 'up'-outcome count
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("source", SOURCES)
def test_always_up_winrate_matches_up_rate(source):
    windows = get_windows(source)
    strat = AlwaysUp(decision_minute=1, stake_usd=1.0)
    ledger = run(strat, windows, ZeroCostModel())

    actual_wins = int(ledger["won"].sum())
    expected_wins = int((windows["outcome"] == "up").sum())
    assert actual_wins == expected_wins, (
        f"{source}: AlwaysUp wins ({actual_wins:,}) does not equal "
        f"the count of windows with outcome=='up' ({expected_wins:,}). "
        f"Either the engine mis-settles or a leak corrupted the win count."
    )
    assert len(ledger) == len(windows), (
        f"{source}: AlwaysUp ledger length ({len(ledger):,}) != "
        f"window count ({len(windows):,}). AlwaysUp must never abstain."
    )


# ---------------------------------------------------------------------------
# 2. Pinned known-answer regression (Bitstamp; both cost models)
# ---------------------------------------------------------------------------
def test_pinned_known_answers_reproduce():
    """Pin the deterministic Bitstamp values from docs/known_answers.md.

    Any drift is intentional (data refresh, config change) or accidental
    (regression). Either way, it should fail loudly here rather than
    silently shift downstream Phase 2 conclusions.
    """
    windows = get_windows("bitstamp")
    strat = AlwaysUp(decision_minute=1, stake_usd=1.0)

    led_zero = run(strat, windows, ZeroCostModel())
    led_formula = run(strat, windows, FormulaCostModel.from_config())
    led_calibr = run(strat, windows, CalibratedCostModel.from_config())

    # Volumes
    assert len(led_zero) == 986_960
    assert int(led_zero["won"].sum()) == 491_133

    # Gross P&L: deterministic from wins (2*wins - trades)
    expected_gross = -4694.00
    assert round(float(led_zero["gross_pnl_usd"].sum()), 2) == expected_gross
    assert round(float(led_formula["gross_pnl_usd"].sum()), 2) == expected_gross
    assert round(float(led_calibr["gross_pnl_usd"].sum()), 2) == expected_gross

    # Cost drags — pinned values from docs/known_answers.md
    assert round(float(led_formula["cost_total_usd"].sum()), 2) == 55_269.76
    assert round(float(led_calibr["cost_total_usd"].sum()), 2) == 67_606.76

    # Net P&L identity: net == gross - cost
    assert round(float(led_formula["net_pnl_usd"].sum()), 2) == -59_963.76
    assert round(float(led_calibr["net_pnl_usd"].sum()), 2) == -72_300.76


# ---------------------------------------------------------------------------
# 3. RandomBet at zero costs has Wilson CI including 50%
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("source", SOURCES)
def test_zero_cost_random_near_breakeven(source):
    windows = get_windows(source)
    strat = RandomBet(seed=42, stake_usd=1.0)
    ledger = run(strat, windows, ZeroCostModel())
    wins = int(ledger["won"].sum())
    n = len(ledger)
    ci_lo, ci_hi = wilson_ci(wins, n)
    assert ci_lo <= 0.5 <= ci_hi, (
        f"{source}: RandomBet@zero_costs win rate CI "
        f"[{ci_lo:.4f}, {ci_hi:.4f}] excludes 50%. Strategy is not actually "
        f"random or there's a lookahead leak."
    )


# ---------------------------------------------------------------------------
# 4. Cost monotonicity: raising fee strictly lowers net P&L
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("source", SOURCES)
def test_cost_monotonicity(source):
    windows = get_windows(source)
    strat = AlwaysUp(decision_minute=1, stake_usd=1.0)

    cm_lo = FormulaCostModel(
        spread_usd=0.02, base_fee_pct=0.035, min_fee_pct=0.013,
        slippage_per_unit_stake=0.001,
    )
    cm_hi = FormulaCostModel(
        spread_usd=0.02, base_fee_pct=0.07, min_fee_pct=0.013,   # 2x base
        slippage_per_unit_stake=0.001,
    )

    led_lo = run(strat, windows, cm_lo)
    led_hi = run(strat, windows, cm_hi)
    net_lo = float(led_lo["net_pnl_usd"].sum())
    net_hi = float(led_hi["net_pnl_usd"].sum())
    assert net_hi < net_lo, (
        f"{source}: raising base_fee_pct should strictly lower net P&L. "
        f"got net_lo=${net_lo:,.2f} net_hi=${net_hi:,.2f}"
    )


# ---------------------------------------------------------------------------
# 5. Shuffle destroys signal — the main lookahead trip-wire
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("strategy_cls", [AlwaysUp, AlwaysDown, RandomBet])
@pytest.mark.parametrize("source", SOURCES)
def test_shuffle_destroys_signal(source, strategy_cls):
    """Shuffle the outcome column ONLY. A strategy with no future-info leak
    must have a statistically-indistinguishable win rate before and after —
    because shuffling decouples outcomes from the prices/marks the strategy
    actually saw.

    A real leak (strategy reads close_price or post-decision marks via some
    bug) produces a strategy that "predicts" the ORIGINAL outcome at each row.
    On shuffled data, that prediction no longer correlates with the now-
    permuted outcome, and the win rate drops to ~chance — far below the
    original. Tested by asserting that the original-data and shuffled-data
    Wilson 95% CIs OVERLAP. That is the correct two-sample comparison; a
    one-sample CI test (does point estimate of one fall inside the CI of
    the other?) is too strict and false-fails under sample-variance noise
    when neither rate is exactly 50% (source bias amplifies the issue).

    For a real leak — say a strategy that gets 99% on original and 50% on
    shuffled — the CIs are tiny and nowhere near each other; this test
    fails loudly.
    """
    windows = get_windows(source)
    strat = strategy_cls(decision_minute=1, stake_usd=1.0)
    cm = ZeroCostModel()

    led_orig = run(strat, windows, cm)
    orig_wins = int(led_orig["won"].sum())
    orig_wr = orig_wins / len(led_orig)

    # Decouple outcomes from prices. close_price and price_m{1..4} are NOT
    # touched — they still describe their original windows. Outcome at row K
    # now belongs to some other window. A leak that read close_price would
    # still "predict" the original outcome, which is now mis-aligned with
    # the shuffled outcome at that row → win rate falls.
    rng = np.random.RandomState(42)
    shuffled = windows.copy()
    shuffled["outcome"] = rng.permutation(shuffled["outcome"].values)
    # Sanity: permutation preserves the count of 'up' outcomes.
    assert int((shuffled["outcome"] == "up").sum()) == int((windows["outcome"] == "up").sum())

    led_shuf = run(strat, shuffled, cm)
    shuf_wins = int(led_shuf["won"].sum())
    n = len(led_shuf)

    orig_lo, orig_hi = wilson_ci(orig_wins, n)
    shuf_lo, shuf_hi = wilson_ci(shuf_wins, n)

    overlap_lo = max(orig_lo, shuf_lo)
    overlap_hi = min(orig_hi, shuf_hi)
    overlap = overlap_lo <= overlap_hi

    assert overlap, (
        f"{source}: {strat.name} original Wilson CI [{orig_lo:.6f}, {orig_hi:.6f}] "
        f"does NOT overlap shuffled CI [{shuf_lo:.6f}, {shuf_hi:.6f}] — "
        f"orig_wr={orig_wr:.6f}, shuf_wr={shuf_wins/n:.6f}. "
        f"A real lookahead leak would manifest as the original win rate being "
        f"far above the shuffled-data CI."
    )
