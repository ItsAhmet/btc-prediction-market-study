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

MEANINGFUL_MOVE_PCT = 0.0005      # 0.05%
MEANINGFUL_LOOKBACK_S = 60        # compare to 60s earlier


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
    out = []
    for i in range(len(cb_t)):
        T = cb_t[i]
        past_mask = cb_t <= T - MEANINGFUL_LOOKBACK_S
        if not past_mask.any():
            continue
        past_p = cb_p[past_mask][-1]
        if abs(cb_p[i] - past_p) / past_p >= MEANINGFUL_MOVE_PCT:
            out.append(T)
    return np.asarray(out, dtype=np.float64)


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


def write_summary_md(out_dir: Path, session_label: str, focal_asset_id: str,
                     n_cb: int, n_pm_focal: int, duration_min: float,
                     stats: dict, biggest_gap_cents: float | None,
                     biggest_gap_seconds: float | None) -> Path:
    out = out_dir / "summary.md"
    L = [
        f"# Latency-observation session — {session_label}\n",
        "\n*Exploratory / measurement only. Not Gate-2 evidence. Not a profitability claim.*\n",
        "\n## Counts\n",
        f"- Duration:                {duration_min:.1f} minutes\n",
        f"- Coinbase ticker rows:    {n_cb:,}\n",
        f"- Polymarket focal rows:   {n_pm_focal:,}  (asset_id: `{focal_asset_id[:24]}...`)\n",
        f"- Meaningful CB moves (>= {MEANINGFUL_MOVE_PCT*100:.2f}% in {MEANINGFUL_LOOKBACK_S}s): {stats.get('n_meaningful_moves', 0):,}\n",
        f"- Of those, Polymarket update did follow within the session: {stats.get('n_with_pm_update', 0):,}\n",
        "\n## Lag after meaningful Coinbase moves (seconds)\n",
        f"- Median: {stats.get('median_lag_s')!r}\n",
        f"- p90:    {stats.get('p90_lag_s')!r}\n",
        f"- p99:    {stats.get('p99_lag_s')!r}\n",
        f"- Max:    {stats.get('max_lag_s')!r}\n",
    ]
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

    gap = estimate_biggest_pm_gap(cb_meaningful, cb_t, cb_p, pm_t, pm_mid)
    gap_cents, gap_secs = (gap if gap else (None, None))

    summary_path = write_summary_md(
        out_dir, session_label, focal_asset_id,
        n_cb=len(cb), n_pm_focal=len(pm),
        duration_min=duration_min, stats=stats,
        biggest_gap_cents=gap_cents, biggest_gap_seconds=gap_secs,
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
