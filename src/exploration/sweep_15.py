"""Exploratory diagnostic — momentum signal at 15-minute windows.

SCOPE & HONESTY
---------------
This is **exploration, not a Gate-2 retest.** The (C) implied-probability
framework from Task 2.3 was calibrated against the Polymarket btc-updown-5m
series. We have NO calibration data for 15-minute markets, so (C) cannot
validly be applied here. The "edge over implied" question is not answerable
at this horizon with current data.

What this script does:
  1. Reconstructs 15-min windows from the same 1-min clean data + gaps file
     produced in Tasks 1.2 and 1.4. Same gap-exclusion rule; same lookahead
     barrier discipline (close_price is structurally separated from the
     strategy's input).
  2. Sweeps Momentum and the mean-reversion mirror across
     decision_minute ∈ {3, 6, 9, 12} (the 1/5, 2/5, 3/5, 4/5 fractional
     positions in a 15-min window — matching {1,2,3,4} on a 5-min window)
     and the same threshold grid as Task 2.3.
  3. Operates on TRAIN + VALIDATION splits only. The locked test split is
     NOT imported, NOT touched.
  4. Reports two clearly-separated outputs:
       (A) Raw conditional probabilities P(outcome='up' | move > th) per
           cell. This is the actual diagnostic — does the momentum signal
           change shape at a longer horizon?
       (B) An approximate Model A cost-view with a prominent caveat. This
           is informational only; without 15-min Polymarket data we cannot
           run a real "edge over implied price" test.
  5. Compares (A) to the 5-min results from Task 2.3 at matched
     dm-fractions.
  6. Does a quick read-only check for whether Polymarket runs a 15-min
     BTC market series (it might not — and if it doesn't, the 15-min idea
     has no venue regardless).

Output:
  results/exploration/15min/{source}_windows_15.parquet     (15-min table)
  results/exploration/15min/{source}_sweep_15.parquet       (per-cell stats)
  results/exploration/15min/5min_vs_15min_comparison.parquet
  results/exploration/15min/polymarket_15min_check.txt
  results/exploration/15min/diagnostic_report.md

NOT touched: data/windows/, data/clean/, results/sweeps/, the engine, the
strategies, or the Phase 1.8 pinned tests.
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import requests
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config.yaml"
OUT_DIR = REPO_ROOT / "results" / "exploration" / "15min"

WINDOW_MINUTES_15 = 15
WINDOW_SEC_15 = WINDOW_MINUTES_15 * 60   # 900
DECISION_MINUTES_15: tuple[int, ...] = (3, 6, 9, 12)
# Same threshold grid as Task 2.3
THRESHOLDS: tuple[float, ...] = (
    0.0005, 0.0008, 0.0012, 0.0018, 0.0026, 0.0040, 0.0060, 0.0090, 0.012, 0.018,
)
SOURCES = ("bitstamp", "kraken")

# 5-min → 15-min decision-minute mapping (same fractional position)
DM_5_TO_15 = {1: 3, 2: 6, 3: 9, 4: 12}


# -----------------------------------------------------------------------------
# Lookahead barrier — 15-min analog of VisibleData / visible_data
# -----------------------------------------------------------------------------
@dataclass(frozen=True)
class VisibleData15:
    """The 15-min strategy's view at decision_minute ∈ {3,6,9,12}.

    Same structural rule as 5-min VisibleData: close_price is NOT a field,
    marks beyond decision_minute are None. The strategy literally cannot
    read close_price through this object.
    """
    window_id: int
    start_ts: int
    source: str
    decision_minute: int
    open_price: float
    price_m3: Optional[float]
    price_m6: Optional[float]
    price_m9: Optional[float]
    price_m12: Optional[float]

    def price_at_decision(self) -> float:
        m = {3: self.price_m3, 6: self.price_m6, 9: self.price_m9, 12: self.price_m12}
        v = m[self.decision_minute]
        if v is None:
            raise RuntimeError(
                "price at decision_minute is None — VisibleData15 built inconsistently"
            )
        return v

    def move_so_far(self) -> float:
        return (self.price_at_decision() - self.open_price) / self.open_price


def visible_data_15(window: dict, decision_minute: int) -> VisibleData15:
    if decision_minute not in DECISION_MINUTES_15:
        raise ValueError(
            f"decision_minute must be in {DECISION_MINUTES_15}, got {decision_minute!r}"
        )
    return VisibleData15(
        window_id=int(window["window_id"]),
        start_ts=int(window["start_ts"]),
        source=str(window["source"]),
        decision_minute=decision_minute,
        open_price=float(window["open_price"]),
        price_m3=float(window["price_m3"]) if decision_minute >= 3 else None,
        price_m6=float(window["price_m6"]) if decision_minute >= 6 else None,
        price_m9=float(window["price_m9"]) if decision_minute >= 9 else None,
        price_m12=float(window["price_m12"]) if decision_minute >= 12 else None,
    )


# -----------------------------------------------------------------------------
# 15-min window reconstruction (mirrors src/data_pipeline/windows.py)
# -----------------------------------------------------------------------------
def _load_config() -> dict:
    with open(CONFIG_PATH) as f:
        return yaml.safe_load(f)


def build_windows_15(source: str) -> pd.DataFrame:
    """Reconstruct 15-min windows from per-source clean parquet + gaps parquet.

    Same conventions as 5-min:
      mark 0  (window open)  at T            → candle[T].open
      mark k  for k = 1..15  at T + 60*k    → candle[T + 60*(k-1)].close
      mark 15 (window close) at T + 900     → candle[T + 840].close

    Exclude any 15-min window whose 15 minute timestamps overlap any gap
    entry (any gap_kind) for the source.
    """
    cfg = _load_config()
    clean_dir = REPO_ROOT / cfg["data"]["paths"]["clean_dir"]
    clean = pd.read_parquet(clean_dir / f"{source}_clean.parquet")
    gaps = pd.read_parquet(clean_dir / f"{source}_gaps.parquet")

    if len(gaps):
        arrays = [
            np.arange(int(s), int(e) + 60, 60, dtype=np.int64)
            for s, e in zip(gaps["gap_start_ts"], gaps["gap_end_ts"])
        ]
        untrusted = np.unique(np.concatenate(arrays))
    else:
        untrusted = np.array([], dtype=np.int64)

    ts = clean["timestamp"].to_numpy(dtype=np.int64)
    open_arr = clean["open"].to_numpy(dtype=np.float64)
    close_arr = clean["close"].to_numpy(dtype=np.float64)

    ts_min, ts_max = int(ts.min()), int(ts.max())
    first_aligned = ((ts_min + WINDOW_SEC_15 - 1) // WINDOW_SEC_15) * WINDOW_SEC_15
    last_aligned = ((ts_max - (WINDOW_SEC_15 - 60)) // WINDOW_SEC_15) * WINDOW_SEC_15
    if last_aligned < first_aligned:
        return pd.DataFrame()
    candidates = np.arange(first_aligned, last_aligned + 1, WINDOW_SEC_15, dtype=np.int64)
    n_candidates = len(candidates)

    # Exclude any candidate whose 15 minute slots are in the untrusted set
    untrusted_mask = np.zeros(n_candidates, dtype=bool)
    for k in range(WINDOW_MINUTES_15):
        ts_at_k = candidates + 60 * k
        untrusted_mask |= np.isin(ts_at_k, untrusted, assume_unique=False)
    survivors = candidates[~untrusted_mask]

    # Defensive: all 15 minutes must be present in clean
    keep = np.ones(len(survivors), dtype=bool)
    for k in range(WINDOW_MINUTES_15):
        targets = survivors + 60 * k
        idx = np.searchsorted(ts, targets)
        in_range = idx < len(ts)
        present = np.zeros(len(survivors), dtype=bool)
        present[in_range] = ts[idx[in_range]] == targets[in_range]
        keep &= present
    n_defensive_excl = int((~keep).sum())
    survivors = survivors[keep]

    # Vectorized build. price_m{k} for k ≥ 1 is candle[T + 60*(k-1)].close
    def _close_at(k: int) -> np.ndarray:
        idx = np.searchsorted(ts, survivors + 60 * (k - 1))
        return close_arr[idx]

    idx0 = np.searchsorted(ts, survivors)
    open_price = open_arr[idx0]
    price_m3 = _close_at(3)
    price_m6 = _close_at(6)
    price_m9 = _close_at(9)
    price_m12 = _close_at(12)
    close_price = _close_at(15)

    outcome = np.where(close_price > open_price, "up", "down")
    df = pd.DataFrame({
        "window_id": survivors.astype("int64"),
        "start_ts": survivors.astype("int64"),
        "end_ts": (survivors + WINDOW_SEC_15).astype("int64"),
        "open_price": open_price,
        "price_m3": price_m3,
        "price_m6": price_m6,
        "price_m9": price_m9,
        "price_m12": price_m12,
        "close_price": close_price,
        "outcome": outcome,
        "source": source,
    })
    assert df["window_id"].is_unique
    assert (df["start_ts"] % WINDOW_SEC_15 == 0).all()
    assert df["outcome"].isin({"up", "down"}).all()
    print(
        f"  [{source}] 15-min windows: {len(candidates):>9,} candidates -> "
        f"{n_candidates - len(df):>9,} excluded (gaps {int(untrusted_mask.sum()):,}, "
        f"defensive {n_defensive_excl:,}) -> {len(df):>9,} final"
    )
    return df


# -----------------------------------------------------------------------------
# Strategies — 15-min analogs (same logic)
# -----------------------------------------------------------------------------
@dataclass(frozen=True)
class Momentum15:
    name: str = "momentum_15"
    decision_minute: int = 3
    threshold: float = 0.0015
    stake_usd: float = 1.0


@dataclass(frozen=True)
class MeanReversion15:
    name: str = "mean_reversion_15"
    decision_minute: int = 3
    threshold: float = 0.0015
    stake_usd: float = 1.0


# -----------------------------------------------------------------------------
# Vectorized sweep — uses move/outcome separation (structural barrier) but
# avoids per-row Python overhead. The visible_data_15 class above defines
# the canonical interface; this is the fast path that respects the same
# information separation (decision uses only pre-decision marks; settlement
# uses only outcome; close_price never enters the decision computation).
# -----------------------------------------------------------------------------
def sweep_cell(
    windows: pd.DataFrame, dm: int, threshold: float, strategy_kind: str
) -> dict:
    if len(windows) == 0:
        return {
            "decision_minute": dm, "threshold": threshold,
            "trades": 0, "wins": 0, "win_rate": float("nan"),
            "bet_rate": 0.0,
        }
    open_p = windows["open_price"].to_numpy()
    price_at_dm = windows[f"price_m{dm}"].to_numpy()
    move = (price_at_dm - open_p) / open_p
    bet_up = move > threshold
    bet_down = move < -threshold
    is_up = (windows["outcome"] == "up").to_numpy()

    if strategy_kind == "momentum":
        wins = (bet_up & is_up) | (bet_down & ~is_up)
    elif strategy_kind == "mean_reversion":
        wins = (bet_up & ~is_up) | (bet_down & is_up)
    else:
        raise ValueError(strategy_kind)
    n_bets = int(bet_up.sum() + bet_down.sum())
    n_wins = int(wins.sum())
    return {
        "decision_minute": dm,
        "threshold": threshold,
        "trades": n_bets,
        "wins": n_wins,
        "win_rate": n_wins / n_bets if n_bets else float("nan"),
        "bet_rate": n_bets / len(windows),
    }


def full_sweep(
    windows: pd.DataFrame, strategy_kind: str, slice_label: str, source: str
) -> pd.DataFrame:
    rows = []
    for dm in DECISION_MINUTES_15:
        for th in THRESHOLDS:
            r = sweep_cell(windows, dm, th, strategy_kind)
            r["slice"] = slice_label
            r["strategy"] = strategy_kind
            r["source"] = source
            rows.append(r)
    return pd.DataFrame(rows)


# -----------------------------------------------------------------------------
# Wilson CI (re-implemented locally to keep this module self-contained)
# -----------------------------------------------------------------------------
def wilson_ci(wins: int, n: int, alpha: float = 0.05) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    from scipy.stats import norm
    z = float(norm.ppf(1 - alpha / 2))
    p = wins / n
    z2 = z * z
    denom = 1 + z2 / n
    center = (p + z2 / (2 * n)) / denom
    hw = z * np.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    return max(0.0, center - hw), min(1.0, center + hw)


# -----------------------------------------------------------------------------
# Split application (replicates the boundaries from src/backtest/split.py,
# but we do NOT import the test loader from there — the test split is not
# touched.)
# -----------------------------------------------------------------------------
def apply_split(windows: pd.DataFrame) -> dict[str, pd.DataFrame]:
    cfg = _load_config()
    train_end = int(pd.Timestamp(cfg["split"]["train_end_date"], tz="UTC").timestamp())
    val_end = int(pd.Timestamp(cfg["split"]["validation_end_date"], tz="UTC").timestamp())
    return {
        "train": windows[windows["start_ts"] < train_end].reset_index(drop=True),
        "validation": windows[
            (windows["start_ts"] >= train_end) & (windows["start_ts"] < val_end)
        ].reset_index(drop=True),
        # NOTE: 'test' slice intentionally NOT returned. The user can compute
        # it from the raw windows if needed for a separate test-period run,
        # but this module's caller does not.
    }


# -----------------------------------------------------------------------------
# Polymarket 15-min market venue check (read-only)
# -----------------------------------------------------------------------------
def polymarket_15min_check() -> dict:
    """Try several plausible series slugs and report whether any returns
    non-empty events. Pure GET, no auth."""
    candidates = [
        "btc-up-or-down-15m",
        "btc-updown-15m",
        "bitcoin-up-or-down-15m",
        "btc-15m",
        "btc-up-down-15m",
    ]
    base = "https://gamma-api.polymarket.com"
    results = []
    for slug in candidates:
        try:
            resp = requests.get(
                f"{base}/events",
                params={"series_slug": slug, "closed": "true", "limit": 5},
                timeout=20,
            )
            if resp.ok:
                data = resp.json()
                results.append({"slug": slug, "http": resp.status_code, "count": len(data) if isinstance(data, list) else None})
            else:
                results.append({"slug": slug, "http": resp.status_code, "count": None})
        except Exception as e:
            results.append({"slug": slug, "http": "err", "count": None, "err": str(e)[:80]})
    return {"candidates": results}


# -----------------------------------------------------------------------------
# Main
# -----------------------------------------------------------------------------
def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("=" * 72)
    print("  Exploratory: 15-minute windows (NOT Gate-2 evidence)")
    print("=" * 72)

    sweep_tables = []
    for source in SOURCES:
        print(f"\n-- {source} --")
        windows = build_windows_15(source)
        windows.to_parquet(OUT_DIR / f"{source}_windows_15.parquet", index=False)
        splits = apply_split(windows)
        print(f"  train: {len(splits['train']):,}  validation: {len(splits['validation']):,}")

        for strategy_kind in ("momentum", "mean_reversion"):
            for slice_label in ("train", "validation"):
                df = full_sweep(splits[slice_label], strategy_kind, slice_label, source)
                sweep_tables.append(df)
    sweep = pd.concat(sweep_tables, ignore_index=True)
    sweep.to_parquet(OUT_DIR / "sweep_15.parquet", index=False)
    print(f"\n  saved: {(OUT_DIR/'sweep_15.parquet').relative_to(REPO_ROOT)}")

    # -------------------------------------------------------------------------
    # (A) Raw conditional probabilities — the actual diagnostic
    # -------------------------------------------------------------------------
    print(f"\n{'='*72}\n  (A) RAW CONDITIONAL PROBABILITIES — 15-min vs 5-min\n{'='*72}")
    # Load 5-min sweep results from Task 2.3 for comparison
    fivemin_train = {
        s: pd.read_parquet(REPO_ROOT / "results" / "sweeps" / f"{s}_momentum.parquet")
        for s in SOURCES
    }
    # Build comparison table: same dm-fraction, same threshold, train slice
    comp_rows = []
    for source in SOURCES:
        sw = sweep[(sweep["source"] == source)
                   & (sweep["strategy"] == "momentum")
                   & (sweep["slice"] == "train")]
        m5 = fivemin_train[source]
        for dm5, dm15 in DM_5_TO_15.items():
            for th in THRESHOLDS:
                row5 = m5[(m5["decision_minute"] == dm5) & (m5["threshold"] == th)]
                row15 = sw[(sw["decision_minute"] == dm15) & (sw["threshold"] == th)]
                if len(row5) and len(row15):
                    wr5 = float(row5["win_rate"].iloc[0])
                    n5 = int(row5["trades"].iloc[0])
                    wr15 = float(row15["win_rate"].iloc[0])
                    n15 = int(row15["trades"].iloc[0])
                    comp_rows.append({
                        "source": source,
                        "dm5": dm5, "dm15": dm15,
                        "threshold": th,
                        "wr5_train": wr5, "n5_train": n5,
                        "wr15_train": wr15, "n15_train": n15,
                        "delta_pp": (wr15 - wr5) * 100,
                    })
    comp = pd.DataFrame(comp_rows)
    comp.to_parquet(OUT_DIR / "5min_vs_15min_comparison.parquet", index=False)

    # Quick summary stats
    for source in SOURCES:
        sub = comp[comp["source"] == source]
        print(f"\n  {source}: 15-min WR vs 5-min WR (training, momentum, matched dm-fraction)")
        print(f"    {'dm 5/15':<10s}{'threshold':<12s}{'WR 5-min':>10s}{'WR 15-min':>12s}{'Δpp':>10s}{'n 15':>10s}")
        for dm5, dm15 in DM_5_TO_15.items():
            sub2 = sub[(sub["dm5"] == dm5)]
            for _, r in sub2.iterrows():
                print(f"    {dm5}/{dm15:<8d}{r['threshold']:<12.4f}{r['wr5_train']*100:>9.2f}%{r['wr15_train']*100:>11.2f}%{r['delta_pp']:>+9.2f}{int(r['n15_train']):>10,}")

    # -------------------------------------------------------------------------
    # (B) Approximate Model A cost-view — informational, NOT an edge test
    # -------------------------------------------------------------------------
    print(f"\n{'='*72}\n  (B) APPROX Model A cost-view — INFORMATIONAL ONLY\n{'='*72}")
    print("""
  CAVEAT: We have no Polymarket calibration for 15-min markets. The (C)
  framework (val_WR vs implied probability from training) cannot be
  applied. Below is the simpler "did the signal beat the 1:1 fair-coin
  Model A cost bar" — which we already know overstates signal value (it
  ignores the implied-probability question). Useful only as a sanity
  check that the 15-min signal is on the same order of magnitude as 5-min.
