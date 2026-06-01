"""experiments/latency_observation/discover.py — list currently-active BTC up/down markets.

SCOPE-LOCK — READ-ONLY, NO TRADING, NO AUTH:
  - This module makes HTTP GETs to Polymarket's public Gamma API ONLY.
  - No authentication, no API keys, no JWT, no wallet, no signing.
  - No order placement, no money path. There is no code path here that
    constructs, signs, sends, or persists any order object.

Same Gamma pattern as src/data_pipeline/polymarket.py (Task 1.3), but
this version returns CURRENTLY-OPEN markets (closed=false, accepting
orders) for the two BTC up/down series we care about.

Output: experiments/latency_observation/active_markets.json
  Schema:
    discovered_at_utc : ISO timestamp of the discovery call
    n_markets         : count of markets returned
    markets           : list of {series, slug, conditionId,
                        up_token_id, down_token_id, start_time, end_date,
                        accepting_orders}
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

OUT = Path(__file__).resolve().parent / "active_markets.json"

GAMMA_BASE = "https://gamma-api.polymarket.com"
SERIES_SLUGS = (
    "btc-up-or-down-5m",
    "btc-up-or-down-15m",
)
HTTP_TIMEOUT_S = 30
PAGE_LIMIT = 100


def fetch_open_events(series_slug: str) -> list[dict]:
    """GET /events for one series, closed=false. Public, no auth."""
    params = {
        "series_slug": series_slug,
        "closed": "false",
        "limit": PAGE_LIMIT,
        "order": "startTime",
        "ascending": "true",
    }
    resp = requests.get(
        f"{GAMMA_BASE}/events", params=params, timeout=HTTP_TIMEOUT_S
    )
    resp.raise_for_status()
    return resp.json()


def extract_market_record(event: dict, series_slug: str) -> dict | None:
    """Pull the per-event fields we need for observation."""
    markets = event.get("markets") or []
    if not markets:
        return None
    m = markets[0]
    token_ids_raw = m.get("clobTokenIds")
    if isinstance(token_ids_raw, str):
        # Gamma returns JSON-encoded list-in-string for clobTokenIds.
        try:
            token_ids = json.loads(token_ids_raw)
        except (json.JSONDecodeError, TypeError):
            token_ids = []
    elif isinstance(token_ids_raw, list):
        token_ids = token_ids_raw
    else:
        token_ids = []
    if len(token_ids) < 2:
        return None
    outcomes_raw = m.get("outcomes")
    if isinstance(outcomes_raw, str):
        try:
            outcomes = json.loads(outcomes_raw)
        except (json.JSONDecodeError, TypeError):
            outcomes = []
    elif isinstance(outcomes_raw, list):
        outcomes = outcomes_raw
    else:
        outcomes = []
    # Defensive: confirm the ordering is ["Up", "Down"]
    if outcomes != ["Up", "Down"]:
        # Skip — we cannot confidently identify the Up token.
        return None
    up_token_id, down_token_id = token_ids[0], token_ids[1]
    return {
        "series": series_slug,
        "slug": event.get("slug"),
        "conditionId": m.get("conditionId"),
        "up_token_id": str(up_token_id),
        "down_token_id": str(down_token_id),
        "start_time": event.get("startTime"),
        "end_date": event.get("endDate"),
        "accepting_orders": bool(m.get("acceptingOrders", False)),
    }


def main() -> int:
    now = datetime.now(tz=timezone.utc)
    discovered_at = now.isoformat(timespec="seconds")
    raw_records: list[dict] = []
    for series in SERIES_SLUGS:
        print(f"GET {GAMMA_BASE}/events?series_slug={series}&closed=false")
        events = fetch_open_events(series)
        print(f"  returned {len(events)} events for series={series}")
        for ev in events:
            rec = extract_market_record(ev, series)
            if rec is not None:
                raw_records.append(rec)

    # Filter: only markets currently accepting orders AND with end_date > now.
    # The Gamma response's `closed=false` filter can leave a few stale records
    # (markets that have passed their end_date but haven't been marked closed
    # yet). Filtering on `accepting_orders` removes them cleanly.
    active = [
        r for r in raw_records
        if r["accepting_orders"]
        and r["end_date"]
        and datetime.fromisoformat(r["end_date"].replace("Z", "+00:00")) > now
    ]
    n_filtered = len(raw_records) - len(active)

    output = {
        "discovered_at_utc": discovered_at,
        "n_returned_raw": len(raw_records),
        "n_filtered_stale": n_filtered,
        "n_active_markets": len(active),
        "markets": active,
    }
    OUT.write_text(json.dumps(output, indent=2))
    print(f"\nSaved: {OUT.relative_to(Path(__file__).resolve().parents[2])}")
    print(f"  raw events:        {len(raw_records)}")
    print(f"  filtered (stale):  {n_filtered}")
    print(f"  active markets:    {len(active)}")
    by_series: dict[str, int] = {}
    for r in active:
        by_series[r["series"]] = by_series.get(r["series"], 0) + 1
    for s, n in by_series.items():
        print(f"    {s}: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
