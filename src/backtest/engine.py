"""Task 1.5 — Backtester engine.

Loops a Strategy over a window table, hands each window through
visible_data() (never the raw row), applies a cost model, and emits a
trade ledger — one row per trade, the single source of truth for every
downstream metric.

The Strategy interface is a typed Protocol whose `decide()` method
receives a `VisibleData` — not a pandas Series, not a dict, not the raw
window row. There is no API on this engine that hands a strategy the
close_price or any post-decision-minute mark. This is the "structurally
impossible" lookahead barrier the spec asks for:

  - VisibleData has no close_price field (physical exclusion).
  - The Runner builds an internal dict per window that ALSO omits
    close_price before calling visible_data() — defense in depth.
  - The Strategy receives only the VisibleData return value.
  - Settlement uses the window's outcome (which the strategy never saw)
    to compute P&L.

Costs for Task 1.5 are stubbed to zero by ZeroCostModel. Task 1.6 will
provide formula-based and Polymarket-calibrated implementations. The
CostModel interface is fixed here so 1.6 can plug in without changing
the Runner.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

import pandas as pd
import yaml

from src.data_pipeline.windows import VisibleData, visible_data

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config.yaml"


# -----------------------------------------------------------------------------
# Types
# -----------------------------------------------------------------------------
VALID_DIRECTIONS = ("bet_up", "bet_down", "no_bet")


@dataclass(frozen=True)
class Decision:
    """A strategy's decision for one window."""
    direction: str  # one of VALID_DIRECTIONS
    stake_usd: float  # ignored when direction == 'no_bet'

    def __post_init__(self):
        if self.direction not in VALID_DIRECTIONS:
            raise ValueError(
                f"Decision.direction must be in {VALID_DIRECTIONS}, "
                f"got {self.direction!r}"
            )
        if self.direction != "no_bet" and self.stake_usd <= 0:
            raise ValueError(
                f"Decision.stake_usd must be > 0 for a bet "
                f"(got {self.stake_usd!r})"
            )


@dataclass(frozen=True)
class Costs:
    """Per-trade costs in USD. The cost model returns one of these."""
    spread_usd: float
    fee_usd: float
    slippage_usd: float

    @property
    def total(self) -> float:
        return self.spread_usd + self.fee_usd + self.slippage_usd


@runtime_checkable
class Strategy(Protocol):
    """Strategies expose `name` and `decision_minute`, and a `decide(vd)`
    method that takes ONLY a VisibleData.

    The runner contract: a strategy cannot reach the raw window, the
    close_price, or any mark beyond `decision_minute` through this API.
    The Protocol is intentionally narrow — extending it to expose more
    of the window would break the lookahead barrier.
    """
    name: str
    decision_minute: int

    def decide(self, vd: VisibleData) -> Decision: ...


@runtime_checkable
class CostModel(Protocol):
    """Returns Costs for a (window, decision) pair. Task 1.6 supplies real
    implementations. The Runner passes the same `window_for_strategy` dict
    that visible_data() received (still without close_price) so cost models
    that depend on intra-window observable prices can use them. Cost models
    MUST NOT depend on close_price or the outcome."""
    name: str

    def costs_for(self, window: dict, decision: Decision) -> Costs: ...


class ZeroCostModel:
    """Stub for Task 1.5. Returns zero costs for every trade. Replaced
    by formula-based and calibrated models in Task 1.6."""
    name: str = "zero_costs"

    def costs_for(self, window: dict, decision: Decision) -> Costs:
        return Costs(spread_usd=0.0, fee_usd=0.0, slippage_usd=0.0)


# -----------------------------------------------------------------------------
# Ledger column schema — fixed on-disk order, single source of truth for
# downstream metrics (Task 1.7).
# -----------------------------------------------------------------------------
LEDGER_COLUMNS = [
    "window_id", "start_ts", "source",
    "strategy", "cost_model",
    "decision_minute", "direction", "stake_usd",
    "outcome", "won",
    "gross_pnl_usd",
    "cost_spread_usd", "cost_fee_usd", "cost_slippage_usd", "cost_total_usd",
    "net_pnl_usd",
]


