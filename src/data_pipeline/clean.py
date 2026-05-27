"""Task 1.2 — clean and validate raw Bitstamp/Kraken data.

Reads raw CSVs from data/raw/, applies the spec Section 1.2 checklist
(schema rename, UTC asserted, dupes dropped, bad values quarantined),
detects gaps per source convention, and writes per-source Parquet
outputs to data/clean/.

This module does NOT fill gaps with synthetic prices (per spec 1.2 and
standing instruction 0.4 — "treat any suspiciously strong result as a
likely leak"; a synthetic-filled gap is a silent leak). It records gaps
in a per-source gaps file so Task 1.4 (windows) can exclude any window
overlapping any gap.

Two source-specific detectors, one shared gaps-file schema:

  bitstamp  — DENSE: every minute has a row; volume==0 for no-trade
              minutes. Detect runs of consecutive zero-volume rows.
  kraken    — SPARSE: minutes with no trades are omitted from the file.
              Detect runs of missing timestamps against the expected
              1-minute index.

Quarantined bad-value rows are ALSO written to the gaps file as
single-minute entries with gap_kind='quarantined_bad_value', so Task 1.4
sees ONE unified untrusted-minutes index and does not have to know about
source-level differences.

Usable-range filter
-------------------
config.data.usable_range_start (default 2014-01-01) is applied as a
HARD ROW DROP at the start of cleaning. Pre-2014 Bitstamp data is ~67%
zero-volume — an illiquid non-market that would dilute every downstream
signal — and Kraken's BTC/USD market did not launch until 2013-10. The
intersection-with-meaningful-liquidity range starts no earlier than 2014.

Usage
-----
    python -m src.data_pipeline.clean                # both sources
    python -m src.data_pipeline.clean --source bitstamp
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config.yaml"

GAP_COLS = ["gap_start_ts", "gap_end_ts", "gap_minutes", "gap_kind", "source"]


def load_config() -> dict:
    with open(CONFIG_PATH) as f:
        return yaml.safe_load(f)


def get_source(cfg: dict, name: str) -> dict:
    for src in cfg["data"]["sources"]:
        if src["name"] == name:
            return src
    raise KeyError(f"source {name!r} not found in config.yaml")


# ---------------------------------------------------------------------------
# Raw loaders
# ---------------------------------------------------------------------------
def load_bitstamp_raw(cfg: dict) -> pd.DataFrame:
    """Read bulk gz + updates csv and concatenate. Order preserved by ts on sort."""
    src = get_source(cfg, "bitstamp")
    raw_dir = REPO_ROOT / cfg["data"]["paths"]["raw_dir"]
    bulk = pd.read_csv(raw_dir / src["raw_files"]["bulk"], compression="gzip")
    upd = pd.read_csv(raw_dir / src["raw_files"]["updates"])
    return pd.concat([bulk, upd], ignore_index=True)


def load_kraken_raw(cfg: dict) -> pd.DataFrame:
    src = get_source(cfg, "kraken")
    raw_dir = REPO_ROOT / cfg["data"]["paths"]["raw_dir"]
    columns = src["schema"]["columns"]
    return pd.read_csv(
        raw_dir / src["raw_files"]["extracted"],
        header=None,
        names=columns,
    )


# ---------------------------------------------------------------------------
# Standardize: schema rename, dtypes, sort by ts.
# Timestamps remain Unix seconds. They are timezone-agnostic by definition;
# UTC is asserted everywhere they are decoded to datetimes.
# ---------------------------------------------------------------------------
def standardize_schema(df: pd.DataFrame, source: str) -> pd.DataFrame:
    if source == "bitstamp":
        df = df[["timestamp", "open", "high", "low", "close", "volume"]].copy()
        # Bitstamp doesn't expose a trades column; keep schema parity.
        df["trades"] = pd.Series(pd.NA, dtype="Int64", index=df.index)
    elif source == "kraken":
        df = df[["timestamp", "open", "high", "low", "close", "volume", "trades"]].copy()
        df["trades"] = pd.to_numeric(df["trades"], errors="coerce").astype("Int64")
    else:
        raise ValueError(f"unknown source {source!r}")
    df["timestamp"] = pd.to_numeric(df["timestamp"]).astype("int64")
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce").astype("float64")
    df["source"] = source
    return df.sort_values("timestamp").reset_index(drop=True)


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------
def filter_usable_range(df: pd.DataFrame, cfg: dict) -> tuple[pd.DataFrame, int]:
    start_str = cfg["data"]["usable_range_start"]
    start_ts = int(pd.Timestamp(start_str, tz="UTC").timestamp())
    n_before = len(df)
    df = df[df["timestamp"] >= start_ts].reset_index(drop=True)
    return df, n_before - len(df)


def drop_duplicate_timestamps(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    n_before = len(df)
    df = df.drop_duplicates(subset="timestamp", keep="first").reset_index(drop=True)
    return df, n_before - len(df)


# ---------------------------------------------------------------------------
# Bad-value detection.
# Big-jump rule applies ONLY between time-adjacent rows (ts_diff == 60).
# For Kraken's sparse data, two rows N minutes apart can legitimately have a
# large price move during the missing window — that is a no-liquidity event,
# not a bad value. The 10% threshold is calibrated for "should not happen in
# exactly one minute."
# ---------------------------------------------------------------------------
def detect_bad_values(
    df: pd.DataFrame, cfg: dict
) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    bad_jump_pct = cfg["data"]["cleaning"]["bad_price_jump_pct"]

    non_pos = (df[["open", "high", "low", "close"]] <= 0).any(axis=1)
    high_lt_low = df["high"] < df["low"]

    pct = df["close"].pct_change().abs()
    ts_step = df["timestamp"].diff()
    time_adjacent = ts_step == 60
    big_jump = (pct > bad_jump_pct) & time_adjacent

    is_bad = non_pos | high_lt_low | big_jump
    breakdown = {
        "non_positive_price": int(non_pos.sum()),
        "high_lt_low": int(high_lt_low.sum()),
        "big_jump_pct": int(big_jump.sum()),
    }
    df_good = df.loc[~is_bad].reset_index(drop=True)
    df_bad = df.loc[is_bad].copy()
    df_bad["flag_non_pos"] = non_pos.loc[df_bad.index].values
    df_bad["flag_high_lt_low"] = high_lt_low.loc[df_bad.index].values
    df_bad["flag_big_jump"] = big_jump.loc[df_bad.index].values
    df_bad = df_bad.reset_index(drop=True)
    return df_good, df_bad, breakdown


# ---------------------------------------------------------------------------
# Gap detection — two source-specific detectors, one output schema.
# ---------------------------------------------------------------------------
def _empty_gaps() -> pd.DataFrame:
    return pd.DataFrame(
        {c: pd.array([], dtype="object" if c in ("gap_kind", "source") else "int64")
         for c in GAP_COLS}
    )


def detect_gaps_missing_minutes(df: pd.DataFrame, source: str) -> pd.DataFrame:
    """Find runs of missing timestamps in the expected 1-min grid (Kraken)."""
    if len(df) < 2:
        return _empty_gaps()
    ts = df["timestamp"].to_numpy(dtype=np.int64)
    diff = np.diff(ts)
    has_gap = diff > 60
    if not has_gap.any():
        return _empty_gaps()
    # For each big jump between ts[i] and ts[i+1], the missing minutes are
    # [ts[i]+60, ts[i+1]-60] inclusive; count = (diff/60) - 1.
    gap_start = ts[:-1][has_gap] + 60
    gap_end = ts[1:][has_gap] - 60
    gap_min = (diff[has_gap] // 60 - 1).astype(np.int64)
    return pd.DataFrame({
        "gap_start_ts": gap_start.astype("int64"),
        "gap_end_ts": gap_end.astype("int64"),
        "gap_minutes": gap_min,
        "gap_kind": "missing_minutes",
        "source": source,
    })


def detect_gaps_zero_volume_runs(df: pd.DataFrame, source: str) -> pd.DataFrame:
    """Find runs of consecutive zero-volume time-adjacent rows (Bitstamp).

    A run is broken by either a non-zero-volume row OR a time-non-adjacency
    (ts_diff != 60). The latter shouldn't happen on a clean Bitstamp dataset
    (dense by construction) but we guard for robustness — e.g. if a bad-value
    quarantine removed a row between two zero-vol rows, this prevents us
    from merging them into a single run.
    """
    if len(df) == 0:
        return _empty_gaps()
    ts = df["timestamp"].to_numpy(dtype=np.int64)
    is_zero = (df["volume"].to_numpy() == 0.0)

    time_adjacent_to_prev = np.concatenate([[False], np.diff(ts) == 60])
    prev_is_zero = np.concatenate([[False], is_zero[:-1]])
    in_same_run_as_prev = is_zero & prev_is_zero & time_adjacent_to_prev

    starts_run = is_zero & ~in_same_run_as_prev
    next_in_same_run = np.concatenate([in_same_run_as_prev[1:], [False]])
    ends_run = is_zero & ~next_in_same_run

    run_start_idx = np.where(starts_run)[0]
    run_end_idx = np.where(ends_run)[0]
    if len(run_start_idx) == 0:
        return _empty_gaps()
    assert len(run_start_idx) == len(run_end_idx), "run start/end count mismatch"

    gap_start = ts[run_start_idx]
    gap_end = ts[run_end_idx]
    gap_min = (gap_end - gap_start) // 60 + 1
    return pd.DataFrame({
        "gap_start_ts": gap_start.astype("int64"),
        "gap_end_ts": gap_end.astype("int64"),
        "gap_minutes": gap_min.astype("int64"),
        "gap_kind": "zero_volume_runs",
        "source": source,
    })


def quarantine_to_gaps(df_bad: pd.DataFrame, source: str) -> pd.DataFrame:
    """Convert quarantined rows into one-minute gap entries."""
    if len(df_bad) == 0:
        return _empty_gaps()
    ts = df_bad["timestamp"].astype("int64").to_numpy()
    return pd.DataFrame({
        "gap_start_ts": ts,
        "gap_end_ts": ts,
        "gap_minutes": np.ones(len(ts), dtype="int64"),
        "gap_kind": "quarantined_bad_value",
        "source": source,
    })


# ---------------------------------------------------------------------------
# Orchestration & report
# ---------------------------------------------------------------------------
@dataclass
class CleanReport:
    source: str
    rows_raw: int
    rows_filtered_out: int
    duplicate_count: int
    bad_value_count: int
    bad_value_breakdown: dict
    final_clean_rows: int
    ts_min: int
    ts_max: int
    gaps_total_entries: int
    gaps_total_minutes: int
    gaps_by_kind: dict
    clean_file: str
    gaps_file: str
    bad_rows_file: str


def clean_one(cfg: dict, name: str) -> CleanReport:
    src = get_source(cfg, name)
    clean_dir = REPO_ROOT / cfg["data"]["paths"]["clean_dir"]
    clean_dir.mkdir(parents=True, exist_ok=True)

    print(f"[load]    {name}")
    df_raw = load_bitstamp_raw(cfg) if name == "bitstamp" else load_kraken_raw(cfg)
    rows_raw = len(df_raw)

    print(f"[std]     schema, dtypes, sort  ({rows_raw:,} rows)")
    df = standardize_schema(df_raw, name)

    df, n_filtered = filter_usable_range(df, cfg)
    print(f"[filter]  pre-{cfg['data']['usable_range_start']} dropped: {n_filtered:,}  remaining: {len(df):,}")

    df, n_dup = drop_duplicate_timestamps(df)
    print(f"[dedupe]  duplicate timestamps dropped: {n_dup:,}")

    df_good, df_bad, breakdown = detect_bad_values(df, cfg)
    print(f"[bad]     quarantined: {len(df_bad):,}  ({breakdown})")

    gap_kind_cfg = src["schema"]["gap_detection"]
    if gap_kind_cfg == "missing_minutes":
        gaps_data = detect_gaps_missing_minutes(df_good, name)
    elif gap_kind_cfg == "zero_volume_runs":
        gaps_data = detect_gaps_zero_volume_runs(df_good, name)
    else:
        raise ValueError(f"unknown gap_detection {gap_kind_cfg!r}")
    gaps_quar = quarantine_to_gaps(df_bad, name)
    gaps = pd.concat([gaps_data, gaps_quar], ignore_index=True)
    if len(gaps):
        gaps = gaps.sort_values("gap_start_ts").reset_index(drop=True)
    print(f"[gaps]    {gap_kind_cfg}: {len(gaps_data):,} runs  +  quarantine: {len(gaps_quar):,} entries")

    # Defensive assertions: cleaned set must be monotonic & deduped
    assert df_good["timestamp"].is_monotonic_increasing, "ts not monotonic post-clean"
    assert not df_good["timestamp"].duplicated().any(), "duplicates leaked into clean"

    clean_file = clean_dir / f"{name}_clean.parquet"
    gaps_file = clean_dir / f"{name}_gaps.parquet"
    bad_file = clean_dir / f"{name}_bad_rows.parquet"
    df_good.to_parquet(clean_file, index=False)
    gaps.to_parquet(gaps_file, index=False)
    df_bad.to_parquet(bad_file, index=False)
    print(f"[write]   {clean_file.relative_to(REPO_ROOT)}  ({clean_file.stat().st_size/1024/1024:.1f} MiB)")
    print(f"[write]   {gaps_file.relative_to(REPO_ROOT)}   ({gaps_file.stat().st_size/1024/1024:.1f} MiB)")
    print(f"[write]   {bad_file.relative_to(REPO_ROOT)}    ({bad_file.stat().st_size/1024/1024:.1f} MiB)")

    gaps_by_kind: dict = {}
    if len(gaps):
        for kind, sub in gaps.groupby("gap_kind"):
            gaps_by_kind[kind] = (int(len(sub)), int(sub["gap_minutes"].sum()))

    return CleanReport(
        source=name,
        rows_raw=rows_raw,
        rows_filtered_out=n_filtered,
        duplicate_count=n_dup,
        bad_value_count=len(df_bad),
        bad_value_breakdown=breakdown,
        final_clean_rows=len(df_good),
        ts_min=int(df_good["timestamp"].min()),
        ts_max=int(df_good["timestamp"].max()),
        gaps_total_entries=len(gaps),
        gaps_total_minutes=int(gaps["gap_minutes"].sum()) if len(gaps) else 0,
        gaps_by_kind=gaps_by_kind,
        clean_file=str(clean_file.relative_to(REPO_ROOT)),
        gaps_file=str(gaps_file.relative_to(REPO_ROOT)),
        bad_rows_file=str(bad_file.relative_to(REPO_ROOT)),
    )


def print_report(r: CleanReport, cfg: dict) -> None:
    dt_min = pd.to_datetime(r.ts_min, unit="s", utc=True)
    dt_max = pd.to_datetime(r.ts_max, unit="s", utc=True)
    print(f"\n=== {r.source} ===")
    print(f"  rows raw:            {r.rows_raw:>12,}")
    print(f"  pre-filter dropped:  {r.rows_filtered_out:>12,}  (pre-{cfg['data']['usable_range_start']})")
    print(f"  duplicates dropped:  {r.duplicate_count:>12,}")
    print(f"  bad-value rows:      {r.bad_value_count:>12,}  {r.bad_value_breakdown}")
    print(f"  clean rows:          {r.final_clean_rows:>12,}")
    print(f"  clean ts range UTC:  {dt_min}  ..  {dt_max}")
    print(f"  gaps file entries:   {r.gaps_total_entries:>12,}  ({r.gaps_total_minutes:,} minutes total)")
    for kind, (n, m) in r.gaps_by_kind.items():
        print(f"    {kind:30s}  {n:>10,} entries  {m:>12,} min")


def save_markdown_report(reports: list[CleanReport], cfg: dict) -> Path:
    out = REPO_ROOT / "results" / "task_1.2_cleaning_report.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    now = pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds")
    L: list[str] = [
        "# Task 1.2 — Data Quality Report",
        "",
        f"Generated: {now}",
        "",
        f"- Usable-range filter: `{cfg['data']['usable_range_start']}` onward (applied as a hard row drop).",
        f"- Bad-value jump threshold: `{cfg['data']['cleaning']['bad_price_jump_pct']*100:.1f}%` between time-adjacent rows (60s apart).",
        "- Gap detection (per source convention; one shared gaps-file schema):",
        "    - **bitstamp**: `zero_volume_runs` — runs of consecutive zero-volume rows.",
        "    - **kraken**:  `missing_minutes`   — runs of missing rows in the expected 1-min grid.",
        "- Quarantined bad-value rows are also recorded in the gaps file as `quarantined_bad_value` so Task 1.4 sees one unified untrusted-minutes index.",
        "",
    ]
    for r in reports:
        dt_min = pd.to_datetime(r.ts_min, unit="s", utc=True)
        dt_max = pd.to_datetime(r.ts_max, unit="s", utc=True)
        L.extend([
            f"## {r.source}",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Raw rows | {r.rows_raw:,} |",
            f"| Filtered out (pre-{cfg['data']['usable_range_start']}) | {r.rows_filtered_out:,} |",
            f"| Duplicate timestamps dropped | {r.duplicate_count:,} |",
            f"| Bad-value rows quarantined | {r.bad_value_count:,} |",
            f"| Final clean rows | {r.final_clean_rows:,} |",
            f"| Clean ts range (UTC) | {dt_min} .. {dt_max} |",
            f"| Gaps file entries | {r.gaps_total_entries:,} ({r.gaps_total_minutes:,} minutes total) |",
            "",
            f"**Bad-value breakdown:** {r.bad_value_breakdown}",
            "",
            "**Gaps by kind:**",
            "",
        ])
        for kind, (n, m) in r.gaps_by_kind.items():
            L.append(f"- `{kind}`: {n:,} entries, {m:,} minutes")
        L.extend([
            "",
            f"**Outputs:** `{r.clean_file}`, `{r.gaps_file}`, `{r.bad_rows_file}`",
            "",
        ])
    L.extend([
        "## Survivorship-bias caveat on quarantined rows (read before Phase 2)",
        "",
        "The handful of rows quarantined by the `bad_price_jump_pct` rule are, on",
        "inspection, real BTC market events (Jan 2015 flash crash, post-Mt-Gox",
        "volatility, May 2019 rally) — not data errors. At the 1-minute scale they",
        "are plausibly bad ticks or liquidity artifacts, and the gaps file records",
        "them so they are recoverable, not destroyed.",
        "",
        "But: the momentum hypothesis is about price moves continuing. A flash",
        "event is a real move the strategy has an opinion about. Systematically",
        "excluding only the wildest moments would make any backtest look calmer",
        "than reality — a survivorship-bias risk we name here so it cannot quietly",
        "be inherited downstream.",
        "",
        "Phase 2 evaluation MUST explicitly check strategy behavior during real",
        "high-volatility periods. The durable note is in `docs/phase_2_plan.md`.",
        "",
    ])
    out.write_text("\n".join(L))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Task 1.2: clean & validate raw BTC OHLCV data.")
    parser.add_argument("--source", choices=["bitstamp", "kraken", "both"], default="both")
    args = parser.parse_args()

    cfg = load_config()
    sources = ["bitstamp", "kraken"] if args.source == "both" else [args.source]
    reports = []
    for s in sources:
        print(f"\n{'='*60}\n  cleaning {s}\n{'='*60}")
        reports.append(clean_one(cfg, s))

    print(f"\n{'='*60}\n  per-source summary\n{'='*60}")
    for r in reports:
        print_report(r, cfg)

    report_path = save_markdown_report(reports, cfg)
    print(f"\nMarkdown report: {report_path.relative_to(REPO_ROOT)}")
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
