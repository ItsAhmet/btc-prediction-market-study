"""Task 1.7 — Metrics & reporting.

Builds a one-call report from a trade ledger (the output of
src.backtest.engine.run). The report includes the spec's required
columns and one emphasis the spec leaves implicit: **the break-even
win rate is computed from the actual cost model in use**, not assumed,
and shown side by side with the achieved win rate. The Wilson 95%
confidence interval is reported on every win-rate number because
Kraken's smaller window count will make its CI visibly wider than
Bitstamp's — that uncertainty must be legible, not hidden behind a
point estimate (per docs/phase_2_plan.md §5).

The report consumes ONLY ledger columns (the LEDGER_COLUMNS schema
fixed in engine.py); it does not re-read windows or recompute
anything from raw data. The ledger is the single source of truth.

Public API
----------
build_report(ledger, strategy, cost_model, source, window_count) -> Report
print_report(report) -> None
save_equity_chart(ledger, report) -> Path
save_markdown(report) -> Path
run_full_report(ledger, ...) -> Report     # orchestrates all of the above

P&L convention assumed by the break-even formula:
  1:1 fair-coin payout (win → +stake, loss → −stake). Matches the
  current engine settlement (Task 1.5). Phase 2 with variable share
  prices will need to update this formula.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

import matplotlib
matplotlib.use("Agg")           # headless backend; no display required
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.stats import norm

REPO_ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = REPO_ROOT / "results"
CHARTS_DIR = RESULTS_DIR / "charts"
REPORTS_DIR = RESULTS_DIR / "reports"


@dataclass
class Report:
    # Identity
    strategy: str
    cost_model: str
    source: str
    window_count: int

    # Volume
    trades: int
    bet_rate: float          # trades / window_count

    # Win rate vs cost bar — THE HEADLINE
    wins: int
    win_rate: float
    win_rate_ci_lo: float    # Wilson 95% lower bound
    win_rate_ci_hi: float    # Wilson 95% upper bound
    break_even_win_rate: float
    edge_vs_breakeven_pp: float    # win_rate − break_even, in percentage points
    cost_bar_cleared: bool         # win_rate > break_even AND ci_lo > break_even
    cost_bar_cleared_pointwise: bool  # win_rate > break_even (without CI check)

    # P&L
    gross_pnl_usd: float
    cost_drag_usd: float
    net_pnl_usd: float
    avg_cost_pct: float            # mean(cost / stake) across trades
    avg_net_pnl_usd: float         # net / trades
    max_drawdown_usd: float        # most-negative peak-to-trough on cumulative net

    # Artifacts
    equity_curve_file: str = ""
    markdown_file: str = ""


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------
def wilson_ci(wins: int, n: int, alpha: float = 0.05) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion (default 95%).

    Better than the normal-approximation interval at small n and near 0/1.
    Returns (lo, hi) clipped to [0, 1].
    """
    if n == 0:
        return 0.0, 0.0
    z = float(norm.ppf(1 - alpha / 2))
    p = wins / n
    z2 = z * z
    denom = 1 + z2 / n
    center = (p + z2 / (2 * n)) / denom
    halfwidth = z * np.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    return max(0.0, center - halfwidth), min(1.0, center + halfwidth)


def break_even_win_rate(ledger: pd.DataFrame) -> float:
    """The win rate at which expected net P&L is zero, given the realised
    cost distribution in this ledger. Assumes 1:1 payout (Phase 1 convention).

    Derivation: E[net] = win_rate*stake + (1-win_rate)*(-stake) − cost
                       = stake*(2*win_rate − 1) − cost
    Setting to zero and solving: win_rate = 0.5 + (cost/stake)/2.
    Uses the per-trade ratio's mean (handles variable stake correctly enough
    for Phase 1's uniform $1 stakes; Phase 2 may need a re-derive for
    variable share prices).
    """
    if len(ledger) == 0:
        return 0.5
    per_trade = ledger["cost_total_usd"] / ledger["stake_usd"]
    return 0.5 + float(per_trade.mean()) / 2


def max_drawdown(net_pnl_series: np.ndarray) -> float:
    """Most-negative peak-to-trough on cumulative net P&L."""
    if len(net_pnl_series) == 0:
        return 0.0
    cum = np.cumsum(net_pnl_series)
    peak = np.maximum.accumulate(cum)
    dd = cum - peak  # always ≤ 0
    return float(dd.min())


