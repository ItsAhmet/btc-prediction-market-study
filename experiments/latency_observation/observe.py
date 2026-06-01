"""experiments/latency_observation/observe.py — async WebSocket observer.

SCOPE-LOCK — READ-ONLY, NO TRADING, NO AUTH:
  - Two WebSocket clients to PUBLIC, UNAUTHENTICATED endpoints only:
      * Coinbase Advanced Trade public WS — ticker channel for BTC-USD.
        No auth required for public channels.
      * Polymarket CLOB WS — `market` channel, subscribes to asset_ids
        (read-only order-book updates).
  - No API keys, no JWT, no wallet, no signing, no relayer.
  - No order placement: there is no code path here that constructs,
    signs, sends, or persists any order object. The connections are
    inbound-only after the initial subscribe message.
  - No money path.

Time alignment: every arriving event is stamped with
`time.monotonic_ns()` AT THE MOMENT we read it. Message-embedded
timestamps from either feed are NOT used for alignment — they come
from two different server clocks and are not comparable. Local
arrival time is the ground truth.

Output: experiments/latency_observation/data/session_<UTC-start>.csv
Append-only; flushed every FLUSH_EVERY events.

CSV columns: local_ns, source, token_id, event_type, price, bid, ask

Verification mode (--verify): connect to both feeds, capture a handful
of messages from each (no CSV written), print them, exit. Use this
before any real capture to confirm the current message format.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import websockets

LOG = logging.getLogger("latency_obs")

EXP_DIR = Path(__file__).resolve().parent
ACTIVE_MARKETS = EXP_DIR / "active_markets.json"
DATA_DIR = EXP_DIR / "data"

COINBASE_WS = "wss://advanced-trade-ws.coinbase.com"
POLYMARKET_WS = "wss://ws-subscriptions-clob.polymarket.com/ws/market"

CSV_COLUMNS = ["local_ns", "source", "token_id", "event_type", "price", "bid", "ask"]
FLUSH_EVERY = 50


def _now_ns() -> int:
    """Local arrival timestamp — the ground truth for cross-feed alignment."""
    return time.monotonic_ns()


def _load_active_markets() -> list[dict]:
    if not ACTIVE_MARKETS.exists():
        print(f"ERROR: {ACTIVE_MARKETS} not found. Run discover.py first.")
        sys.exit(2)
    payload = json.loads(ACTIVE_MARKETS.read_text())
    return payload["markets"]


def _pick_markets_near_now(markets: list[dict], k: int) -> list[dict]:
    """Pick the K markets whose end_date is closest to (but after) 'now'.

    Those are the markets most actively being traded right now. Subscribing
    to all 183 would spam the WS connection unnecessarily for a one-session
    demo, and the prediction-window is the price-discovery zone we care about.
    """
    now = datetime.now(tz=timezone.utc)
    upcoming = [
        m for m in markets
        if m["end_date"] and datetime.fromisoformat(m["end_date"].replace("Z", "+00:00")) > now
    ]
    upcoming.sort(key=lambda m: m["end_date"])
    return upcoming[:k]


# -----------------------------------------------------------------------------
# Coinbase Advanced Trade public WS — ticker channel for BTC-USD
# -----------------------------------------------------------------------------
async def coinbase_listener(
    on_event,
    n_messages_target: int | None = None,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Subscribe to Coinbase public ticker for BTC-USD. Calls `on_event(arrival_ns, msg)`
    for every received message. Reconnects forever on disconnect."""
    sub = {"type": "subscribe", "product_ids": ["BTC-USD"], "channel": "ticker"}
    msg_count = 0
    while True:
        try:
            async with websockets.connect(COINBASE_WS, ping_interval=20, ping_timeout=10) as ws:
                await ws.send(json.dumps(sub))
                async for raw in ws:
                    arrival = _now_ns()
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    await on_event(arrival, msg)
                    msg_count += 1
                    if n_messages_target is not None and msg_count >= n_messages_target:
                        return
                    if stop_event is not None and stop_event.is_set():
                        return
        except (websockets.exceptions.ConnectionClosed, OSError) as e:
            if stop_event is not None and stop_event.is_set():
                return
            LOG.warning("[coinbase] reconnecting after: %s: %s", type(e).__name__, e)
            await asyncio.sleep(2)
        except asyncio.CancelledError:
            return


