"""Task 2.3 — Phase 2 sweep + mean-reversion comparison + single validation run.

SCOPE LOCK
----------
This module imports `load_train` and `load_validation` from src.backtest.split.
It DOES NOT import `load_locked_test_set`. The test split is read EXACTLY
ONCE in Task 2.4, not here. If a future addition to this module tries to
import the locked-test loader, that is a research-integrity violation.

Workflow
--------
1. Baselines (AlwaysUp, RandomBet) on each source's TRAINING split.
   Anchors the source-specific cost bar.

2. Momentum parameter sweep on TRAINING ONLY:
   - 10 thresholds × 4 decision_minutes = 40 cells per source.
   - Each cell's evaluation runs the strategy through engine.run() under
     ZeroCostModel, then applies the FormulaCostModel ('A') and
     CalibratedCostModel ('B') analytically (per-trade cost is constant
     at our fixed assumed_share_price=0.5, stake_usd=1.0 setup).
   - Per cell: trades, wins, win_rate, Wilson 95% CI, bet_rate, gross,
     cost drag (both models), net P&L (both models), and the cost-bar
     verdict (CI lower bound > break-even).

3. MeanReversion through the IDENTICAL grid on TRAINING ONLY.

4. Regime breakdown: pick the top-N Momentum cells by training net P&L
   under Model B (pessimistic) and re-evaluate those cells year-by-year
   on training to expose whether an aggregate edge is regime-specific
   (per docs/phase_2_plan.md §6).

5. Validation run: ONCE. Pick the most robust Momentum setting from
   steps 2-4 (highest training Wilson-CI-lo under Model B, with
   neighbor support), and run it on the VALIDATION split for both
   sources under both cost models. Report.

Outputs
-------
results/sweeps/{source}_{strategy}.parquet         per-cell summary
results/sweeps/regime_breakdown_{source}.parquet   year × top-cell win rates
results/sweeps/charts/{source}_sweep_summary.png   heatmap (2 strategies × 2 cost models)
results/sweeps/validation_results.parquet          step 5 results
results/sweeps/task_2_3_summary.md                 written report
"""
from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from src.backtest.costs import CalibratedCostModel, FormulaCostModel
from src.backtest.engine import Decision, ZeroCostModel, run
from src.backtest.report import wilson_ci
from src.backtest.split import load_train, load_validation   # NOT load_locked_test_set
from src.strategies.baselines import AlwaysUp, RandomBet
from src.strategies.momentum import MeanReversion, Momentum

REPO_ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = REPO_ROOT / "results" / "sweeps"
CHARTS_DIR = RESULTS_DIR / "charts"

# Sweep grid — extended top-end per user direction (Task 2.3 review)
THRESHOLDS: tuple[float, ...] = (
    0.0005, 0.0008, 0.0012, 0.0018, 0.0026, 0.0040, 0.0060, 0.0090, 0.012, 0.018,
)
DECISION_MINUTES: tuple[int, ...] = (1, 2, 3, 4)
SOURCES: tuple[str, ...] = ("bitstamp", "kraken")


def cost_per_trade() -> tuple[float, float]:
    """Constant per-trade cost (USD) under each model for our $1-stake,
    p=0.50 setup. Validated by the Task 1.8 known-answer pins."""
    cm_a = FormulaCostModel.from_config()
    cm_b = CalibratedCostModel.from_config()
    d = Decision(direction="bet_up", stake_usd=1.0)
    return cm_a.costs_for({}, d).total, cm_b.costs_for({}, d).total


def break_even(cost_per_trade_usd: float) -> float:
    """1:1 fair-coin payout: break-even = 0.5 + avg_cost_pct/2."""
    return 0.5 + cost_per_trade_usd / 2