# ---------------------------------------------------------------------------
# Build / print / save
# ---------------------------------------------------------------------------
def build_report(
    ledger: pd.DataFrame,
    strategy: str,
    cost_model: str,
    source: str,
    window_count: int,
) -> Report:
    """Compute every metric. Pure: consumes the ledger only. No I/O."""
    n = len(ledger)
    if n == 0:
        return Report(
            strategy=strategy, cost_model=cost_model, source=source,
            window_count=window_count, trades=0, bet_rate=0.0, wins=0,
            win_rate=0.0, win_rate_ci_lo=0.0, win_rate_ci_hi=0.0,
            break_even_win_rate=0.5, edge_vs_breakeven_pp=0.0,
            cost_bar_cleared=False, cost_bar_cleared_pointwise=False,
            gross_pnl_usd=0.0, cost_drag_usd=0.0, net_pnl_usd=0.0,
            avg_cost_pct=0.0, avg_net_pnl_usd=0.0, max_drawdown_usd=0.0,
        )

    wins = int(ledger["won"].sum())
    win_rate = wins / n
    ci_lo, ci_hi = wilson_ci(wins, n)
    breakeven = break_even_win_rate(ledger)
    edge_pp = (win_rate - breakeven) * 100
    gross = float(ledger["gross_pnl_usd"].sum())
    cost = float(ledger["cost_total_usd"].sum())
    net = float(ledger["net_pnl_usd"].sum())
    avg_cost_pct = float((ledger["cost_total_usd"] / ledger["stake_usd"]).mean())
    dd = max_drawdown(ledger["net_pnl_usd"].to_numpy())

    return Report(
        strategy=strategy,
        cost_model=cost_model,
        source=source,
        window_count=window_count,
        trades=n,
        bet_rate=n / window_count if window_count else 0.0,
        wins=wins,
        win_rate=win_rate,
        win_rate_ci_lo=ci_lo,
        win_rate_ci_hi=ci_hi,
        break_even_win_rate=breakeven,
        edge_vs_breakeven_pp=edge_pp,
        # cost_bar_cleared (strict): even the lower CI bound clears break-even.
        cost_bar_cleared=ci_lo > breakeven,
        # cost_bar_cleared_pointwise: point estimate clears, CI may straddle.
        cost_bar_cleared_pointwise=win_rate > breakeven,
        gross_pnl_usd=gross,
        cost_drag_usd=cost,
        net_pnl_usd=net,
        avg_cost_pct=avg_cost_pct,
        avg_net_pnl_usd=net / n,
        max_drawdown_usd=dd,
    )


def print_report(r: Report) -> None:
    head = f"  {r.strategy}  |  cost_model={r.cost_model}  |  source={r.source}"
    print()
    print("=" * 72)
    print(head)
    print("=" * 72)
    print(f"  windows considered:   {r.window_count:>12,}")
    print(f"  trades placed:        {r.trades:>12,}     bet rate: {r.bet_rate*100:>6.2f}%")
    print()
    print(f"  win rate:             {r.win_rate*100:>8.4f}%  "
          f"CI95 [{r.win_rate_ci_lo*100:.4f}%, {r.win_rate_ci_hi*100:.4f}%]")
    print(f"  break-even (after costs): {r.break_even_win_rate*100:>8.4f}%   "
          f"(avg cost {r.avg_cost_pct*100:.2f}%/trade)")
    sign = "+" if r.edge_vs_breakeven_pp >= 0 else ""
    print(f"  edge vs break-even:   {sign}{r.edge_vs_breakeven_pp:>7.4f}pp")
    # The headline verdict — built from the CI, not the point estimate.
    if r.cost_bar_cleared:
        verdict = "CLEARS cost bar (CI lower bound > break-even)"
    elif r.cost_bar_cleared_pointwise:
        verdict = "POINT > break-even but CI straddles it (inconclusive)"
    else:
        verdict = "DOES NOT clear cost bar (net loss expected)"
    print(f"  verdict:              {verdict}")
    print()
    print(f"  gross P&L:            ${r.gross_pnl_usd:>+15,.2f}")
    print(f"  cost drag:            ${r.cost_drag_usd:>+15,.2f}")
    print(f"  net P&L:              ${r.net_pnl_usd:>+15,.2f}     "
          f"(avg ${r.avg_net_pnl_usd*100:+.4f}¢/trade)")
    print(f"  max drawdown (USD):   ${r.max_drawdown_usd:>+15,.2f}")
    if r.equity_curve_file:
        print(f"  equity curve:         {r.equity_curve_file}")
    if r.markdown_file:
        print(f"  report markdown:      {r.markdown_file}")


