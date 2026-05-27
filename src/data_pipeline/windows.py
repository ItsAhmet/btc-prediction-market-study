"""Task 1.4 — reconstruct 5-minute windows + the lookahead barrier.

This module does two things, both load-bearing for everything that follows:

1. Build a per-source Parquet table where each row is one 5-minute window
   anchored to real clock boundaries (:00, :05, :10, ...). A candidate
   window is REJECTED if any of its 5 contributing minute timestamps is
   in the source's gaps file (any gap_kind: missing_minutes for Kraken,
   zero_volume_runs for Bitstamp, quarantined_bad_value for either).

2. Define `visible_data(window, decision_minute)` — the SAFETY RAIL.
   Every strategy and model that reads a window MUST do so only through
   this function. The returned `VisibleData` has no `close_price` field
   at all — close_price is physically excluded from the API, not just
   nulled at runtime. There is no public method that returns it. Marks
   beyond `decision_minute` are also `None`, never the future value.

Mark convention
---------------
For a window starting at ts T (T % 300 == 0):
  mark 0 (= window open)  at T       open_price  = candle[T].open
  mark 1                  at T+60    price_m1    = candle[T].close
  mark 2                  at T+120   price_m2    = candle[T+60].close
  mark 3                  at T+180   price_m3    = candle[T+120].close
  mark 4                  at T+240   price_m4    = candle[T+180].close
  mark 5 (= window close) at T+300   close_price = candle[T+240].close

"Last observable price as of mark k" semantics: the close of the (k-1)-th
candle is the price at the k-minute mark. open_price is the open of the
0-th candle (the only sensible choice for mark 0). For a continuous
order book and Bitstamp's dense data, candle[k].close == candle[k+1].open;
the convention is well-defined either way for clean trusted rows.

Outcome
-------
'up'   iff close_price > open_price
'down' otherwise (including the strict-equality tie, of which there are
       few but they exist in low-liquidity periods).

Output
------
data/windows/{source}_windows.parquet — one Parquet per source.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config.yaml"


def load_config() -> dict:
    with open(CONFIG_PATH) as f:
        return yaml.safe_load(f)


# ---------------------------------------------------------------------------
# THE SAFETY RAIL — visible_data() and VisibleData.
#
# This is the project's load-bearing lookahead defense. Notes for any future
# author tempted to "add a small convenience":
#   - DO NOT add a close_price field to VisibleData.
#   - DO NOT add a "get all marks" helper that bypasses decision_minute.
#   - DO NOT relax the decision_minute validation.
# If a strategy seems to need future data, that is a bug by definition —
# stop and flag it (standing instruction 0.4).
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class VisibleData:
    """The view a strategy is allowed to see at a given decision_minute.

    Frozen by construction. close_price is NOT a field — it cannot be
    accessed through this object. Marks beyond `decision_minute` are
    None, not the future value.
    """
    window_id: int
    start_ts: int
    source: str
    decision_minute: int
    open_price: float
    price_m1: Optional[float]
    price_m2: Optional[float]
    price_m3: Optional[float]
    price_m4: Optional[float]

    def price_at_decision(self) -> float:
        """The latest observable price (the one at `decision_minute`)."""
        m = {1: self.price_m1, 2: self.price_m2,
             3: self.price_m3, 4: self.price_m4}
        v = m[self.decision_minute]
        if v is None:
            # Should be unreachable if visible_data() built this correctly.
            raise RuntimeError(
                "price at decision_minute is None — VisibleData was built inconsistently"
            )
        return v

    def move_so_far(self) -> float:
        """(price_at_decision - open) / open. Input to the momentum signal."""
        return (self.price_at_decision() - self.open_price) / self.open_price


def visible_data(window, decision_minute: int) -> VisibleData:
    """Build a VisibleData for `window` at `decision_minute`.

    `window` may be a pandas Series, a dict-like, or anything that supports
    item access ('window_id', 'start_ts', 'open_price', 'price_m1'..'price_m4',
    'source'). close_price is NOT accessed by this function and is NOT
    placed on the returned VisibleData.

    Strategy and model code MUST use this function as the single path to
    read window data. Direct dataframe row access is prohibited.
    """
    if decision_minute not in (1, 2, 3, 4):
        raise ValueError(
            f"decision_minute must be in {{1, 2, 3, 4}}, got {decision_minute!r}"
        )
    return VisibleData(
        window_id=int(window["window_id"]),
        start_ts=int(window["start_ts"]),
        source=str(window["source"]),
        decision_minute=decision_minute,
        open_price=float(window["open_price"]),
        price_m1=float(window["price_m1"]) if decision_minute >= 1 else None,
        price_m2=float(window["price_m2"]) if decision_minute >= 2 else None,
        price_m3=float(window["price_m3"]) if decision_minute >= 3 else None,
        price_m4=float(window["price_m4"]) if decision_minute >= 4 else None,
    )


# ---------------------------------------------------------------------------
# Window construction
# ---------------------------------------------------------------------------
@dataclass
class WindowReport:
    source: str
    candidates: int
    excluded_for_gaps: int
    excluded_for_missing: int  # defensive — should be 0 if gaps file is correct
    final_windows: int
    window_loss_rate: float
    up_count: int
    down_count: int
    tie_count: int             # close_price == open_price exactly (rare)
    up_rate: float
    ts_first: int
    ts_last: int
    output_file: str


def build_untrusted_ts(gaps_df: pd.DataFrame) -> np.ndarray:
    """Expand the gaps DataFrame into a sorted unique array of untrusted ts.

    For a gap entry (gap_start_ts, gap_end_ts), the untrusted minutes are
    gap_start_ts, gap_start_ts+60, ..., gap_end_ts (inclusive). Multiple
    entries may overlap; np.unique de-duplicates.
    """
    if len(gaps_df) == 0:
        return np.array([], dtype=np.int64)
    arrays = [
        np.arange(int(s), int(e) + 60, 60, dtype=np.int64)
        for s, e in zip(gaps_df["gap_start_ts"], gaps_df["gap_end_ts"])
    ]
    return np.unique(np.concatenate(arrays))


def reconstruct_windows(
    source: str,
    clean_df: pd.DataFrame,
    gaps_df: pd.DataFrame,
) -> tuple[pd.DataFrame, WindowReport]:
    untrusted = build_untrusted_ts(gaps_df)

    # NB: clean_df is guaranteed sorted-and-deduped by Task 1.2's assertion.
    ts_array = clean_df["timestamp"].to_numpy(dtype=np.int64)
    open_array = clean_df["open"].to_numpy(dtype=np.float64)
    close_array = clean_df["close"].to_numpy(dtype=np.float64)

    ts_min, ts_max = int(ts_array.min()), int(ts_array.max())

    # First aligned start: smallest ts >= ts_min where ts % 300 == 0.
    first_aligned = ((ts_min + 299) // 300) * 300
    # Last aligned start: largest ts with start + 240 <= ts_max and aligned.
    last_aligned = ((ts_max - 240) // 300) * 300

    if last_aligned < first_aligned:
        # No window can be built.
        empty = pd.DataFrame(columns=[
            "window_id", "start_ts", "end_ts",
            "open_price", "price_m1", "price_m2", "price_m3", "price_m4",
            "close_price", "outcome", "source",
        ])
        return empty, WindowReport(
            source=source, candidates=0, excluded_for_gaps=0,
            excluded_for_missing=0, final_windows=0, window_loss_rate=0.0,
            up_count=0, down_count=0, tie_count=0, up_rate=0.0,
            ts_first=0, ts_last=0, output_file="",
        )

    candidate_starts = np.arange(
        first_aligned, last_aligned + 1, 300, dtype=np.int64
    )
    n_candidates = len(candidate_starts)

    # Filter 1: exclude candidates where any of the 5 minute timestamps is
    # in the untrusted set (any gap_kind).
    untrusted_mask = np.zeros(n_candidates, dtype=bool)
    for k in range(5):
        ts_at_k = candidate_starts + 60 * k
        untrusted_mask |= np.isin(ts_at_k, untrusted, assume_unique=False)
    n_excluded_gaps = int(untrusted_mask.sum())
    survivors = candidate_starts[~untrusted_mask]

    # Filter 2 (defensive): require all 5 minutes to be present in clean_df.
    # The gaps-file check above should already guarantee this, but if the
    # gaps file ever misses something, we catch it here rather than emitting
    # a window built on nonexistent rows.
    n_missing = 0
    keep = np.ones(len(survivors), dtype=bool)
    for k in range(5):
        targets = survivors + 60 * k
        idx = np.searchsorted(ts_array, targets)
        # Out-of-range idx or non-exact match means the row is missing.
        in_range = idx < len(ts_array)
        present = np.zeros(len(survivors), dtype=bool)
        present[in_range] = ts_array[idx[in_range]] == targets[in_range]
        keep &= present
    n_missing = int((~keep).sum())
    survivors = survivors[keep]

    # Build windows vectorized.
    idx0 = np.searchsorted(ts_array, survivors)
    idx1 = np.searchsorted(ts_array, survivors + 60)
    idx2 = np.searchsorted(ts_array, survivors + 120)
    idx3 = np.searchsorted(ts_array, survivors + 180)
    idx4 = np.searchsorted(ts_array, survivors + 240)

    open_price = open_array[idx0]
    price_m1 = close_array[idx0]
    price_m2 = close_array[idx1]
    price_m3 = close_array[idx2]
    price_m4 = close_array[idx3]
    close_price = close_array[idx4]

    outcome = np.where(close_price > open_price, "up", "down")
    tie_count = int(np.sum(close_price == open_price))

    windows = pd.DataFrame({
        "window_id": survivors.astype("int64"),       # start_ts is a natural unique ID
        "start_ts": survivors.astype("int64"),
        "end_ts": (survivors + 300).astype("int64"),
        "open_price": open_price,
        "price_m1": price_m1,
        "price_m2": price_m2,
        "price_m3": price_m3,
        "price_m4": price_m4,
        "close_price": close_price,
        "outcome": outcome,
        "source": source,
    })

    # Defensive assertions: window_id unique, start_ts aligned, outcome valid.
    assert windows["window_id"].is_unique, "window_id must be unique"
    assert (windows["start_ts"] % 300 == 0).all(), "start_ts must be 5-min aligned"
    assert windows["outcome"].isin({"up", "down"}).all()

    up = int((outcome == "up").sum())
    dn = int((outcome == "down").sum())
    report = WindowReport(
        source=source,
        candidates=n_candidates,
        excluded_for_gaps=n_excluded_gaps,
        excluded_for_missing=n_missing,
        final_windows=len(windows),
        window_loss_rate=1.0 - (len(windows) / n_candidates if n_candidates else 0),
        up_count=up,
        down_count=dn,
        tie_count=tie_count,
        up_rate=up / len(windows) if len(windows) else 0.0,
        ts_first=int(windows["start_ts"].min()) if len(windows) else 0,
        ts_last=int(windows["start_ts"].max()) if len(windows) else 0,
        output_file="",  # populated by caller
    )
    return windows, report


def print_report(r: WindowReport) -> None:
    print(f"\n=== {r.source} ===")
    print(f"  aligned candidates:    {r.candidates:>10,}")
    print(f"  excluded (gaps file):  {r.excluded_for_gaps:>10,}")
    if r.excluded_for_missing:
        print(f"  excluded (defensive):  {r.excluded_for_missing:>10,}  (gaps file missed these rows)")
    print(f"  final windows:         {r.final_windows:>10,}")
    print(f"  window-loss rate:      {r.window_loss_rate*100:>9.2f}%")
    # Spec rule: outcome = 'up' iff close > open. Ties (close == open) are
    # classified 'down', so down_count includes tie_count. We surface both
    # the spec-conventional up rate (ties counted as down) and the strict
    # up vs strict-down rate (ties excluded from denominator) — the latter
    # is the "directional bias" measure for honest baselines.
    strict_down = r.down_count - r.tie_count
    strict_denom = r.up_count + strict_down
    strict_up_rate = r.up_count / strict_denom if strict_denom else 0.0
    print(f"  up / down (incl ties) / tie:  {r.up_count:,} / {r.down_count:,} / {r.tie_count:,}")
    print(f"  up rate (spec convention; ties→down):  {r.up_rate*100:.2f}%")
    print(f"  up rate (ties excluded):                {strict_up_rate*100:.2f}%")
    dt_first = pd.to_datetime(r.ts_first, unit="s", utc=True)
    dt_last = pd.to_datetime(r.ts_last, unit="s", utc=True)
    print(f"  ts range (UTC):  {dt_first}  ..  {dt_last}")
    print(f"  saved:                 {r.output_file}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Task 1.4: reconstruct 5-min windows from cleaned 1-min data.",
    )
    parser.add_argument(
        "--source", choices=["bitstamp", "kraken", "both"], default="both",
    )
    args = parser.parse_args()

    cfg = load_config()
    clean_dir = REPO_ROOT / cfg["data"]["paths"]["clean_dir"]
    windows_dir = REPO_ROOT / cfg["data"]["paths"]["windows_dir"]
    windows_dir.mkdir(parents=True, exist_ok=True)

    sources = ["bitstamp", "kraken"] if args.source == "both" else [args.source]
    reports: list[WindowReport] = []
    for s in sources:
        print(f"\n{'='*60}\n  building windows for {s}\n{'='*60}")
        clean_df = pd.read_parquet(clean_dir / f"{s}_clean.parquet")
        gaps_df = pd.read_parquet(clean_dir / f"{s}_gaps.parquet")
        print(f"  loaded:  {len(clean_df):,} clean rows, {len(gaps_df):,} gap entries")
        windows_df, report = reconstruct_windows(s, clean_df, gaps_df)
        out = windows_dir / f"{s}_windows.parquet"
        windows_df.to_parquet(out, index=False)
        report.output_file = str(out.relative_to(REPO_ROOT))
        reports.append(report)

    print(f"\n{'='*60}\n  summary\n{'='*60}")
    for r in reports:
        print_report(r)

    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