def evaluate(
    strategy,
    windows: pd.DataFrame,
    cost_a: float,
    cost_b: float,
) -> dict:
    """Run strategy on windows; compute summary stats under both cost models.

    Per-trade cost is constant for our setup → costs are applied
    analytically rather than re-running engine.run twice. The
    `gross_pnl` field is the deterministic 2*wins - trades (verified
    by Task 1.8 known-answer test).
    """
    ledger = run(strategy, windows, ZeroCostModel())
    n = len(ledger)
    if n == 0:
        return {
            "trades": 0, "wins": 0, "win_rate": float("nan"),
            "ci_lo": 0.0, "ci_hi": 0.0,
            "bet_rate": 0.0,
            "gross_pnl": 0.0,
            "cost_drag_a": 0.0, "cost_drag_b": 0.0,
            "net_pnl_a": 0.0, "net_pnl_b": 0.0,
        }
    wins = int(ledger["won"].sum())
    ci_lo, ci_hi = wilson_ci(wins, n)
    gross = float(ledger["gross_pnl_usd"].sum())
    cost_drag_a = n * cost_a
    cost_drag_b = n * cost_b
    return {
        "trades": n, "wins": wins, "win_rate": wins / n,
        "ci_lo": ci_lo, "ci_hi": ci_hi,
        "bet_rate": n / len(windows),
        "gross_pnl": gross,
        "cost_drag_a": cost_drag_a, "cost_drag_b": cost_drag_b,
        "net_pnl_a": gross - cost_drag_a, "net_pnl_b": gross - cost_drag_b,
    }


def sweep_one(
    strategy_cls,
    source: str,
    train_windows: pd.DataFrame,
    cost_a: float,
    cost_b: float,
) -> pd.DataFrame:
    rows = []
    total = len(DECISION_MINUTES) * len(THRESHOLDS)
    t0 = time.time()
    for i, dm in enumerate(DECISION_MINUTES):
        for j, th in enumerate(THRESHOLDS):
            strat = strategy_cls(decision_minute=dm, threshold=th, stake_usd=1.0)
            r = evaluate(strat, train_windows, cost_a, cost_b)
            r["decision_minute"] = dm
            r["threshold"] = th
            r["strategy"] = strat.name
            r["source"] = source
            rows.append(r)
            idx = i * len(THRESHOLDS) + j + 1
            print(
                f"    [{idx:>3d}/{total}]  dm={dm} th={th:.4f}  "
                f"trades={r['trades']:>6,}  WR={r['win_rate']:.4f}  "
                f"net_B=${r['net_pnl_b']:+,.0f}  ({time.time()-t0:.1f}s)"
            )
    return pd.DataFrame(rows)


def run_baselines_on_train(
    train_windows: pd.DataFrame, source: str, cost_a: float, cost_b: float
) -> pd.DataFrame:
    rows = []
    for cls in (AlwaysUp, RandomBet):
        strat = cls(decision_minute=1, stake_usd=1.0)
        r = evaluate(strat, train_windows, cost_a, cost_b)
        r["strategy"] = strat.name
        r["source"] = source
        rows.append(r)
    return pd.DataFrame(rows)


def regime_breakdown(
    strategy,
    train_windows: pd.DataFrame,
    cost_a: float,
    cost_b: float,
) -> pd.DataFrame:
    """Recompute the strategy's win rate by calendar year on training."""
    ledger = run(strategy, train_windows, ZeroCostModel())
    if len(ledger) == 0:
        return pd.DataFrame(columns=["year", "trades", "wins", "win_rate", "ci_lo", "ci_hi", "net_pnl_b"])
    ledger["dt"] = pd.to_datetime(ledger["start_ts"], unit="s", utc=True)
    ledger["year"] = ledger["dt"].dt.year
    grouped = ledger.groupby("year")
    rows = []
    for year, df in grouped:
        n = len(df)
        wins = int(df["won"].sum())
        ci_lo, ci_hi = wilson_ci(wins, n)
        gross = float(df["gross_pnl_usd"].sum())
        net_b = gross - n * cost_b
        rows.append({
            "year": int(year), "trades": n, "wins": wins,
            "win_rate": wins / n, "ci_lo": ci_lo, "ci_hi": ci_hi,
            "gross_pnl": gross, "net_pnl_b": net_b,
        })
    return pd.DataFrame(rows)


