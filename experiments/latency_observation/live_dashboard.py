"""experiments/latency_observation/live_dashboard.py — live three-panel chart.

SCOPE-LOCK — READ-ONLY, NO TRADING, NO AUTH:
  - This module READS the live session CSV being written by observe.py.
  - It does NOT open any WebSocket, make any HTTP call, place any order,
    sign any message, or touch any wallet / key / chain.
  - It is pure observation of what observe.py already captured.

Three panels (refresh 500ms):
  1. Coinbase BTC/USD spot price, rolling 5-min window.
  2. Polymarket Up-token midprice for the focal active market, same axis.
  3. Instantaneous lag: positive and growing = Polymarket order book is
     stale relative to a recent meaningful Coinbase move. Definition:
       lag(T) = (time-since-Polymarket-update-for-focal-asset)
                  − (time-since-last-meaningful-Coinbase-move)
              = age_pm_focal − age_cb_meaningful
     where "meaningful" = a price change > MEANINGFUL_MOVE_PCT (default
     0.05%) versus the price MEANINGFUL_LOOKBACK_S earlier.

Live header counters:
  - Current Coinbase price
  - Current Polymarket Up midprice (focal asset)
  - Coinbase-implied probability for the focal asset's market
    (computed from market open + current spot under strict close > open;
     informational only, not an edge claim)

Usage:
    .venv/bin/python experiments/latency_observation/live_dashboard.py

By default the dashboard scans the data/ directory and picks the most
recently-modified session_*.csv. Pass --session <id> to lock to a
specific session.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import dash
import pandas as pd
import plotly.graph_objects as go
from dash import dcc, html
from dash.dependencies import Input, Output

EXP_DIR = Path(__file__).resolve().parent
DATA_DIR = EXP_DIR / "data"
ACTIVE_MARKETS = EXP_DIR / "active_markets.json"

REFRESH_MS = 500
ROLLING_WINDOW_S = 300            # 5-minute live view
MEANINGFUL_MOVE_PCT = 0.0005      # 0.05% per spec
MEANINGFUL_LOOKBACK_S = 60        # compare to the price 60s ago

# Fix A — focal-asset rollover.
# When the currently-displayed focal asset goes STALE_FOCAL_S without any
# fresh event, advance to the next-soonest-ending market that is still
# emitting. Without this, a 5-min market resolving 5 minutes into the
# session leaves the focal panel flat — and looks identical to a feed
# dropout. See diagnosis of session_20260601T022630Z.
STALE_FOCAL_S = 30.0


def find_latest_session(data_dir: Path) -> Path | None:
    sessions = sorted(data_dir.glob("session_*.csv"), key=lambda p: p.stat().st_mtime)
    return sessions[-1] if sessions else None


def load_active_markets() -> list[dict]:
    if not ACTIVE_MARKETS.exists():
        return []
    return json.loads(ACTIVE_MARKETS.read_text()).get("markets", [])


def pick_focal_asset(markets: list[dict]) -> dict | None:
    """Pick the active market closest to (and overlapping) 'now'."""
    now = datetime.now(timezone.utc)
    candidates = []
    for m in markets:
        end = m.get("end_date")
        start = m.get("start_time")
        if not end or not start:
            continue
        et = datetime.fromisoformat(end.replace("Z", "+00:00"))
        st = datetime.fromisoformat(start.replace("Z", "+00:00"))
        if st <= now <= et:
            candidates.append((m, et))
    if not candidates:
        # Fall back to the soonest-ending upcoming market.
        upcoming = [
            (m, datetime.fromisoformat(m["end_date"].replace("Z", "+00:00")))
            for m in markets
            if m.get("end_date") and datetime.fromisoformat(m["end_date"].replace("Z", "+00:00")) > now
        ]
        upcoming.sort(key=lambda x: x[1])
        return upcoming[0][0] if upcoming else None
    candidates.sort(key=lambda x: x[1])
    return candidates[0][0]


def coinbase_implied_probability(open_price: float | None, current_price: float | None) -> float | None:
    """If we know the market's open price and we know current spot, what's
    the Coinbase-implied probability that close > open at market end?

    Phase-1-style simple proxy: signum of (current - open). 1.0 if up, 0.0 if
    down, 0.5 if exactly equal. This is informational only — not a fitted
    probability — and meant to be visually compared against the Polymarket
    midprice."""
    if open_price is None or current_price is None:
        return None
    if current_price > open_price:
        return 1.0
    if current_price < open_price:
        return 0.0
    return 0.5


def build_app(session_path: Path, initial_focal_asset_id: str, initial_focal_meta: dict,
              all_markets: list[dict]) -> dash.Dash:
    app = dash.Dash(__name__)
    app.title = "Polymarket vs Coinbase — latency observation (read-only)"

    # Mutable focal state owned by the dashboard process. Updated when the
    # current focal's last event arrival exceeds STALE_FOCAL_S.
    focal_state = {
        "asset_id": initial_focal_asset_id,
        "meta": initial_focal_meta,
        "history": [(initial_focal_meta.get("slug", "?"), 0.0)],  # (slug, t_picked_s)
    }

    info_html = html.Div([
        html.H3("Latency observation — read-only", style={"marginBottom": "4px"}),
        html.Div([
            html.Span("session: ", style={"opacity": 0.6}),
            html.Code(session_path.name),
            html.Span("    focal: ", style={"opacity": 0.6, "marginLeft": "12px"}),
            html.Code(id="focal-slug"),
            html.Span(id="focal-rollover-note", style={"opacity": 0.5, "marginLeft": "10px",
                                                       "fontSize": "11px"}),
        ], style={"fontSize": "12px"}),
        html.Div([
            html.Span("Coinbase BTC/USD: ", style={"opacity": 0.6}),
            html.Strong(id="cb-now"),
            html.Span("       Polymarket Up mid: ", style={"opacity": 0.6, "marginLeft": "16px"}),
            html.Strong(id="pm-now"),
            html.Span("       Coinbase-implied: ", style={"opacity": 0.6, "marginLeft": "16px"}),
            html.Strong(id="cb-implied"),
        ], style={"fontSize": "14px", "marginTop": "6px"}),
    ], style={"padding": "12px", "fontFamily": "monospace"})

    app.layout = html.Div([
        info_html,
        dcc.Graph(id="three-panel"),
        dcc.Interval(id="tick", interval=REFRESH_MS, n_intervals=0),
    ])

    @app.callback(
        [Output("three-panel", "figure"),
         Output("cb-now", "children"),
         Output("pm-now", "children"),
         Output("cb-implied", "children"),
         Output("focal-slug", "children"),
         Output("focal-rollover-note", "children")],
        [Input("tick", "n_intervals")],
    )
    def update(_):
        # Re-check focal-asset staleness before rendering.
        rolled = _maybe_roll_focal(session_path, focal_state, all_markets)
        fig, cb_n, pm_n, cb_i = _build_figure(
            session_path, focal_state["asset_id"], focal_state["meta"],
        )
        slug_label = focal_state["meta"].get("slug", "?")
        if rolled:
            note = f"  (rolled @ t≈{focal_state['history'][-1][1]:.1f}s; "\
                   f"history: {' → '.join(s for s, _ in focal_state['history'])})"
        elif len(focal_state["history"]) > 1:
            note = f"  (rolled history: {' → '.join(s for s, _ in focal_state['history'])})"
        else:
            note = ""
        return fig, cb_n, pm_n, cb_i, slug_label, note

    return app


def _maybe_roll_focal(session_path: Path, focal_state: dict,
                      all_markets: list[dict]) -> bool:
    """If the current focal asset hasn't seen an event in STALE_FOCAL_S,
    advance to the next-soonest-ending market still emitting events.
    Returns True iff a roll happened.
    """
    if not session_path.exists():
        return False
    try:
        df = pd.read_csv(session_path, usecols=["local_ns", "source", "token_id"])
    except (pd.errors.EmptyDataError, ValueError):
        return False
    if df.empty:
        return False
    pm = df[df["source"] == "polymarket"]
    if pm.empty:
        return False

    # Convert to "seconds since session start" using the global min.
    t0_ns = int(df["local_ns"].min())
    t_now_s = (int(df["local_ns"].max()) - t0_ns) / 1e9

    # Last event time per asset_id (seconds since start)
    last_per_asset = (pm.groupby("token_id")["local_ns"].max() - t0_ns) / 1e9

    cur = str(focal_state["asset_id"])
    cur_last = float(last_per_asset.get(cur, -1.0)) if cur in last_per_asset.index else -1.0
    age_s = t_now_s - cur_last if cur_last >= 0 else float("inf")
    if age_s < STALE_FOCAL_S:
        return False

    # Find a fresh focal — soonest-ending market whose Up token was seen
    # within STALE_FOCAL_S. Build candidate list from active_markets metadata.
    now = datetime.now(timezone.utc)
    candidates = []
    for m in all_markets:
        token = m.get("up_token_id")
        if not token or token == cur:
            continue
        if token not in last_per_asset.index:
            continue
        token_age = t_now_s - float(last_per_asset[token])
        if token_age > STALE_FOCAL_S:
            continue
        end = m.get("end_date")
        if not end:
            continue
        end_dt = datetime.fromisoformat(end.replace("Z", "+00:00"))
        if end_dt <= now:
            continue
        candidates.append((m, end_dt))
    candidates.sort(key=lambda x: x[1])
    if not candidates:
        return False
    new_m = candidates[0][0]
    focal_state["asset_id"] = new_m["up_token_id"]
    focal_state["meta"] = new_m
    focal_state["history"].append((new_m.get("slug", "?"), float(t_now_s)))
    return True


def _build_figure(session_path: Path, focal_asset_id: str, focal_market_meta: dict):
    """Read the live CSV, compute the three panels, return figure + counters."""
    fig = go.Figure()
    cb_now = "—"
    pm_now = "—"
    cb_impl = "—"

    if not session_path.exists():
        fig.update_layout(title="waiting for session CSV...", height=600)
        return fig, cb_now, pm_now, cb_impl

    try:
        df = pd.read_csv(session_path)
    except (pd.errors.EmptyDataError, ValueError):
        fig.update_layout(title="empty CSV", height=600)
        return fig, cb_now, pm_now, cb_impl

    if df.empty:
        fig.update_layout(title="no events yet", height=600)
        return fig, cb_now, pm_now, cb_impl

    # Convert local_ns → seconds-since-session-start
    df["local_s"] = (df["local_ns"] - df["local_ns"].min()) / 1e9
    t_now_s = float(df["local_s"].max())
    t_lo = max(0.0, t_now_s - ROLLING_WINDOW_S)
    df = df[df["local_s"] >= t_lo].copy()

    # Coinbase ticker series
    cb = df[(df["source"] == "coinbase") & (df["event_type"] == "ticker")].copy()
    cb["price"] = pd.to_numeric(cb["price"], errors="coerce")
    cb = cb.dropna(subset=["price"])

    # Polymarket focal asset midprice
    pm_focal = df[(df["source"] == "polymarket") & (df["token_id"] == focal_asset_id)].copy()
    pm_focal["bid"] = pd.to_numeric(pm_focal["bid"], errors="coerce")
    pm_focal["ask"] = pd.to_numeric(pm_focal["ask"], errors="coerce")
    pm_focal["mid"] = (pm_focal["bid"] + pm_focal["ask"]) / 2.0
    pm_focal = pm_focal.dropna(subset=["mid"])

    # Live counters
    if not cb.empty:
        cb_now = f"${float(cb['price'].iloc[-1]):,.2f}"
    if not pm_focal.empty:
        pm_now = f"{float(pm_focal['mid'].iloc[-1]):.4f}"
    open_price = focal_market_meta.get("_cb_open_price")
    if open_price is not None and not cb.empty:
        impl = coinbase_implied_probability(open_price, float(cb["price"].iloc[-1]))
        cb_impl = f"{impl:.2f}" if impl is not None else "—"

    # Lag series — sample on a 1s grid
    if not cb.empty and not pm_focal.empty:
        cb_t = cb["local_s"].to_numpy()
        cb_p = cb["price"].to_numpy()
        pm_t = pm_focal["local_s"].to_numpy()

        # Find times of meaningful Coinbase moves
        meaningful_times = []
        for i, (t, p) in enumerate(zip(cb_t, cb_p)):
            t_lookback = t - MEANINGFUL_LOOKBACK_S
            past_idx = cb_t < t_lookback
            if past_idx.any():
                past_p = cb_p[past_idx][-1]
                if abs(p - past_p) / past_p >= MEANINGFUL_MOVE_PCT:
                    meaningful_times.append(t)
        meaningful_times = sorted(meaningful_times)

        # Sample grid every 1s
        grid = list(range(int(t_lo), int(t_now_s) + 1))
        lag_vals = []
        for T in grid:
            # age of last meaningful Coinbase move
            cb_past = [t for t in meaningful_times if t <= T]
            age_cb = (T - cb_past[-1]) if cb_past else float("nan")
            # age of last Polymarket update
            pm_past = pm_t[pm_t <= T]
            age_pm = (T - pm_past[-1]) if len(pm_past) else float("nan")
            lag_vals.append(age_pm - age_cb if (age_pm == age_pm and age_cb == age_cb) else None)

    else:
        grid, lag_vals = [], []

    fig = go.Figure()
    fig.set_subplots(rows=3, cols=1, shared_xaxes=True,
                     subplot_titles=("Coinbase BTC/USD spot (rolling 5 min)",
                                     "Polymarket Up midprice (focal asset)",
                                     "Lag (s) — positive & growing = stale"))
    if not cb.empty:
        fig.add_trace(go.Scatter(x=cb["local_s"], y=cb["price"], mode="lines",
                                 line=dict(width=1.4), name="Coinbase BTC/USD"),
                      row=1, col=1)
    if not pm_focal.empty:
        fig.add_trace(go.Scatter(x=pm_focal["local_s"], y=pm_focal["mid"], mode="lines",
                                 line=dict(width=1.4, shape="hv"), name="Polymarket Up mid"),
                      row=2, col=1)
    if grid:
        fig.add_trace(go.Scatter(x=grid, y=lag_vals, mode="lines",
                                 line=dict(width=1.4, shape="hv"), name="lag (s)"),
                      row=3, col=1)
        fig.add_hline(y=0, line=dict(color="black", width=0.5, dash="dot"), row=3, col=1)

    fig.update_layout(height=700, margin=dict(l=40, r=20, t=40, b=30),
                      showlegend=False, hovermode="x unified")
    fig.update_xaxes(title_text="seconds since session start", row=3, col=1)
    return fig, cb_now, pm_now, cb_impl


def main() -> int:
    parser = argparse.ArgumentParser(description="Live dashboard — read-only.")
    parser.add_argument("--session", type=str, default=None,
                        help="session id (filename or 'session_<UTC-start>'); "
                             "default: most-recently-modified session CSV in data/")
    parser.add_argument("--port", type=int, default=8050)
    args = parser.parse_args()

    if args.session:
        path = DATA_DIR / (args.session if args.session.endswith(".csv")
                           else f"{args.session}.csv")
    else:
        path = find_latest_session(DATA_DIR)
    if path is None or not path.exists():
        print(f"ERROR: no session CSV found in {DATA_DIR}. Start observe.py first.")
        return 2
    markets = load_active_markets()
    focal = pick_focal_asset(markets)
    if focal is None:
        print("ERROR: no focal active market in active_markets.json. "
              "Run discover.py first.")
        return 2
    print(f"Session: {path.name}")
    print(f"Focal:   {focal['slug']}  end={focal['end_date']}")
    print(f"Open:    http://127.0.0.1:{args.port}")
    app = build_app(path, focal["up_token_id"], focal, markets)
    app.run(debug=False, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