# -----------------------------------------------------------------------------
# Polymarket CLOB WS — market channel, subscribe to Up-outcome asset_ids
# -----------------------------------------------------------------------------
async def polymarket_listener(
    asset_ids: list[str],
    on_event,
    n_messages_target: int | None = None,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Subscribe to Polymarket CLOB market channel for the given asset_ids.
    Calls `on_event(arrival_ns, msg)` for every received message."""
    sub = {"assets_ids": asset_ids, "type": "market"}
    msg_count = 0
    while True:
        try:
            async with websockets.connect(POLYMARKET_WS, ping_interval=20, ping_timeout=10) as ws:
                await ws.send(json.dumps(sub))
                async for raw in ws:
                    arrival = _now_ns()
                    # Polymarket may send "PONG" as a plain string for keepalive
                    if isinstance(raw, str) and raw.strip() in ("PONG", ""):
                        continue
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    await on_event(arrival, msg)
                    msg_count += 1
                    if n_messages_target is not None and msg_count >= n_messages_target:
                        return
                    if stop_event is not None and stop_event.is_set():
                        return
        except (websockets.exceptions.ConnectionClosed, OSError) as e:
            if stop_event is not None and stop_event.is_set():
                return
            LOG.warning("[polymarket] reconnecting after: %s: %s", type(e).__name__, e)
            await asyncio.sleep(2)
        except asyncio.CancelledError:
            return


# -----------------------------------------------------------------------------
# Verify mode — capture a few messages from each feed, print, exit
# -----------------------------------------------------------------------------
async def verify_mode(asset_ids: list[str], n_each: int = 3) -> None:
    """Capture ~n_each messages from each feed and dump them. No CSV written."""
    print(f"\nVERIFY MODE — capturing {n_each} messages from each feed.\n")
    captured_cb: list[dict] = []
    captured_pm: list[dict] = []

    async def cb_on_event(arrival_ns: int, msg: dict) -> None:
        captured_cb.append({"arrival_ns": arrival_ns, "msg": msg})

    async def pm_on_event(arrival_ns: int, msg: Any) -> None:
        captured_pm.append({"arrival_ns": arrival_ns, "msg": msg})

    cb_task = asyncio.create_task(
        coinbase_listener(cb_on_event, n_messages_target=n_each)
    )
    pm_task = asyncio.create_task(
        polymarket_listener(asset_ids[:3], pm_on_event, n_messages_target=n_each)
    )

    try:
        await asyncio.wait_for(asyncio.gather(cb_task, pm_task), timeout=45.0)
    except asyncio.TimeoutError:
        print("[verify] 45s timeout — printing what we got:")
        cb_task.cancel(); pm_task.cancel()

    print(f"\n=== COINBASE — captured {len(captured_cb)} messages ===")
    for i, c in enumerate(captured_cb):
        print(f"  [{i}] arrival_ns={c['arrival_ns']}")
        print(f"      {json.dumps(c['msg'], indent=6)[:1200]}")
    print(f"\n=== POLYMARKET — captured {len(captured_pm)} messages ===")
    for i, c in enumerate(captured_pm):
        print(f"  [{i}] arrival_ns={c['arrival_ns']}")
        # Polymarket can send list-of-events or single event
        m = c["msg"]
        if isinstance(m, list):
            print(f"      <list of {len(m)} events>")
            for j, e in enumerate(m[:2]):
                print(f"      [{j}] {json.dumps(e, indent=8)[:800]}")
        else:
            print(f"      {json.dumps(m, indent=6)[:1200]}")
    print()


# -----------------------------------------------------------------------------
# Capture mode — write to session CSV
# -----------------------------------------------------------------------------
def _extract_coinbase_row(arrival_ns: int, msg: dict) -> list | None:
    """Convert a Coinbase ticker message to a CSV row. Returns None if msg
    is not a ticker event we want to record."""
    # Advanced Trade format: messages have "channel" and "events"; events have
    # "tickers" lists. We record one row per ticker entry.
    if msg.get("channel") != "ticker":
        return None
    rows: list[list] = []
    for ev in msg.get("events", []):
        for t in ev.get("tickers", []):
            price = t.get("price")
            if price is None:
                continue
            rows.append([
                arrival_ns, "coinbase", "", "ticker", float(price), "", "",
            ])
    return rows  # type: ignore[return-value]


def _extract_polymarket_rows(arrival_ns: int, msg: Any) -> list[list]:
    """Convert one Polymarket WS message to CSV rows.

    Schema verified live against the actual feed (see verify mode):
      * Initial subscription returns a TOP-LEVEL LIST of book snapshots,
        one per asset, each {market, asset_id, timestamp, hash, bids[], asks[]}.
        bids/asks are lists of {price, size}. Ordering not assumed: compute
        best_bid = max(prices) and best_ask = min(prices) for robustness.
      * Subsequent updates come as a TOP-LEVEL OBJECT with shape
        {market, price_changes: [{asset_id, price, side, best_bid, best_ask, ...}]}.
        Each price_change carries best_bid/best_ask directly on the item —
        we record those.
    Neither shape uses an "event_type" field.
    """
    rows: list[list] = []
    if isinstance(msg, list):
        items = msg
    elif isinstance(msg, dict):
        items = [msg]
    else:
        return rows

    for item in items:
        if not isinstance(item, dict):
            continue
        # Shape 1: book snapshot (top-level bids/asks)
        if "bids" in item and "asks" in item:
            asset_id = item.get("asset_id", "")
            bids = item.get("bids") or []
            asks = item.get("asks") or []
            best_bid_p = None
            for b in bids:
                try:
                    p = float(b.get("price"))
                except (TypeError, ValueError):
                    continue
                if best_bid_p is None or p > best_bid_p:
                    best_bid_p = p
            best_ask_p = None
            for a in asks:
                try:
                    p = float(a.get("price"))
                except (TypeError, ValueError):
                    continue
                if best_ask_p is None or p < best_ask_p:
                    best_ask_p = p
            rows.append([
                arrival_ns, "polymarket", str(asset_id), "book",
                "",
                best_bid_p if best_bid_p is not None else "",
                best_ask_p if best_ask_p is not None else "",
            ])
        # Shape 2: price_change message
        elif "price_changes" in item:
            for pc in item.get("price_changes") or []:
                if not isinstance(pc, dict):
                    continue
                asset_id = pc.get("asset_id", "")
                bb = pc.get("best_bid")
                ba = pc.get("best_ask")
                try:
                    bb_f = float(bb) if bb is not None else ""
                except (TypeError, ValueError):
                    bb_f = ""
                try:
                    ba_f = float(ba) if ba is not None else ""
                except (TypeError, ValueError):
                    ba_f = ""
                rows.append([
                    arrival_ns, "polymarket", str(asset_id), "price_change",
                    "", bb_f, ba_f,
                ])
        # Other shapes (heartbeats, etc.) ignored
    return rows


async def capture_session(
    asset_ids: list[str],
    duration_s: int,
) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    start_utc = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    csv_path = DATA_DIR / f"session_{start_utc}.csv"
    log_path = DATA_DIR / f"session_{start_utc}.log"
    _setup_logging(log_path)
    LOG.info("Session start: %s", start_utc)
    LOG.info("CSV:           %s", csv_path)
    LOG.info("Log:           %s", log_path)
    LOG.info("Duration:      %ds", duration_s)
    LOG.info("Coinbase WS:   %s", COINBASE_WS)
    LOG.info("Polymarket WS: %s  (%d assets)", POLYMARKET_WS, len(asset_ids))

    fh = csv_path.open("w", newline="")
    writer = csv.writer(fh)
    writer.writerow(CSV_COLUMNS)
    state = {"n_events": 0, "n_cb": 0, "n_pm": 0, "last_flush": 0}

    stop_event = asyncio.Event()

    async def cb_on_event(arrival_ns: int, msg: dict) -> None:
        rows = _extract_coinbase_row(arrival_ns, msg) or []
        for r in rows:
            writer.writerow(r)
            state["n_events"] += 1
            state["n_cb"] += 1
        if state["n_events"] - state["last_flush"] >= FLUSH_EVERY:
            fh.flush()
            state["last_flush"] = state["n_events"]

    async def pm_on_event(arrival_ns: int, msg: Any) -> None:
        rows = _extract_polymarket_rows(arrival_ns, msg)
        for r in rows:
            writer.writerow(r)
            state["n_events"] += 1
            state["n_pm"] += 1
        if state["n_events"] - state["last_flush"] >= FLUSH_EVERY:
            fh.flush()
            state["last_flush"] = state["n_events"]

    cb_task = asyncio.create_task(coinbase_listener(cb_on_event, stop_event=stop_event))
    pm_task = asyncio.create_task(polymarket_listener(asset_ids, pm_on_event, stop_event=stop_event))

    try:
        await asyncio.sleep(duration_s)
    finally:
        stop_event.set()
        cb_task.cancel(); pm_task.cancel()
        for t in (cb_task, pm_task):
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        fh.flush(); fh.close()

    LOG.info("Done.")
    LOG.info("  events captured: %d", state["n_events"])
    LOG.info("    coinbase:      %d", state["n_cb"])
    LOG.info("    polymarket:    %d", state["n_pm"])
    LOG.info("  CSV: %s", csv_path)
    return csv_path


def _setup_logging(log_path: Path) -> None:
    """Tee log records to both a file (per-session) and stderr.

    Fix C: previously observe.py wrote via print() to stdout/stderr only,
    so reconnect events and errors were lost if stdout wasn't captured.
    A persistent log file makes post-session diagnosis possible.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d  %(levelname)-7s  %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    formatter.converter = time.gmtime
    file_h = logging.FileHandler(log_path, mode="a")
    file_h.setFormatter(formatter)
    stream_h = logging.StreamHandler(sys.stderr)
    stream_h.setFormatter(formatter)
    LOG.handlers.clear()
    LOG.addHandler(file_h)
    LOG.addHandler(stream_h)
    LOG.setLevel(logging.INFO)
    LOG.propagate = False


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Latency observation: read-only WebSocket capture from "
                    "Coinbase public ticker + Polymarket CLOB."
    )
    parser.add_argument("--duration", type=int, default=3600,
                        help="Capture duration in seconds (default 3600 = 60 min).")
    parser.add_argument("--k-assets", type=int, default=5,
                        help="Subscribe to the K active markets closest to now (default 5).")
    parser.add_argument("--verify", action="store_true",
                        help="Capture a few messages from each feed and exit. "
                             "No session CSV written.")
    args = parser.parse_args()

    markets = _load_active_markets()
    picked = _pick_markets_near_now(markets, args.k_assets)
    asset_ids = [m["up_token_id"] for m in picked]
    print(f"Active markets in active_markets.json: {len(markets)}")
    print(f"Subscribing to {len(asset_ids)} Up-token order books "
          f"(K={args.k_assets} markets closest to now):")
    for m in picked:
        print(f"  {m['series']:<22s} slug={m['slug']:<32s}  end={m['end_date']}")

    if args.verify:
        asyncio.run(verify_mode(asset_ids))
        return 0
    asyncio.run(capture_session(asset_ids, args.duration))
    return 0


if __name__ == "__main__":
    sys.exit(main())