def pick_robust_setting(
    momentum_df: pd.DataFrame, cost_b: float
) -> tuple[float, int, str] | None:
    """Identify the best 'robust' Momentum cell on training.

    Robust = a cell that:
      (a) clears the Model B cost bar (Wilson CI lower bound > break_even_b), and
      (b) has at least one direct neighbor (same dm, adjacent threshold OR
          same threshold, adjacent dm) that also clears it.

    Among cells meeting (a)+(b), pick the one with the HIGHEST ci_lo (the
    strongest lower bound). Returns (threshold, decision_minute, reason).
    Returns None if no robust cell exists.
    """
    break_even_b = break_even(cost_b)
    df = momentum_df.copy()
    df["clears"] = df["ci_lo"] > break_even_b

    # Build a grid for adjacency lookups
    grid = df.pivot(index="decision_minute", columns="threshold", values="clears")
    dms = list(grid.index)
    ths = list(grid.columns)

    def has_neighbor(dm, th):
        for ddm, dth in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            try:
                ni = dms.index(dm) + ddm
                nj = ths.index(th) + dth
                if 0 <= ni < len(dms) and 0 <= nj < len(ths):
                    if bool(grid.iloc[ni, nj]):
                        return True
            except ValueError:
                pass
        return False

    candidates = df[df["clears"]].copy()
    if candidates.empty:
        return None
    candidates["robust"] = candidates.apply(
        lambda r: has_neighbor(r["decision_minute"], r["threshold"]), axis=1
    )
    robust = candidates[candidates["robust"]]
    if robust.empty:
        # No robust region — fall through: caller decides whether to skip
        # validation. We return the single best-CI clear cell as a
        # consolation pick so the caller can still demonstrate validation
        # behavior, with a clear note that this cell is NOT robust.
        best = candidates.sort_values("ci_lo", ascending=False).iloc[0]
        return (float(best["threshold"]), int(best["decision_minute"]), "best_isolated")
    best = robust.sort_values("ci_lo", ascending=False).iloc[0]
    return (float(best["threshold"]), int(best["decision_minute"]), "robust")


def heatmap_panel(df: pd.DataFrame, ax, value_col: str, title: str, cost_b: float):
    """Draw one (dm × threshold) heatmap with per-cell annotations."""
    pivot_val = df.pivot(index="decision_minute", columns="threshold", values=value_col)
    pivot_wr = df.pivot(index="decision_minute", columns="threshold", values="win_rate")
    pivot_n = df.pivot(index="decision_minute", columns="threshold", values="trades")
    pivot_br = df.pivot(index="decision_minute", columns="threshold", values="bet_rate")
    pivot_lo = df.pivot(index="decision_minute", columns="threshold", values="ci_lo")
    be = break_even(cost_b)

    # Color: net P&L. Symmetric around 0 so positive=green, negative=red.
    vmax = max(abs(pivot_val.min().min()), abs(pivot_val.max().max()))
    im = ax.imshow(
        pivot_val.values,
        cmap="RdYlGn", origin="lower",
        vmin=-vmax, vmax=vmax,
        aspect="auto",
    )

    # Frame cells that clear the cost bar under Model B (ci_lo > break_even)
    for i in range(pivot_lo.shape[0]):
        for j in range(pivot_lo.shape[1]):
            if pivot_lo.iloc[i, j] > be:
                rect = plt.Rectangle(
                    (j - 0.5, i - 0.5), 1, 1,
                    fill=False, edgecolor="navy", linewidth=2,
                )
                ax.add_patch(rect)

    # Per-cell annotations
    for i in range(pivot_val.shape[0]):
        for j in range(pivot_val.shape[1]):
            wr = pivot_wr.iloc[i, j]
            n = int(pivot_n.iloc[i, j])
            br = pivot_br.iloc[i, j]
            ax.text(
                j, i,
                f"WR={wr*100:.2f}%\nBR={br*100:.1f}%\nn={n:,}",
                ha="center", va="center",
                fontsize=5, color="black",
            )

    ax.set_xticks(range(len(pivot_val.columns)))
    ax.set_xticklabels([f"{t*100:.2f}%" for t in pivot_val.columns], rotation=45, fontsize=8)
    ax.set_yticks(range(len(pivot_val.index)))
    ax.set_yticklabels([f"dm={d}" for d in pivot_val.index], fontsize=8)
    ax.set_xlabel("threshold")
    ax.set_ylabel("decision_minute")
    ax.set_title(title + f"\nbreak-even WR (Model B) = {be*100:.2f}%", fontsize=9)
    plt.colorbar(im, ax=ax, fraction=0.04, pad=0.04, label="net P&L (USD)")