def save_equity_chart(
    ledger: pd.DataFrame, report: Report, out_dir: Optional[Path] = None
) -> Path:
    """Save the equity curve (cumulative net P&L over time) to results/charts/.

    Returns the path written; mutates report.equity_curve_file as a side effect
    for downstream use.
    """
    out_dir = out_dir or CHARTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    if len(ledger) == 0:
        return out_dir / "empty.txt"

    cum_net = ledger["net_pnl_usd"].cumsum()
    ts = pd.to_datetime(ledger["start_ts"], unit="s", utc=True)
    fig, ax = plt.subplots(figsize=(12, 5))
    ax.plot(ts, cum_net, linewidth=1.0)
    ax.axhline(0, color="black", alpha=0.4, linestyle="--", linewidth=0.8)
    ax.set_title(
        f"Equity curve — {report.strategy} / {report.cost_model} / {report.source}"
        f"   |   {report.trades:,} trades, net ${report.net_pnl_usd:+,.0f}"
    )
    ax.set_xlabel("UTC")
    ax.set_ylabel("Cumulative net P&L (USD)")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    name = f"{report.strategy}_{report.cost_model}_{report.source}_equity.png"
    out = out_dir / name
    fig.savefig(out, dpi=100)
    plt.close(fig)
    report.equity_curve_file = str(out.relative_to(REPO_ROOT))
    return out


def save_markdown(report: Report, out_dir: Optional[Path] = None) -> Path:
    """Save a Markdown rendering of the report (a regeneratable artifact)."""
    out_dir = out_dir or REPORTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"{report.strategy}_{report.cost_model}_{report.source}.md"
    out = out_dir / name
    r = report
    sign = "+" if r.edge_vs_breakeven_pp >= 0 else ""
    if r.cost_bar_cleared:
        verdict = "✅ CLEARS cost bar (CI lower bound > break-even)"
    elif r.cost_bar_cleared_pointwise:
        verdict = "⚠️ POINT > break-even but CI straddles it (inconclusive)"
    else:
        verdict = "❌ DOES NOT clear cost bar (net loss expected)"
    md = f"""# {r.strategy} — {r.cost_model} cost model — {r.source}

Windows considered: **{r.window_count:,}**  ·  Trades placed: **{r.trades:,}**  ·  Bet rate: **{r.bet_rate*100:.2f}%**

## Win rate vs cost bar (the headline)

| Metric | Value |
|---|---|
| Win rate | **{r.win_rate*100:.4f}%** |
| Wilson 95% CI | [{r.win_rate_ci_lo*100:.4f}%, {r.win_rate_ci_hi*100:.4f}%] |
| Break-even (computed from realised costs) | {r.break_even_win_rate*100:.4f}% |
| Edge vs break-even | {sign}{r.edge_vs_breakeven_pp:.4f} pp |
| Verdict | {verdict} |
| Avg cost per trade | {r.avg_cost_pct*100:.2f}% |

## P&L

| Metric | Value |
|---|---|
| Gross P&L | ${r.gross_pnl_usd:+,.2f} |
| Cost drag | ${r.cost_drag_usd:+,.2f} |
| Net P&L | **${r.net_pnl_usd:+,.2f}** |
| Avg net per trade | ${r.avg_net_pnl_usd*100:+.4f}¢ |
| Max drawdown | ${r.max_drawdown_usd:+,.2f} |

## Artifacts

- Equity curve: `{r.equity_curve_file}`
"""
    out.write_text(md)
    report.markdown_file = str(out.relative_to(REPO_ROOT))
    return out


def run_full_report(
    ledger: pd.DataFrame,
    strategy: str,
    cost_model: str,
    source: str,
    window_count: int,
    save_artifacts: bool = True,
) -> Report:
    """Build the report, save the chart + markdown, print the summary."""
    r = build_report(ledger, strategy, cost_model, source, window_count)
    if save_artifacts:
        save_equity_chart(ledger, r)
        save_markdown(r)
    print_report(r)
    return r
