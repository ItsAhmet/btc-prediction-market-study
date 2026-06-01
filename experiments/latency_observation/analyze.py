"""experiments/latency_observation/analyze.py — post-session analysis.

SCOPE-LOCK — READ-ONLY, NO TRADING, NO AUTH:
  - This module READS one finished session CSV from data/ and writes
    chart + report artifacts to results/.
  - It opens no sockets, makes no HTTP calls, places no orders, signs
    no messages, touches no wallet / key / chain.
  - Pure offline analysis.

What it produces (all written to results/<session_id>/):
  - three_panel.png       — Coinbase spot + Polymarket mid + lag, full session
  - lag_distribution.png  — histogram of lag durations after meaningful CB moves
  - lag_vs_move.png       — scatter of (CB 60s move %) vs (PM lag seconds)
  - hourly_breakdown.png  — lag distribution per hour-of-day (if session > 1h)
  - summary.md            — short markdown report with median / p90 / p99 lag

NON-GOAL: this script measures the lag opportunity and writes findings; it
does NOT claim the lag is capturable. Capture would require infrastructure
this experiment doesn't test for and doesn't pretend to have.

Lag definition (same as live_dashboard.py):
  lag(T) = age_pm_focal − age_cb_meaningful
  where 'meaningful' Coinbase move = price change > MEANINGFUL_MOVE_PCT
  versus price MEANINGFUL_LOOKBACK_S earlier.
  Positive & growing = Polymarket's order book is stale relative to a
  recent meaningful spot move.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

EXP_DIR = Path(__file__).resolve().parent
DATA_DIR = EXP_DIR / "data"
RESULTS_DIR = EXP_DIR / "results"
ACTIVE_MARKETS = EXP_DIR / "active_markets.json"

MEANINGFUL_MOVE_PCT = 0.0005      # 0.05% — historical "meaningful move" used by the focal-asset analyses
MEANINGFUL_LOOKBACK_S = 60        # compare to 60s earlier (shared lookback)

# Baseline-vs-triggered comparison (the headline of every session report).
# Without a control, "PM mid takes 30s to move 1¢ after a CB move" is
# indistinguishable from "PM mid takes 30s to move 1¢ regardless." We need
# matched-count distributions under two clearly-separated conditions:
#   TRIGGERED:  |CB move over prior 60s| > 0.1%   — proposed-mechanism candidates
#   BASELINE:   |CB move over prior 60s| < 0.02%  — effectively flat (control)
# If triggered median lag is meaningfully larger than baseline median (e.g. ≥ 2×),
# the proposed stale-order-book mechanism is visible at this scale. If the
# two distributions overlap, the mechanism is not visible in this data —
# Polymarket is simply slow regardless of what BTC does.
TRIGGERED_MOVE_PCT = 0.001        # 0.1%
BASELINE_MOVE_PCT  = 0.0002       # 0.02%
BASELINE_SAMPLE_SEED = 42         # reproducibility for baseline sub-sampling


def load_session(session_id: str) -> tuple[pd.DataFrame, Path]:
    name = session_id if session_id.endswith(".csv") else f"{session_id}.csv"
    path = DATA_DIR / name
    if not path.exists():
        print(f"ERROR: session CSV not found: {path}")
        sys.exit(2)
    df = pd.read_csv(path)
    return df, path


def pick_focal_asset_from_session(df: pd.DataFrame) -> str | None:
    """Pick the Polymarket asset_id with the most observations — that's
    the focal market for the bulk of the lag analysis."""
    pm = df[df["source"] == "polymarket"]
    if pm.empty:
        return None
    counts = pm["token_id"].value_counts()
    return str(counts.index[0]) if len(counts) else None


def find_meaningful_cb_moves(cb_t: np.ndarray, cb_p: np.ndarray) -> np.ndarray:
    """Times at which Coinbase price moved meaningfully vs MEANINGFUL_LOOKBACK_S ago."""
    return _times_where_move_in(cb_t, cb_p, MEANINGFUL_MOVE_PCT, +1, MEANINGFUL_LOOKBACK_S)


def _times_where_move_in(
    cb_t: np.ndarray, cb_p: np.ndarray, threshold: float, sign: int,
    lookback_s: float = MEANINGFUL_LOOKBACK_S,
) -> np.ndarray:
    """Coinbase ticker times where |move in prior lookback_s| compares to
    threshold with `sign` direction (sign=+1 → strictly greater than;
    sign=-1 → strictly less than)."""
    out = []
    for i in range(len(cb_t)):
        T = cb_t[i]
        past_mask = cb_t <= T - lookback_s
        if not past_mask.any():
            continue
        past_p = cb_p[past_mask][-1]
        pct = abs(cb_p[i] - past_p) / past_p
        if (sign > 0 and pct > threshold) or (sign < 0 and pct < threshold):
            out.append(T)
    return np.asarray(out, dtype=np.float64)


def find_triggered_times(cb_t: np.ndarray, cb_p: np.ndarray) -> np.ndarray:
    """Coinbase ticker times where |move over prior 60s| > TRIGGERED_MOVE_PCT (0.1%)."""
    return _times_where_move_in(cb_t, cb_p, TRIGGERED_MOVE_PCT, +1)


def find_baseline_times(
    cb_t: np.ndarray, cb_p: np.ndarray,
    n_sample: int | None = None,
    seed: int = BASELINE_SAMPLE_SEED,
) -> np.ndarray:
    """Coinbase ticker times where |move over prior 60s| < BASELINE_MOVE_PCT (0.02%).
    If n_sample is given and we have more baseline candidates than that, take a
    deterministic random sub-sample so the control's count matches the triggered
    count (matched comparison)."""
    arr = _times_where_move_in(cb_t, cb_p, BASELINE_MOVE_PCT, -1)
    if n_sample is not None and len(arr) > n_sample:
        rng = np.random.RandomState(seed)
        idx = rng.choice(len(arr), size=n_sample, replace=False)
        arr = np.sort(arr[idx])
    return arr


def compute_lag_after_moves(cb_meaningful: np.ndarray, pm_t: np.ndarray) -> np.ndarray:
    """For each meaningful Coinbase move, how long did Polymarket take to
    update its midprice afterwards? Returns seconds.

    If Polymarket never updates after the move within the session, returns
    inf for that move (truncated for plotting downstream)."""
    out = []
    for t_move in cb_meaningful:
        future_pm = pm_t[pm_t > t_move]
        if len(future_pm) == 0:
            out.append(np.inf)
        else:
            out.append(float(future_pm[0] - t_move))
    return np.asarray(out, dtype=np.float64)


def compute_cb_move_pct(cb_t: np.ndarray, cb_p: np.ndarray, move_times: np.ndarray) -> np.ndarray:
    """Magnitude of each meaningful CB move (in pct), measured against
    the price MEANINGFUL_LOOKBACK_S earlier."""
    out = []
    for t in move_times:
        idx_now = np.searchsorted(cb_t, t, side="right") - 1
        p_now = cb_p[idx_now]
        past_mask = cb_t <= t - MEANINGFUL_LOOKBACK_S
        if not past_mask.any():
            out.append(np.nan)
            continue
        p_past = cb_p[past_mask][-1]
        out.append(100.0 * (p_now - p_past) / p_past)
    return np.asarray(out, dtype=np.float64)


def panel_three(
    out_dir: Path,
    cb: pd.DataFrame,
    pm_focal: pd.DataFrame,
    cb_meaningful: np.ndarray,
    session_label: str,
) -> Path:
    fig, axes = plt.subplots(3, 1, figsize=(13, 8), sharex=True)
    if not cb.empty:
        axes[0].plot(cb["local_s"], cb["price"], linewidth=0.9)
    axes[0].set_ylabel("BTC/USD ($)")
    axes[0].set_title(f"Coinbase BTC/USD spot — full session ({session_label})", fontsize=10)
    axes[0].grid(alpha=0.3)

    if not pm_focal.empty:
        axes[1].step(pm_focal["local_s"], pm_focal["mid"], linewidth=0.9, where="post")
    axes[1].set_ylabel("Polymarket Up mid")
    axes[1].set_title("Polymarket Up midprice (focal asset)", fontsize=10)
    axes[1].grid(alpha=0.3)

    if not cb.empty and not pm_focal.empty:
        cb_t = cb["local_s"].to_numpy()
        pm_t = pm_focal["local_s"].to_numpy()
        T_max = int(max(cb_t.max(), pm_t.max())) + 1
        grid = np.arange(0, T_max, 1.0)
        lag = np.empty_like(grid)
        for i, T in enumerate(grid):
            past_meaningful = cb_meaningful[cb_meaningful <= T]
            age_cb = (T - past_meaningful[-1]) if len(past_meaningful) else np.nan
            past_pm = pm_t[pm_t <= T]
            age_pm = (T - past_pm[-1]) if len(past_pm) else np.nan
            lag[i] = age_pm - age_cb if (np.isfinite(age_pm) and np.isfinite(age_cb)) else np.nan
        axes[2].step(grid, lag, linewidth=0.9, where="post")
        axes[2].axhline(0, color="black", linewidth=0.5, linestyle=":")
    axes[2].set_ylabel("lag (s)")
    axes[2].set_xlabel("seconds since session start")
    axes[2].set_title("Lag = age(Polymarket mid) − age(Coinbase meaningful move) — positive & growing = stale", fontsize=10)
    axes[2].grid(alpha=0.3)

    fig.tight_layout()
    out = out_dir / "three_panel.png"
    fig.savefig(out, dpi=120)
    plt.close(fig)
    return out


def panel_lag_distribution(out_dir: Path, lag_after_moves: np.ndarray) -> tuple[Path, dict]:
    finite = lag_after_moves[np.isfinite(lag_after_moves)]
    fig, ax = plt.subplots(figsize=(10, 4.5))
    if len(finite):
        ax.hist(np.clip(finite, 0, 30), bins=60)
        ax.set_xlabel("seconds until Polymarket midprice updates after meaningful CB move (clip at 30 s)")
        ax.set_ylabel("count")
        med = float(np.median(finite))
        p90 = float(np.percentile(finite, 90))
        p99 = float(np.percentile(finite, 99))
        for p, label in ((med, "median"), (p90, "p90"), (p99, "p99")):
            if p <= 30:
                ax.axvline(p, color="red", linewidth=0.7, linestyle="--")
                ax.text(p, ax.get_ylim()[1] * 0.9, f" {label}={p:.2f}s", color="red", fontsize=8)
    ax.set_title("Polymarket lag after meaningful Coinbase moves", fontsize=10)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    out = out_dir / "lag_distribution.png"
    fig.savefig(out, dpi=120)
    plt.close(fig)
    stats = {
        "n_meaningful_moves": int(len(lag_after_moves)),
        "n_with_pm_update": int(len(finite)),
        "median_lag_s": float(np.median(finite)) if len(finite) else None,
        "p90_lag_s": float(np.percentile(finite, 90)) if len(finite) else None,
        "p99_lag_s": float(np.percentile(finite, 99)) if len(finite) else None,
        "max_lag_s": float(np.max(finite)) if len(finite) else None,
    }
    return out, stats


def panel_lag_vs_move(out_dir: Path, move_pct: np.ndarray, lag_after_moves: np.ndarray) -> Path:
    fig, ax = plt.subplots(figsize=(10, 5))
    mask = np.isfinite(lag_after_moves) & np.isfinite(move_pct)
    if mask.any():
        ax.scatter(np.abs(move_pct[mask]), np.clip(lag_after_moves[mask], 0, 30), s=10, alpha=0.5)
    ax.set_xlabel("|Coinbase 60s move| (%)")
    ax.set_ylabel("lag until Polymarket updates (s, clipped at 30)")
    ax.set_title("Does lag scale with move size?", fontsize=10)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    out = out_dir / "lag_vs_move.png"
    fig.savefig(out, dpi=120)
    plt.close(fig)
    return out


def panel_hourly_breakdown(
    out_dir: Path, session_start_utc_ns: int, cb_meaningful_local_s: np.ndarray,
    lag_after_moves: np.ndarray,
) -> Path | None:
    if len(cb_meaningful_local_s) == 0:
        return None
    # session_start_utc_ns is the UTC ns at the session start row (we use it as
    # an approximate anchor — local_s is seconds since session start).
    # We bin by (hour-of-day in UTC).
    session_start_utc = datetime.fromtimestamp(session_start_utc_ns / 1e9, tz=timezone.utc)
    hours = ((session_start_utc.hour * 3600 + cb_meaningful_local_s) // 3600 % 24).astype(int)
    if len(np.unique(hours)) < 2:
        return None  # entire session in one hour-of-day bucket
    finite_mask = np.isfinite(lag_after_moves)
    fig, ax = plt.subplots(figsize=(10, 4.5))
    by_hour = {}
    for h in np.unique(hours):
        sel = (hours == h) & finite_mask
        if sel.any():
            by_hour[int(h)] = lag_after_moves[sel]
    if not by_hour:
        plt.close(fig)
        return None
    positions = sorted(by_hour.keys())
    data = [by_hour[h] for h in positions]
    ax.boxplot(data, positions=positions, widths=0.7, showfliers=False)
    ax.set_xlabel("hour of day (UTC)")
    ax.set_ylabel("lag (s)")
    ax.set_title("Lag by hour-of-day", fontsize=10)
    ax.grid(alpha=0.3, axis="y")
    fig.tight_layout()
    out = out_dir / "hourly_breakdown.png"
    fig.savefig(out, dpi=120)
    plt.close(fig)
    return out


def compute_lag_to_next_event_all_assets(
    df: pd.DataFrame, cb_meaningful: np.ndarray
) -> dict[str, np.ndarray]:
    """For every Polymarket asset_id, compute the lag (sec) until the next
    event for that asset following each meaningful Coinbase move. Returns
    {asset_id: ndarray of lags (finite only)}."""
    out: dict[str, np.ndarray] = {}
    pm = df[df["source"] == "polymarket"]
    if pm.empty or len(cb_meaningful) == 0:
        return out
    for asset_id, sub in pm.groupby("token_id"):
        pm_t = sub["local_s"].to_numpy()
        lags = []
        for t_move in cb_meaningful:
            future = pm_t[pm_t > t_move]
            if len(future):
                lags.append(float(future[0] - t_move))
        if lags:
            out[str(asset_id)] = np.asarray(lags, dtype=np.float64)
    return out


def compute_directional_response_lag_all_assets(
    df: pd.DataFrame,
    cb_t: np.ndarray,
    cb_p: np.ndarray,
    cb_meaningful: np.ndarray,
    tick_threshold: float = 0.01,
) -> dict[str, np.ndarray]:
    """For each asset, after each meaningful CB move, how long until that
    asset's midprice moves by >= `tick_threshold` (default 1¢) in ABSOLUTE
    terms relative to the mid AT the moment of the CB move.

    This is the more meaningful "did Polymarket respond" measure than
    time-to-next-event — the latter is dominated by PM's high message rate
    regardless of whether the price actually changed.

    Returns {asset_id: ndarray of lags (sec), with `inf` where no response
    was observed within the session}."""
    out: dict[str, np.ndarray] = {}
    pm = df[df["source"] == "polymarket"].copy()
    if pm.empty or len(cb_meaningful) == 0:
        return out
    pm["bid_f"] = pd.to_numeric(pm["bid"], errors="coerce")
    pm["ask_f"] = pd.to_numeric(pm["ask"], errors="coerce")
    pm["mid"] = (pm["bid_f"] + pm["ask_f"]) / 2.0
    pm = pm.dropna(subset=["mid"])
    for asset_id, sub in pm.groupby("token_id"):
        sub = sub.sort_values("local_s")
        pm_t = sub["local_s"].to_numpy()
        pm_mid = sub["mid"].to_numpy()
        if len(pm_t) < 2:
            continue
        lags = []
        for t_move in cb_meaningful:
            past_mask = pm_t <= t_move
            if not past_mask.any():
                continue
            mid_at_move = pm_mid[past_mask][-1]
            future_mask = pm_t > t_move
            if not future_mask.any():
                lags.append(np.inf)
                continue
            future_t = pm_t[future_mask]
            future_mid = pm_mid[future_mask]
            crossed = np.where(np.abs(future_mid - mid_at_move) >= tick_threshold)[0]
            if len(crossed):
                lags.append(float(future_t[crossed[0]] - t_move))
            else:
                lags.append(np.inf)
        if lags:
            out[str(asset_id)] = np.asarray(lags, dtype=np.float64)
    return out


def panel_per_asset_lag(
    out_dir: Path,
    per_asset_lags: dict[str, np.ndarray],
    title: str,
    filename: str,
) -> Path:
    """Box plot of lag distribution per asset, one box per asset."""
    fig, ax = plt.subplots(figsize=(12, 5))
    if per_asset_lags:
        items = sorted(per_asset_lags.items(), key=lambda kv: -len(kv[1]))
        labels = [f"{aid[:10]}...\nn={len(lags[np.isfinite(lags)])}" for aid, lags in items]
        data = [np.clip(lags[np.isfinite(lags)], 0, 60) for _, lags in items]
        if any(len(d) > 0 for d in data):
            ax.boxplot(data, labels=labels, showfliers=True, widths=0.6)
    ax.set_ylabel("lag (s, clipped at 60)")
    ax.set_title(title, fontsize=10)
    ax.grid(alpha=0.3, axis="y")
    fig.tight_layout()
    out = out_dir / filename
    fig.savefig(out, dpi=120)
    plt.close(fig)
    return out


def panel_baseline_vs_triggered_overlay(
    out_dir: Path,
    baseline_pooled: np.ndarray,
    triggered_pooled: np.ndarray,
    triggered_pct: float,
    baseline_pct: float,
    clip_seconds: float = 60.0,
) -> tuple[Path, dict]:
    """THE headline plot. Overlaid histograms of baseline vs triggered
    directional response lag (time until PM mid moves ≥ 1¢ after each
    trigger time). If the two distributions overlap, the proposed
    Coinbase-triggered lag mechanism is not visible in this data.
    """
    bs_f = baseline_pooled[np.isfinite(baseline_pooled)]
    tr_f = triggered_pooled[np.isfinite(triggered_pooled)]
    fig, ax = plt.subplots(figsize=(12, 5.5))
    bins = np.linspace(0, clip_seconds, 60)
    if len(bs_f):
        ax.hist(
            np.clip(bs_f, 0, clip_seconds), bins=bins, alpha=0.55,
            color="steelblue", edgecolor="steelblue",
            label=f"baseline  |CB move|<{baseline_pct*100:.2f}%   "
                  f"n={len(bs_f):,}  median={np.median(bs_f):.2f}s",
        )
    if len(tr_f):
        ax.hist(
            np.clip(tr_f, 0, clip_seconds), bins=bins, alpha=0.55,
            color="firebrick", edgecolor="firebrick",
            label=f"triggered  |CB move|>{triggered_pct*100:.2f}%   "
                  f"n={len(tr_f):,}  median={np.median(tr_f):.2f}s",
        )
    ax.set_xlabel(f"time until PM mid moves ≥ 1¢ (seconds, clipped at {clip_seconds:.0f})")
    ax.set_ylabel("count")
    ax.set_title(
        "BASELINE vs TRIGGERED — Polymarket directional response lag\n"
        "If the two distributions overlap, no Coinbase-triggered lag mechanism is visible at this scale.",
        fontsize=10,
    )
    ax.legend(loc="upper right", fontsize=9)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    out = out_dir / "headline_baseline_vs_triggered.png"
    fig.savefig(out, dpi=120)
    plt.close(fig)

    stats = {
        "n_triggered_pairs":   int(len(triggered_pooled)),
        "n_triggered_finite":  int(len(tr_f)),
        "n_baseline_pairs":    int(len(baseline_pooled)),
        "n_baseline_finite":   int(len(bs_f)),
        "median_triggered_s":  float(np.median(tr_f)) if len(tr_f) else None,
        "median_baseline_s":   float(np.median(bs_f)) if len(bs_f) else None,
        "p90_triggered_s":     float(np.percentile(tr_f, 90)) if len(tr_f) else None,
        "p90_baseline_s":      float(np.percentile(bs_f, 90)) if len(bs_f) else None,
        "p99_triggered_s":     float(np.percentile(tr_f, 99)) if len(tr_f) else None,
        "p99_baseline_s":      float(np.percentile(bs_f, 99)) if len(bs_f) else None,
    }
    if stats["median_triggered_s"] and stats["median_baseline_s"]:
        stats["median_ratio_t_over_b"] = stats["median_triggered_s"] / stats["median_baseline_s"]
    else:
        stats["median_ratio_t_over_b"] = None
    return out, stats


def panel_pooled_lag_histogram(
    out_dir: Path,
    per_asset_lags: dict[str, np.ndarray],
    title: str,
    filename: str,
    clip_seconds: float = 30.0,
) -> tuple[Path, dict]:
    """Pool all (move, asset) lag values across the whole CSV; histogram + stats."""
    pooled = np.concatenate(list(per_asset_lags.values())) if per_asset_lags else np.asarray([])
    finite = pooled[np.isfinite(pooled)]
    fig, ax = plt.subplots(figsize=(10, 4.5))
    if len(finite):
        ax.hist(np.clip(finite, 0, clip_seconds), bins=60)
        for p, label in (
            (float(np.median(finite)), "median"),
            (float(np.percentile(finite, 90)), "p90"),
            (float(np.percentile(finite, 99)), "p99"),
        ):
            if p <= clip_seconds:
                ax.axvline(p, color="red", linewidth=0.7, linestyle="--")
                ax.text(p, ax.get_ylim()[1] * 0.9, f" {label}={p:.3f}s",
                        color="red", fontsize=8)
    ax.set_xlabel(f"lag (s, clipped at {clip_seconds:.0f})")
    ax.set_ylabel("count")
    ax.set_title(title, fontsize=10)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    out = out_dir / filename
    fig.savefig(out, dpi=120)
    plt.close(fig)
    stats = {
        "n_pairs_total": int(len(pooled)),
        "n_pairs_finite": int(len(finite)),
        "median_s": float(np.median(finite)) if len(finite) else None,
        "p50_s": float(np.percentile(finite, 50)) if len(finite) else None,
        "p90_s": float(np.percentile(finite, 90)) if len(finite) else None,
        "p99_s": float(np.percentile(finite, 99)) if len(finite) else None,
        "max_s": float(np.max(finite)) if len(finite) else None,
    }
    return out, stats


def write_summary_md(out_dir: Path, session_label: str, focal_asset_id: str,
                     n_cb: int, n_pm_focal: int, duration_min: float,
                     stats: dict, biggest_gap_cents: float | None,
                     biggest_gap_seconds: float | None,
                     pooled_event_stats: dict | None = None,
                     pooled_directional_stats: dict | None = None,
                     n_assets: int | None = None,
                     bvt_stats: dict | None = None) -> Path:
    out = out_dir / "summary.md"
    L = [
        f"# Latency-observation session — {session_label}\n",
        "\n*Exploratory / measurement only. Not Gate-2 evidence. Not a profitability claim.*\n",
    ]
    # HEADLINE — baseline vs triggered. If this is present, it goes FIRST.
    if bvt_stats:
        L.extend([
            "\n## Headline — baseline vs triggered (the experiment's actual question)\n",
            "Time until Polymarket midprice moves ≥ 1¢ after each Coinbase ticker time,\n"
            "split by whether Coinbase was volatile or flat in the prior 60s.\n",
            "\n| metric | baseline (|CB|<0.02%) | triggered (|CB|>0.10%) | ratio T/B |\n",
            "|---|---|---|---|\n",
            f"| n pairs (move × asset) | {bvt_stats.get('n_baseline_pairs', 0):,} | "
            f"{bvt_stats.get('n_triggered_pairs', 0):,} | — |\n",
            f"| n with PM ≥1¢ response | {bvt_stats.get('n_baseline_finite', 0):,} | "
            f"{bvt_stats.get('n_triggered_finite', 0):,} | — |\n",
            f"| **median (s)** | {bvt_stats.get('median_baseline_s')!r} | "
            f"{bvt_stats.get('median_triggered_s')!r} | "
            f"{bvt_stats.get('median_ratio_t_over_b')!r} |\n",
            f"| p90 (s) | {bvt_stats.get('p90_baseline_s')!r} | "
            f"{bvt_stats.get('p90_triggered_s')!r} | — |\n",
            f"| p99 (s) | {bvt_stats.get('p99_baseline_s')!r} | "
            f"{bvt_stats.get('p99_triggered_s')!r} | — |\n",
            "\nVerdict heuristic (ratio of triggered-median to baseline-median):\n"
            "- **ratio ≥ 2.0:** proposed stale-order-book mechanism visible at this scale.\n"
            "- **ratio < 1.5:** mechanism not visible; Polymarket is slow regardless of BTC.\n"
            "- **between:** ambiguous; needs more data or a higher trigger threshold.\n"
            "\nThe headline figure is `headline_baseline_vs_triggered.png` — overlaid\n"
            "histograms of the two distributions.\n",
        ])
    L.extend([
        "\n## Counts\n",
        f"- Duration:                {duration_min:.1f} minutes\n",
        f"- Coinbase ticker rows:    {n_cb:,}\n",
        f"- Polymarket focal rows:   {n_pm_focal:,}  (asset_id: `{focal_asset_id[:24]}...`)\n",
        f"- Polymarket assets seen:  {n_assets or '?'}\n",
        f"- Meaningful CB moves (>= {MEANINGFUL_MOVE_PCT*100:.2f}% in {MEANINGFUL_LOOKBACK_S}s): {stats.get('n_meaningful_moves', 0):,}\n",
        f"- Of those, focal PM update did follow within the session: {stats.get('n_with_pm_update', 0):,}\n",
        "\n## Focal-asset lag: time to next PM event after meaningful CB move (seconds)\n",
        f"- Median: {stats.get('median_lag_s')!r}\n",
        f"- p90:    {stats.get('p90_lag_s')!r}\n",
        f"- p99:    {stats.get('p99_lag_s')!r}\n",
        f"- Max:    {stats.get('max_lag_s')!r}\n",
    ])
    if pooled_event_stats:
        L.extend([
            "\n## All assets pooled — time to next PM event (seconds)\n",
            "Time-to-next-event is dominated by Polymarket's high message rate and is\n",
            "more a measure of arrival rate than of price-response. Reported for context.\n\n",
            f"- N (move × asset) pairs: {pooled_event_stats.get('n_pairs_total', 0):,}\n",
            f"- Median: {pooled_event_stats.get('median_s')!r}\n",
            f"- p90:    {pooled_event_stats.get('p90_s')!r}\n",
            f"- p99:    {pooled_event_stats.get('p99_s')!r}\n",
            f"- Max:    {pooled_event_stats.get('max_s')!r}\n",
        ])
    if pooled_directional_stats:
        L.extend([
            "\n## All assets pooled — time until PM midprice MOVES >= 1¢ after meaningful CB move (seconds)\n",
            "This is the meaningful 'did Polymarket respond' measure. A short median here\n",
            "with positive Coinbase moves and matching Polymarket Up-side moves would be\n",
            "consistent with Polymarket tracking Coinbase. A long tail or systematic delay\n",
            "would be the lag mechanism becoming visible.\n\n",
            f"- N (move × asset) pairs: {pooled_directional_stats.get('n_pairs_total', 0):,}\n",
            f"- Of those, PM mid did move ≥ 1¢ before session end: {pooled_directional_stats.get('n_pairs_finite', 0):,}\n",
            f"- Median: {pooled_directional_stats.get('median_s')!r}\n",
            f"- p90:    {pooled_directional_stats.get('p90_s')!r}\n",
            f"- p99:    {pooled_directional_stats.get('p99_s')!r}\n",
            f"- Max (finite): {pooled_directional_stats.get('max_s')!r}\n",
        ])
    if biggest_gap_cents is not None and biggest_gap_seconds is not None:
        L.append(
            f"\n## Plain-language summary\n\n"
            f"Across {duration_min:.0f} minutes of observation, the Polymarket order book "
            f"lagged Coinbase by a median of {stats.get('median_lag_s'):.2f}s during meaningful "
            f"BTC moves; p99 lag was {stats.get('p99_lag_s'):.2f}s. The largest observed gap was "
            f"{biggest_gap_cents:.1f}¢ in Up-mid persisting {biggest_gap_seconds:.1f}s after a "
            f"meaningful spot move.\n"
        )
    L.append(
        "\n## Reminder\n\n"
        "This measures the lag opportunity, not the ability to capture it. Capturing\n"
        "would require infrastructure (low-latency co-located connectivity,\n"
        "kernel-bypass networking, sub-millisecond order routing) that this experiment\n"
        "does not have and does not pretend to test.\n"
    )
    out.write_text("".join(L))
    return out


def estimate_biggest_pm_gap(
    cb_meaningful: np.ndarray, cb_t: np.ndarray, cb_p: np.ndarray,
    pm_t: np.ndarray, pm_mid: np.ndarray,
) -> tuple[float, float] | None:
    """For each meaningful CB move, find the largest |PM mid change| that
    happened up to the next PM update, and the time it took.

    Returns (max_gap_cents, time_seconds) or None if nothing measurable."""
    if len(cb_meaningful) == 0 or len(pm_t) == 0:
        return None
    biggest_cents = 0.0
    biggest_seconds = 0.0
    for t_move in cb_meaningful:
        future_idx = np.searchsorted(pm_t, t_move, side="right")
        if future_idx == 0 or future_idx >= len(pm_t):
            continue
        last_pre = future_idx - 1
        pm_pre = pm_mid[last_pre]
        pm_post = pm_mid[future_idx]
        gap_cents = abs(pm_post - pm_pre) * 100.0  # 0.01 unit = 1¢
        gap_seconds = float(pm_t[future_idx] - t_move)
        if gap_cents > biggest_cents:
            biggest_cents = gap_cents
            biggest_seconds = gap_seconds
    if biggest_cents == 0.0:
        return None
    return biggest_cents, biggest_seconds


def main() -> int:
    parser = argparse.ArgumentParser(description="Post-session analysis — read-only.")
    parser.add_argument("--session", required=True,
                        help="session id (e.g. session_20260601T020900Z)")
    args = parser.parse_args()

    df, csv_path = load_session(args.session)
    session_label = csv_path.stem
    out_dir = RESULTS_DIR / session_label
    out_dir.mkdir(parents=True, exist_ok=True)

    df["local_s"] = (df["local_ns"] - df["local_ns"].min()) / 1e9
    duration_min = float(df["local_s"].max() / 60.0)
    session_start_utc_ns = int(df["local_ns"].min())

    cb = df[(df["source"] == "coinbase") & (df["event_type"] == "ticker")].copy()
    cb["price"] = pd.to_numeric(cb["price"], errors="coerce")
    cb = cb.dropna(subset=["price"]).reset_index(drop=True)

    focal_asset_id = pick_focal_asset_from_session(df) or ""
    pm = df[(df["source"] == "polymarket") & (df["token_id"] == focal_asset_id)].copy()
    pm["bid"] = pd.to_numeric(pm["bid"], errors="coerce")
    pm["ask"] = pd.to_numeric(pm["ask"], errors="coerce")
    pm["mid"] = (pm["bid"] + pm["ask"]) / 2.0
    pm = pm.dropna(subset=["mid"]).reset_index(drop=True)

    cb_t = cb["local_s"].to_numpy()
    cb_p = cb["price"].to_numpy()
    cb_meaningful = find_meaningful_cb_moves(cb_t, cb_p)
    pm_t = pm["local_s"].to_numpy()
    pm_mid = pm["mid"].to_numpy()

    lag_after = compute_lag_after_moves(cb_meaningful, pm_t)
    move_pct = compute_cb_move_pct(cb_t, cb_p, cb_meaningful)

    panel_three(out_dir, cb, pm.rename(columns={"mid": "mid"}), cb_meaningful, session_label)
    _, stats = panel_lag_distribution(out_dir, lag_after)
    panel_lag_vs_move(out_dir, move_pct, lag_after)
    if duration_min >= 60:
        panel_hourly_breakdown(out_dir, session_start_utc_ns, cb_meaningful, lag_after)

    # Baseline-vs-triggered comparison — THE headline of every session report.
    # Without this control, lag stats are indistinguishable from PM's baseline
    # quote rate. The triggered set is the proposed-mechanism candidates; the
    # baseline set is the matched-count control.
    triggered_times = find_triggered_times(cb_t, cb_p)
    baseline_times = find_baseline_times(cb_t, cb_p, n_sample=len(triggered_times) or None)
    per_asset_triggered = compute_directional_response_lag_all_assets(
        df, cb_t, cb_p, triggered_times, tick_threshold=0.01,
    )
    per_asset_baseline = compute_directional_response_lag_all_assets(
        df, cb_t, cb_p, baseline_times, tick_threshold=0.01,
    )
    triggered_pooled = (
        np.concatenate(list(per_asset_triggered.values()))
        if per_asset_triggered else np.asarray([])
    )
    baseline_pooled = (
        np.concatenate(list(per_asset_baseline.values()))
        if per_asset_baseline else np.asarray([])
    )
    _, bvt_stats = panel_baseline_vs_triggered_overlay(
        out_dir, baseline_pooled, triggered_pooled,
        TRIGGERED_MOVE_PCT, BASELINE_MOVE_PCT,
    )

    # All-assets analysis — covers the case where the focal asset resolved
    # mid-session (or any time the focal alone is non-representative).
    per_asset_event_lags = compute_lag_to_next_event_all_assets(df, cb_meaningful)
    per_asset_directional = compute_directional_response_lag_all_assets(
        df, cb_t, cb_p, cb_meaningful, tick_threshold=0.01,
    )
    panel_per_asset_lag(
        out_dir, per_asset_event_lags,
        title="Per-asset lag to next PM event (s) after meaningful CB move — "
              "dominated by event rate, NOT response",
        filename="per_asset_lag_to_event.png",
    )
    panel_per_asset_lag(
        out_dir, per_asset_directional,
        title="Per-asset directional response lag (s) — time until PM mid moves ≥ 1¢ "
              "after meaningful CB move",
        filename="per_asset_directional_response.png",
    )
    _, pooled_event_stats = panel_pooled_lag_histogram(
        out_dir, per_asset_event_lags,
        title="ALL ASSETS pooled — time to next PM event (s) after meaningful CB move",
        filename="pooled_lag_to_event.png",
        clip_seconds=2.0,
    )
    _, pooled_directional_stats = panel_pooled_lag_histogram(
        out_dir, per_asset_directional,
        title="ALL ASSETS pooled — time until PM mid moves ≥ 1¢ after meaningful CB move "
              "(the meaningful 'did PM respond' metric)",
        filename="pooled_directional_response.png",
        clip_seconds=60.0,
    )

    gap = estimate_biggest_pm_gap(cb_meaningful, cb_t, cb_p, pm_t, pm_mid)
    gap_cents, gap_secs = (gap if gap else (None, None))

    summary_path = write_summary_md(
        out_dir, session_label, focal_asset_id,
        n_cb=len(cb), n_pm_focal=len(pm),
        duration_min=duration_min, stats=stats,
        biggest_gap_cents=gap_cents, biggest_gap_seconds=gap_secs,
        pooled_event_stats=pooled_event_stats,
        pooled_directional_stats=pooled_directional_stats,
        n_assets=len(per_asset_event_lags),
        bvt_stats=bvt_stats,
    )

    print(f"\nSession:  {session_label}")
    print(f"Duration: {duration_min:.1f} min")
    print(f"CB rows:  {len(cb):,}")
    print(f"PM focal: {len(pm):,}  (asset: {focal_asset_id[:24]}...)")
    print(f"Meaningful CB moves: {len(cb_meaningful)}")
    print(f"Median lag (PM update after meaningful CB move): {stats.get('median_lag_s')}")
    print(f"\nArtifacts in {out_dir.relative_to(EXP_DIR.parent.parent)}:")
    for p in sorted(out_dir.iterdir()):
        print(f"  {p.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
