"""Task 1.3 — Polymarket calibration sample fetcher.

Pulls a sample of closed btc-updown-5m markets from Polymarket's public
Gamma API. The output feeds Task 1.6's Model B (calibrated cost model):
empirical distributions of fees and snapshot spreads on real markets.

SCOPE LOCK — standing instruction 0.4 #6:
  - PUBLIC READ-ONLY endpoints only:
      GET https://gamma-api.polymarket.com/events
  - NO authentication, NO API key, NO wallet, NO order placement, NO
    account creation. This module performs HTTP GETs only. The Gamma
    /events endpoint is fully public per Polymarket's docs.

Inclusion filter (config.yaml costs.calibrated.inclusion):
  - min_total_volume_usd: cutoff applied per market.
  - min_trade_count: NOT applied — the events endpoint does not expose
    a trade-count field, and /trades isn't filterable per market. See
    docs/task_1.3_verification.md for the analysis.

Cache:
  data/raw/polymarket/pages/events_p<offset>.json   — per-page raw JSON
                                                       (closed markets do
                                                       not change, safe
                                                       to cache).

Output:
  data/raw/polymarket/calibration_sample.parquet    — one row per kept market
  data/raw/polymarket/exclusions.parquet            — markets that failed filter
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import pandas as pd
import requests
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config.yaml"

GAMMA_BASE = "https://gamma-api.polymarket.com"
SERIES_SLUG = "btc-up-or-down-5m"
PAGE_SIZE = 100
POLITE_DELAY_S = 0.15
HTTP_TIMEOUT_S = 30
OFFSET_SAFETY_CAP = 50_000


def load_config() -> dict:
    with open(CONFIG_PATH) as f:
        return yaml.safe_load(f)


def fetch_events_page(
    offset: int, page_size: int, cache_dir: Path, force: bool
) -> list[dict]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = cache_dir / f"events_p{offset:06d}.json"
    if cache.exists() and not force:
        return json.loads(cache.read_text())
    params = {
        "series_slug": SERIES_SLUG,
        "closed": "true",
        "limit": page_size,
        "offset": offset,
        "order": "endDate",
        "ascending": "false",
    }
    resp = requests.get(
        f"{GAMMA_BASE}/events", params=params, timeout=HTTP_TIMEOUT_S
    )
    resp.raise_for_status()
    data = resp.json()
    cache.write_text(json.dumps(data))
    return data


def extract_market_row(event: dict) -> dict | None:
    """Pull the fields Model B will use from one event's first market.

    Returns None if the event has no markets (defensive — shouldn't happen
    on the btc-updown-5m series but the Gamma response is loose-typed).
    """
    mkts = event.get("markets") or []
    if not mkts:
        return None
    m = mkts[0]
    fs = m.get("feeSchedule") or {}
    return {
        "slug": event.get("slug"),
        "conditionId": m.get("conditionId"),
        "clobTokenIds": str(m.get("clobTokenIds", "")),
        "startTime": event.get("startTime"),
        "endDate": event.get("endDate"),
        "closed": bool(event.get("closed", False)),
        "outcomes": str(m.get("outcomes", "")),
        "outcomePrices": str(m.get("outcomePrices", "")),
        "lastTradePrice": float(m.get("lastTradePrice") or 0.0),
        "spread_snapshot": float(m.get("spread") or 0.0),
        "volume_usd": float(m.get("volume") or 0.0),
        "feeSchedule_rate": float(fs.get("rate") or 0.0),
        "feeSchedule_exponent": float(fs.get("exponent") or 0.0),
        "feeSchedule_takerOnly": bool(fs.get("takerOnly", False)),
        "feeSchedule_rebateRate": float(fs.get("rebateRate") or 0.0),
        "feeType": m.get("feeType"),
        "feesEnabled": bool(m.get("feesEnabled", False)),
        "tickSize": float(m.get("orderPriceMinTickSize") or 0.01),
        "orderMinSize_usd": float(m.get("orderMinSize") or 0.0),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Task 1.3: Polymarket calibration sample fetcher",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="re-fetch even if pages are cached",
    )
    parser.add_argument(
        "--target", type=int, default=500,
        help="number of markets passing the filter to collect (default 500)",
    )
    args = parser.parse_args()

    cfg = load_config()
    inclusion = cfg["costs"]["calibrated"]["inclusion"]
    min_vol = float(inclusion["min_total_volume_usd"])

    raw_dir = REPO_ROOT / "data" / "raw" / "polymarket"
    cache_dir = raw_dir / "pages"
    raw_dir.mkdir(parents=True, exist_ok=True)

    print(f"Source:    {GAMMA_BASE}/events?series_slug={SERIES_SLUG}")
    print(f"Filter:    volume_usd >= ${min_vol:,.0f}")
    print(f"Target:    {args.target} markets passing the filter")
    print(f"Cache:     {cache_dir.relative_to(REPO_ROOT)}/")
    print()

    kept: list[dict] = []
    excluded: list[dict] = []
    seen_total = 0
    offset = 0
    while len(kept) < args.target:
        events = fetch_events_page(offset, PAGE_SIZE, cache_dir, args.force)
        if not events:
            print(f"[end]  offset={offset} returned 0 events; stopping")
            break
        seen_total += len(events)
        for ev in events:
            row = extract_market_row(ev)
            if row is None:
                excluded.append({
                    "slug": ev.get("slug"),
                    "reason": "no_markets_field",
                    "volume_usd": 0.0,
                })
                continue
            if row["volume_usd"] < min_vol:
                excluded.append({
                    "slug": row["slug"],
                    "reason": f"volume<${min_vol:.0f}",
                    "volume_usd": row["volume_usd"],
                })
                continue
            kept.append(row)
            if len(kept) >= args.target:
                break
        print(
            f"  offset={offset:>6d}  page={len(events):>3d}  "
            f"seen={seen_total:>6,}  kept={len(kept):>5,}  "
            f"excluded={len(excluded):>5,}"
        )
        offset += PAGE_SIZE
        time.sleep(POLITE_DELAY_S)
        if offset >= OFFSET_SAFETY_CAP:
            print(f"[safety] offset cap {OFFSET_SAFETY_CAP} reached; stopping")
            break

    df_kept = pd.DataFrame(kept)
    df_exc = (
        pd.DataFrame(excluded) if excluded
        else pd.DataFrame(columns=["slug", "reason", "volume_usd"])
    )

    sample_file = raw_dir / "calibration_sample.parquet"
    exc_file = raw_dir / "exclusions.parquet"
    df_kept.to_parquet(sample_file, index=False)
    df_exc.to_parquet(exc_file, index=False)

    print()
    print(f"Saved: {sample_file.relative_to(REPO_ROOT)}  ({len(df_kept):,} rows)")
    print(f"Saved: {exc_file.relative_to(REPO_ROOT)}        ({len(df_exc):,} rows)")
    print(f"Total markets scanned: {seen_total:,}")

    print()
    print("=" * 60)
    print("CALIBRATION SAMPLE SUMMARY")
    print("=" * 60)
    if len(df_kept):
        print(f"markets kept:            {len(df_kept):,}")
        print(f"earliest endDate:        {df_kept['endDate'].min()}")
        print(f"latest endDate:          {df_kept['endDate'].max()}")
        v = df_kept["volume_usd"]
        print(
            f"volume_usd:              min ${v.min():,.0f}  median ${v.median():,.0f}  "
            f"max ${v.max():,.0f}"
        )
        s = df_kept["spread_snapshot"]
        print(
            f"snapshot spread:         min ${s.min():.4f}  median ${s.median():.4f}  "
            f"max ${s.max():.4f}  unique {sorted(s.unique())[:10]}"
        )
        print(
            f"fee rate (unique):       {sorted(df_kept['feeSchedule_rate'].unique())}"
        )
        print(
            f"fee exponent (unique):   {sorted(df_kept['feeSchedule_exponent'].unique())}"
        )
        print(
            f"feeType (unique):        {sorted(df_kept['feeType'].dropna().unique())}"
        )
        print(f"lastTradePrice histogram (resolved markets cluster at 0/1):")
        bins = [-0.01, 0.05, 0.20, 0.40, 0.60, 0.80, 0.95, 1.01]
        h = pd.cut(df_kept["lastTradePrice"], bins=bins).value_counts().sort_index()
        for interval, count in h.items():
            print(f"    {str(interval):20s}  {count:,}")

    print()
    print(f"Exclusion reasons:")
    if len(df_exc):
        for reason, n in df_exc["reason"].value_counts().items():
            print(f"  {reason:25s}  {n:,}")
    else:
        print(f"  (none — every scanned market passed the filter)")
    print()
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