def make_source_figure(source: str, mo_df: pd.DataFrame, mr_df: pd.DataFrame, cost_b: float) -> Path:
    fig, axes = plt.subplots(2, 2, figsize=(20, 11))
    heatmap_panel(mo_df, axes[0, 0], "net_pnl_a", f"{source}: Momentum — Model A net P&L", cost_b)
    heatmap_panel(mo_df, axes[0, 1], "net_pnl_b", f"{source}: Momentum — Model B net P&L", cost_b)
    heatmap_panel(mr_df, axes[1, 0], "net_pnl_a", f"{source}: MeanReversion — Model A net P&L", cost_b)
    heatmap_panel(mr_df, axes[1, 1], "net_pnl_b", f"{source}: MeanReversion — Model B net P&L", cost_b)
    fig.suptitle(
        f"{source.upper()} — TRAINING SWEEP\n"
        f"Navy frame = cell clears the Model B cost bar (Wilson CI lo > break-even).\n"
        f"Per cell: WR (win rate) · BR (bet rate / trade-density) · n (trade count)",
        fontsize=11,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    CHARTS_DIR.mkdir(parents=True, exist_ok=True)
    out = CHARTS_DIR / f"{source}_sweep_summary.png"
    fig.savefig(out, dpi=120)
    plt.close(fig)
    return out


def main_sweep() -> dict:
    """Steps 1-4 (training-only)."""
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    CHARTS_DIR.mkdir(parents=True, exist_ok=True)
    cost_a, cost_b = cost_per_trade()
    print(f"Cost-per-trade: A=${cost_a:.4f}  B=${cost_b:.4f}")
    print(f"Break-even (Model B): {break_even(cost_b)*100:.2f}%")
    print(f"Break-even (Model A): {break_even(cost_a)*100:.2f}%")

    artifacts: dict = {}

    for source in SOURCES:
        print(f"\n{'='*70}\n  SOURCE: {source}\n{'='*70}")
        print("  loading training split...")
        train = load_train(source)
        print(f"  training windows: {len(train):,}")

        print("\n  -- baselines --")
        baselines = run_baselines_on_train(train, source, cost_a, cost_b)
        baselines.to_parquet(RESULTS_DIR / f"{source}_baselines.parquet", index=False)
        print(baselines[["strategy", "trades", "win_rate", "net_pnl_a", "net_pnl_b"]].to_string(index=False))

        print(f"\n  -- Momentum sweep ({len(DECISION_MINUTES)} dm × {len(THRESHOLDS)} thresholds) --")
        mo = sweep_one(Momentum, source, train, cost_a, cost_b)
        mo.to_parquet(RESULTS_DIR / f"{source}_momentum.parquet", index=False)

        print(f"\n  -- MeanReversion sweep (mirror) --")
        mr = sweep_one(MeanReversion, source, train, cost_a, cost_b)
        mr.to_parquet(RESULTS_DIR / f"{source}_mean_reversion.parquet", index=False)

        # Top-3 Momentum cells by Model B net P&L → year-by-year breakdown
        print(f"\n  -- top-3 cells by Model B net P&L (training) --")
        top3 = mo.nlargest(3, "net_pnl_b")[
            ["decision_minute", "threshold", "trades", "win_rate", "ci_lo", "ci_hi", "net_pnl_a", "net_pnl_b"]
        ]
        print(top3.to_string(index=False))

        # Regime breakdown for the #1 top cell
        top1 = mo.nlargest(1, "net_pnl_b").iloc[0]
        print(
            f"\n  -- regime breakdown (year-by-year) for top cell: "
            f"dm={int(top1['decision_minute'])} th={top1['threshold']:.4f} --"
        )
        regimes = regime_breakdown(
            Momentum(
                decision_minute=int(top1["decision_minute"]),
                threshold=float(top1["threshold"]),
                stake_usd=1.0,
            ),
            train, cost_a, cost_b,
        )
        regimes.to_parquet(RESULTS_DIR / f"regime_breakdown_{source}.parquet", index=False)
        print(regimes.to_string(index=False))

        # Heatmaps
        chart_path = make_source_figure(source, mo, mr, cost_b)
        print(f"\n  saved: {chart_path.relative_to(REPO_ROOT)}")

        artifacts[source] = {
            "momentum_df": mo,
            "mean_reversion_df": mr,
            "regimes_df": regimes,
            "baselines_df": baselines,
            "chart": chart_path,
        }

    return artifacts


def main_validation(artifacts: dict) -> pd.DataFrame:
    """Step 5: ONCE on the validation split.

    The setting is chosen from the training sweep (per-source best). We
    pick robust if possible; otherwise the best-isolated cell with a
    clearly-marked note.
    """
    cost_a, cost_b = cost_per_trade()
    rows = []
    for source in SOURCES:
        mo = artifacts[source]["momentum_df"]
        pick = pick_robust_setting(mo, cost_b)
        if pick is None:
            print(f"\n  {source}: no Momentum cell clears the Model B cost bar even individually.")
            print(f"  Skipping validation for {source} — there is nothing to validate.")
            continue
        threshold, dm, kind = pick
        print(f"\n  {source}: chosen Momentum setting from training -> dm={dm} threshold={threshold:.4f} ({kind})")
        print(f"  Loading validation split (FIRST and ONLY look this task)...")
        val = load_validation(source)
        strat = Momentum(decision_minute=dm, threshold=threshold, stake_usd=1.0)
        r = evaluate(strat, val, cost_a, cost_b)
        r["source"] = source
        r["decision_minute"] = dm
        r["threshold"] = threshold
        r["pick_kind"] = kind
        rows.append(r)
        print(f"  validation: trades={r['trades']:,}  WR={r['win_rate']:.4f}  "
              f"CI=[{r['ci_lo']:.4f}, {r['ci_hi']:.4f}]  "
              f"net_A=${r['net_pnl_a']:+,.0f}  net_B=${r['net_pnl_b']:+,.0f}")
    df = pd.DataFrame(rows)
    if len(df):
        df.to_parquet(RESULTS_DIR / "validation_results.parquet", index=False)
    return df


# =============================================================================
#  (C) framework — Gate-2-relevant analysis on top of the 1:1 sweep.
#  Engine settlement unchanged. The 1:1 sweep numbers stay on disk as a
#  baseline; (C) layers a NEW interpretation on top: train→val drift over
#  the cost-aware variable-payout break-even.
# =============================================================================
def wr_break_even_variable_payout(implied_p: float, cost_per_trade_usd: float) -> float:
    """Cost-aware break-even WR for variable-payout settlement.

    Derivation (E[net] = 0 with win=stake*(1-p)/p, loss=-stake, cost=c):
        WR · (1-p) = p · (1-WR) + p·c/stake
        WR = p · (1 + c/stake)
    With stake=$1: WR_breakeven = implied_p * (1 + c)."""
    return implied_p * (1 + cost_per_trade_usd)


def validation_sweep_one(
    strategy_cls,
    source: str,
    val_windows: pd.DataFrame,
    cost_a: float,
    cost_b: float,
) -> pd.DataFrame:
    """Full sweep on validation — used for the (C) edge analysis only.
    Per-cell test is corrected for multiple comparisons downstream."""
    rows = []
    total = len(DECISION_MINUTES) * len(THRESHOLDS)
    t0 = time.time()
    for i, dm in enumerate(DECISION_MINUTES):
        for j, th in enumerate(THRESHOLDS):
            strat = strategy_cls(decision_minute=dm, threshold=th, stake_usd=1.0)
            r = evaluate(strat, val_windows, cost_a, cost_b)
            r["decision_minute"] = dm
            r["threshold"] = th
            r["strategy"] = strat.name
            r["source"] = source
            rows.append(r)
            idx = i * len(THRESHOLDS) + j + 1
            if idx % 10 == 0 or idx == total:
                print(
                    f"    [{idx:>3d}/{total}]  dm={dm} th={th:.4f}  "
                    f"n={r['trades']:>5,}  WR={r['win_rate']:.4f}  ({time.time()-t0:.1f}s)"
                )
    return pd.DataFrame(rows)


def compute_edge_table(
    train_df: pd.DataFrame, val_df: pd.DataFrame, cost_b: float,
    bonferroni_n: int = 160,
) -> pd.DataFrame:
    """For each (dm, threshold) cell:
       implied  = training_WR
       break_even_C = implied * (1 + cost_b)        (variable-payout, Model B)
       Wilson CI on validation_WR — two confidence levels:
         95% (per-cell)
         (1 - 0.05/bonferroni_n) Bonferroni-corrected
       Verdict: 'CLEAR' iff Bonferroni-corrected lower bound > break_even_C.
    """
    from scipy.stats import norm
    merged = train_df.merge(
        val_df, on=["decision_minute", "threshold", "strategy", "source"],
        suffixes=("_train", "_val"),
    )
    rows = []
    z95 = float(norm.ppf(0.975))
    z_bonf = float(norm.ppf(1 - 0.05 / bonferroni_n / 2))  # two-sided
    for _, r in merged.iterrows():
        implied = float(r["win_rate_train"])
        be = wr_break_even_variable_payout(implied, cost_b)
        n = int(r["trades_val"])
        wins = int(r["wins_val"])
        if n == 0:
            rows.append({
                "decision_minute": int(r["decision_minute"]),
                "threshold": float(r["threshold"]),
                "implied_p_from_train": implied,
                "break_even_C_b": be,
                "n_val": 0, "wins_val": 0, "wr_val": float("nan"),
                "ci_lo_95": 0.0, "ci_hi_95": 0.0,
                "ci_lo_bonf": 0.0, "ci_hi_bonf": 0.0,
                "edge_pp": float("nan"),
                "verdict": "no_trades",
            })
            continue
        p_val = wins / n
        # Wilson CIs at two confidence levels
        def wilson(p, n, z):
            z2 = z * z
            denom = 1 + z2 / n
            center = (p + z2 / (2 * n)) / denom
            hw = z * (p * (1 - p) / n + z2 / (4 * n * n)) ** 0.5 / denom
            return max(0.0, center - hw), min(1.0, center + hw)
        lo95, hi95 = wilson(p_val, n, z95)
        lobonf, hibonf = wilson(p_val, n, z_bonf)
        edge_pp = (p_val - be) * 100
        if lobonf > be:
            verdict = "CLEAR_bonf"
        elif lo95 > be:
            verdict = "clear_95_only"
        elif p_val > be:
            verdict = "point_only"
        else:
            verdict = "does_not_clear"
        rows.append({
            "decision_minute": int(r["decision_minute"]),
            "threshold": float(r["threshold"]),
            "implied_p_from_train": implied,
            "break_even_C_b": be,
            "n_val": n, "wins_val": wins, "wr_val": p_val,
            "ci_lo_95": lo95, "ci_hi_95": hi95,
            "ci_lo_bonf": lobonf, "ci_hi_bonf": hibonf,
            "edge_pp": edge_pp,
            "verdict": verdict,
        })
    return pd.DataFrame(rows)


def main_C_analysis(artifacts: dict) -> dict:
    """Run validation sweep and compute (C) edge tables. Engine unchanged."""
    print(f"\n{'='*70}\n  (C) FRAMEWORK — validation sweep + edge analysis\n{'='*70}")
    cost_a, cost_b = cost_per_trade()
    out: dict = {}
    for source in SOURCES:
        print(f"\n  -- validation sweep, source={source} --")
        val = load_validation(source)
        print(f"  validation windows: {len(val):,}")

        # Momentum on validation
        mom_val = validation_sweep_one(Momentum, source, val, cost_a, cost_b)
        mom_val.to_parquet(
            RESULTS_DIR / f"{source}_momentum_validation.parquet", index=False
        )
        # Mean-reversion on validation
        mr_val = validation_sweep_one(MeanReversion, source, val, cost_a, cost_b)
        mr_val.to_parquet(
            RESULTS_DIR / f"{source}_mean_reversion_validation.parquet", index=False
        )

        # Compute edge for Momentum
        mom_train = artifacts[source]["momentum_df"]
        edge_mom = compute_edge_table(mom_train, mom_val, cost_b, bonferroni_n=160)
        edge_mom["source"] = source
        edge_mom["strategy"] = "momentum"
        edge_mom.to_parquet(
            RESULTS_DIR / f"{source}_edge_momentum.parquet", index=False
        )

        # Compute edge for MeanReversion
        mr_train = artifacts[source]["mean_reversion_df"]
        edge_mr = compute_edge_table(mr_train, mr_val, cost_b, bonferroni_n=160)
        edge_mr["source"] = source
        edge_mr["strategy"] = "mean_reversion"
        edge_mr.to_parquet(
            RESULTS_DIR / f"{source}_edge_mean_reversion.parquet", index=False
        )

        # Headline: any cells clear Gate-2 under Bonferroni?
        clear_mom = edge_mom[edge_mom["verdict"] == "CLEAR_bonf"]
        clear_mr = edge_mr[edge_mr["verdict"] == "CLEAR_bonf"]
        print(f"\n  source={source}: Momentum cells clearing Gate-2 (Bonferroni): {len(clear_mom)}")
        if len(clear_mom):
            print(clear_mom[["decision_minute", "threshold", "implied_p_from_train",
                             "break_even_C_b", "wr_val", "ci_lo_bonf", "edge_pp"]].to_string(index=False))
        print(f"  source={source}: MeanReversion cells clearing Gate-2 (Bonferroni): {len(clear_mr)}")
        if len(clear_mr):
            print(clear_mr[["decision_minute", "threshold", "implied_p_from_train",
                            "break_even_C_b", "wr_val", "ci_lo_bonf", "edge_pp"]].to_string(index=False))

        out[source] = {
            "validation_windows_n": len(val),
            "edge_momentum_df": edge_mom,
            "edge_mr_df": edge_mr,
            "n_clear_bonf_momentum": int(len(clear_mom)),
            "n_clear_bonf_mr": int(len(clear_mr)),
        }
    return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Task 2.3 sweep + mean-reversion + (C) framework analysis."
    )
    parser.add_argument(
        "--skip-validation", action="store_true",
        help="Run training sweep only; do not touch the validation split.",
    )
    parser.add_argument(
        "--c-only", action="store_true",
        help="Skip the training sweep (assume prior parquets exist) and run (C) only.",
    )
    args = parser.parse_args()

    if args.c_only:
        # Reload prior sweep artifacts.
        artifacts = {}
        for source in SOURCES:
            artifacts[source] = {
                "momentum_df": pd.read_parquet(RESULTS_DIR / f"{source}_momentum.parquet"),
                "mean_reversion_df": pd.read_parquet(RESULTS_DIR / f"{source}_mean_reversion.parquet"),
            }
    else:
        artifacts = main_sweep()

    if not args.skip_validation:
        main_C_analysis(artifacts)
    else:
        print("\n(validation + (C) skipped)")
    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
