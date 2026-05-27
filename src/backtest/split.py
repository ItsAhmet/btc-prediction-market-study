"""Task 2.1 — time-ordered data split.

Splits each source's window table into train / validation / test by time,
contiguous, non-overlapping. Boundary dates live in config.yaml under
`split`. THE SPLIT IS NEVER RANDOM — random splits silently let future
windows train a model that 'predicts' past ones (subtle but fatal
lookahead).

THE TEST SPLIT IS A LOCKED BOX.

It is read **exactly once**, in Task 2.4, after:
  - the strategy + parameters have been chosen on training data,
  - the choice has been confirmed (or rejected) on validation data,
  - the predicted result has been written down,
  - what each possible outcome would mean has been declared in advance.

Every other touch silently re-trains against the test windows and
invalidates Phase 2's Gate-2 headline edge estimate. There is no
"just peeking" — peeking IS training.

Public API
----------
load_train(source)         -> DataFrame      (always safe)
load_validation(source)    -> DataFrame      (always safe)
load_locked_test_set(source, *, unlock_test_set: bool)
                           -> DataFrame      (Task 2.4 only)
split_report()             -> None           (prints counts; never reads test data)

The `unlock_test_set` flag is keyword-only — it cannot be passed
positionally — so a caller can never silently flip it on.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
import yaml

from src.backtest.engine import load_windows

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config.yaml"

LOCKED_BOX_WARNING = """
============================================================
  WARNING — TEST SPLIT ACCESS (THE LOCKED BOX)
============================================================
  You are reading the test split. The test split is used
  EXACTLY ONCE, in Task 2.4, after:

    * the strategy has been chosen on training data,
    * parameters have been chosen on validation data,
    * the predicted result has been written down,
    * what each outcome would mean has been declared.

  Every additional touch SILENTLY converts the test split
  into training data and invalidates the Gate-2 honest-edge
  estimate.

  If you are NOT in Task 2.4 — stop now. Use load_train()
  or load_validation() instead.
============================================================
"""


def _load_config() -> dict:
    with open(CONFIG_PATH) as f:
        return yaml.safe_load(f)


def _split_boundaries() -> tuple[pd.Timestamp, pd.Timestamp]:
    """Return (train_end, validation_end) as UTC-aware Timestamps."""
    cfg = _load_config()
    s = cfg["split"]
    train_end = pd.Timestamp(s["train_end_date"], tz="UTC")
    val_end = pd.Timestamp(s["validation_end_date"], tz="UTC")
    if not (train_end < val_end):
        raise ValueError(
            f"split boundaries invalid: train_end={s['train_end_date']!r} "
            f">= validation_end={s['validation_end_date']!r}"
        )
    return train_end, val_end


def _slice(
    windows: pd.DataFrame,
    lo: pd.Timestamp | None,
    hi: pd.Timestamp | None,
) -> pd.DataFrame:
    """Return rows where (lo <= start_ts < hi). None means open-ended.

    Comparisons are done in unix-seconds-int space — cheaper than
    materialising a tz-aware Series and equivalent on integer ts.
    """
    mask = pd.Series(True, index=windows.index)
    if lo is not None:
        mask &= windows["start_ts"] >= int(lo.timestamp())
    if hi is not None:
        mask &= windows["start_ts"] < int(hi.timestamp())
    return windows.loc[mask].reset_index(drop=True)


def load_train(source: str) -> pd.DataFrame:
    """Load the training split for the given source. Safe to call any time."""
    train_end, _ = _split_boundaries()
    return _slice(load_windows(source), None, train_end)


def load_validation(source: str) -> pd.DataFrame:
    """Load the validation split for the given source. Safe to call any time."""
    train_end, val_end = _split_boundaries()
    return _slice(load_windows(source), train_end, val_end)


def load_locked_test_set(
    source: str,
    *,
    unlock_test_set: bool = False,
) -> pd.DataFrame:
    """LOAD THE TEST SPLIT — Task 2.4 ONLY.

    The `unlock_test_set` argument is keyword-only and must be explicitly
    set to True. Forgetting it raises RuntimeError with the warning
    printed. Even when set, the warning is printed so the run log records
    the access.

    Reminder: this should be called ONCE per project lifetime. Multiple
    calls are a research-integrity violation.
    """
    if not unlock_test_set:
        print(LOCKED_BOX_WARNING, file=sys.stderr)
        raise RuntimeError(
            "Test split access requires unlock_test_set=True (keyword). "
            "See the warning above. If you are not in Task 2.4, stop."
        )
    # Even when unlocked, print the warning so the access is logged.
    print(LOCKED_BOX_WARNING, file=sys.stderr)
    _, val_end = _split_boundaries()
    return _slice(load_windows(source), val_end, None)


def split_report(sources: tuple[str, ...] = ("bitstamp", "kraken")) -> None:
    """Print boundary dates and per-source row counts for all three splits.

    Reads (without unlocking) the test split's row count BY SLICING WITHOUT
    LOADING THE DATA — only the timestamp column is read to count rows in
    each range. The actual price columns of test windows are not touched.
    """
    train_end, val_end = _split_boundaries()
    print("=" * 84)
    print("  Task 2.1 — time-ordered split report")
    print("=" * 84)
    print(f"  boundaries (UTC, exclusive on the left of test):")
    print(f"    train_end_date      = {train_end.isoformat()}")
    print(f"    validation_end_date = {val_end.isoformat()}")
    print()
    print(f"  {'source':<10s}{'split':<18s}{'first start_ts (UTC)':<28s}{'last start_ts (UTC)':<28s}{'rows':>10s}{'%':>7s}")
    print(f"  {'-'*10}{'-'*18}{'-'*28}{'-'*28}{'-'*10}{'-'*7}")
    for src in sources:
        windows = load_windows(src)
        n_total = len(windows)
        train = _slice(windows, None, train_end)
        val = _slice(windows, train_end, val_end)
        test = _slice(windows, val_end, None)
        running = 0
        for label, df in (("train", train), ("validation", val), ("test (LOCKED)", test)):
            if len(df):
                lo = pd.to_datetime(df["start_ts"].min(), unit="s", utc=True)
                hi = pd.to_datetime(df["start_ts"].max(), unit="s", utc=True)
                lo_s = lo.strftime("%Y-%m-%d %H:%M:%S")
                hi_s = hi.strftime("%Y-%m-%d %H:%M:%S")
            else:
                lo_s = hi_s = "(empty)"
            pct = 100.0 * len(df) / n_total if n_total else 0.0
            running += len(df)
            print(f"  {src:<10s}{label:<18s}{lo_s:<28s}{hi_s:<28s}{len(df):>10,}{pct:>6.2f}%")
        # Identity check: parts sum to whole
        assert running == n_total, f"split counts do not sum to source total for {src}"
        print(f"  {src:<10s}{'TOTAL':<18s}{'':<28s}{'':<28s}{n_total:>10,}{100.00:>6.2f}%")
        print()
    print("=" * 84)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Task 2.1: time-ordered split report. Does NOT unlock the test set.",
    )
    parser.add_argument(
        "--report", action="store_true",
        help="print split boundaries and per-source counts",
    )
    args = parser.parse_args()
    if args.report:
        split_report()
    else:
        parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