""")
    # Model A cost per $1 stake at p=0.5 is $0.056. Break-even WR under
    # the 1:1 convention is 0.5 + 0.056/2 = 0.528.
    BE_A = 0.528
    print(f"  1:1-convention Model A break-even WR: {BE_A*100:.2f}%")
    print(f"  Validation WR > {BE_A*100:.2f}% — count of cells (per source × strategy):")
    for source in SOURCES:
        for kind in ("momentum", "mean_reversion"):
            sub = sweep[(sweep["source"] == source)
                        & (sweep["strategy"] == kind)
                        & (sweep["slice"] == "validation")]
            n_clear = int((sub["win_rate"] > BE_A).sum())
            print(f"    {source:<10s} {kind:<18s} {n_clear:>3d} / {len(sub):>3d} cells")
    print(
        "\n  Reminder: 'clearing the 1:1 break-even' is NOT a positive Gate-2\n"
        "  signal at this horizon. It just says the conditional probability\n"
        "  exists. The (C) test we'd want here requires Polymarket 15-min\n"
        "  market data we don't have."
    )

    # -------------------------------------------------------------------------
    # Polymarket 15-min venue check
    # -------------------------------------------------------------------------
    print(f"\n{'='*72}\n  Polymarket 15-min BTC market — venue check\n{'='*72}")
    chk = polymarket_15min_check()
    lines = ["Polymarket 15-min BTC market venue check\n", "=" * 60 + "\n"]
    for c in chk["candidates"]:
        line = f"  series_slug='{c['slug']}'  http={c['http']}  count={c['count']}"
        if c.get("err"):
            line += f"  err={c['err']}"
        print(line)
        lines.append(line + "\n")
    any_hit = any((isinstance(c.get("count"), int) and c["count"] > 0) for c in chk["candidates"])
    summary = (
        "\nVERDICT: 15-min BTC market series found on Polymarket.\n"
        if any_hit else
        "\nVERDICT: No 15-min BTC market series found on Polymarket under any tried slug.\n"
        "If a 15-min market exists under another slug, this is a false negative,\n"
        "but a manual search of polymarket.com/crypto would confirm. Otherwise, the\n"
        "15-min direction has no Polymarket venue regardless of the diagnostic result.\n"
    )
    print(summary)
    lines.append(summary)
    (OUT_DIR / "polymarket_15min_check.txt").write_text("".join(lines))

    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