# -----------------------------------------------------------------------------
# Runner
# -----------------------------------------------------------------------------
def run(
    strategy: Strategy,
    windows: pd.DataFrame,
    cost_model: CostModel,
) -> pd.DataFrame:
    """Run `strategy` across `windows` and return a ledger DataFrame.

    For each window:
      1. Build an internal dict containing ONLY pre-decision fields
         (window_id, start_ts, source, open_price, price_m1..price_m4).
         close_price is INTENTIONALLY OMITTED from this dict — defense in
         depth on top of VisibleData's physical exclusion.
      2. Call `visible_data(window_dict, strategy.decision_minute)` to get
         a VisibleData. The strategy decides from this alone.
      3. If decision is 'no_bet', skip — no ledger row emitted.
      4. Otherwise settle: compare direction to the window's outcome
         (which the strategy never saw), apply cost_model.costs_for(),
         compute gross and net P&L, append one row.

    P&L convention (Task 1.5 — refined in Task 1.6):
      - 1:1 fair-coin payout: win → +stake_usd, loss → −stake_usd.
      - This is equivalent to every share priced 0.50. Task 1.6 will
        replace it with price-dependent payouts and real fees.
    """
    # Extract columns once — iterating .iterrows() over ~1M rows is brutal.
    n = len(windows)
    window_id = windows["window_id"].to_numpy()
    start_ts = windows["start_ts"].to_numpy()
    source = windows["source"].to_numpy()
    open_price = windows["open_price"].to_numpy()
    price_m1 = windows["price_m1"].to_numpy()
    price_m2 = windows["price_m2"].to_numpy()
    price_m3 = windows["price_m3"].to_numpy()
    price_m4 = windows["price_m4"].to_numpy()
    outcome = windows["outcome"].to_numpy()

    rows: list[dict] = []
    for i in range(n):
        # close_price intentionally omitted from this dict.
        window_for_strategy = {
            "window_id": window_id[i],
            "start_ts": start_ts[i],
            "source": source[i],
            "open_price": open_price[i],
            "price_m1": price_m1[i],
            "price_m2": price_m2[i],
            "price_m3": price_m3[i],
            "price_m4": price_m4[i],
        }
        vd = visible_data(window_for_strategy, strategy.decision_minute)
        decision = strategy.decide(vd)

        if decision.direction == "no_bet":
            continue

        out_label = outcome[i]
        won = (
            (decision.direction == "bet_up" and out_label == "up")
            or (decision.direction == "bet_down" and out_label == "down")
        )
        gross_pnl = decision.stake_usd if won else -decision.stake_usd
        costs = cost_model.costs_for(window_for_strategy, decision)
        net_pnl = gross_pnl - costs.total

        rows.append({
            "window_id": int(window_id[i]),
            "start_ts": int(start_ts[i]),
            "source": str(source[i]),
            "strategy": strategy.name,
            "cost_model": cost_model.name,
            "decision_minute": int(strategy.decision_minute),
            "direction": decision.direction,
            "stake_usd": float(decision.stake_usd),
            "outcome": str(out_label),
            "won": bool(won),
            "gross_pnl_usd": float(gross_pnl),
            "cost_spread_usd": float(costs.spread_usd),
            "cost_fee_usd": float(costs.fee_usd),
            "cost_slippage_usd": float(costs.slippage_usd),
            "cost_total_usd": float(costs.total),
            "net_pnl_usd": float(net_pnl),
        })

    return pd.DataFrame(rows, columns=LEDGER_COLUMNS)


# -----------------------------------------------------------------------------
# Convenience: aggregates and I/O
# -----------------------------------------------------------------------------
def summarize_ledger(
    ledger: pd.DataFrame, window_count: int | None = None
) -> dict:
    """Quick aggregates from a ledger. `window_count` is the number of windows
    the runner saw (used to compute bet rate). If omitted, bet rate is None."""
    if len(ledger) == 0:
        return {
            "trades": 0, "wins": 0, "win_rate": 0.0,
            "gross_pnl_usd": 0.0, "net_pnl_usd": 0.0,
            "cost_drag_usd": 0.0,
            "bet_rate": None if window_count is None else 0.0,
            "avg_pnl_usd": 0.0,
        }
    wins = int(ledger["won"].sum())
    trades = len(ledger)
    gross = float(ledger["gross_pnl_usd"].sum())
    cost = float(ledger["cost_total_usd"].sum())
    net = float(ledger["net_pnl_usd"].sum())
    return {
        "trades": trades,
        "wins": wins,
        "win_rate": wins / trades,
        "gross_pnl_usd": gross,
        "net_pnl_usd": net,
        "cost_drag_usd": cost,
        "bet_rate": (trades / window_count) if window_count else None,
        "avg_pnl_usd": net / trades,
    }


def load_windows(source: str) -> pd.DataFrame:
    """Load a per-source windows parquet using config-declared paths."""
    with open(CONFIG_PATH) as f:
        cfg = yaml.safe_load(f)
    p = REPO_ROOT / cfg["data"]["paths"]["windows_dir"] / f"{source}_windows.parquet"
    return pd.read_parquet(p)


def save_ledger(ledger: pd.DataFrame, name: str) -> Path:
    """Save a ledger to results/ledgers/. Returns the path written."""
    out_dir = REPO_ROOT / "results" / "ledgers"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{name}.parquet"
    ledger.to_parquet(out, index=False)
    return out
