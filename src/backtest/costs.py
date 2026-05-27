"""Task 1.6 — Cost models A (formula) and B (calibrated).

Both implement the engine's CostModel protocol: `name: str` and
`costs_for(window, decision) -> Costs`. They are swappable; standard
Phase-2 reporting will run every backtest under BOTH and trust the more
pessimistic result per spec Section 1.6.

Spec mapping
------------
Model A (FormulaCostModel) — conservative formula, always available.
  spread:   pay half the spread on entry (worse side of book).
            cost_usd = (stake / p) * (spread_usd / 2)
  fee:      triangular curve, peak at p=0.50.
            fee_pct(p) = min_fee_pct + (base_fee_pct - min_fee_pct) * (1 - 2|p-0.5|)
  slippage: linear in stake.
            cost_usd = slippage_per_unit_stake * stake
  All parameters from config.yaml costs.formula.

Model B (CalibratedCostModel) — calibrated to the Polymarket sample.
  fee:      Polymarket's crypto_fees_v2 formula confirmed identical
            across all 500 sampled markets in Task 1.3:
            fee_pct(p) = rate * (p * (1 - p))^exponent
            with rate=0.07, exponent=1 (peak 1.75% at p=0.5).
  spread:   median observed snapshot spread * snapshot_spread_inflation
            (config.yaml). Median across the sample is $0.01 (the tick);
            inflation factor 5.0 gives $0.05 active-window spread —
            deliberately pessimistic, since the true active-window
            spread is unobservable from closed-market data.
  slippage: same parameter as Model A. We do NOT claim to have
            calibrated slippage from the sample; the source is openly
            documented.

Both models accept an `assumed_share_price` (default 0.5). Phase 1's
engine uses the 1:1 fair-coin convention; share_price=0.5 is the right
choice there. Phase 2 strategies that report a non-0.5 entry price
will pay the price-dependent fee directly.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import yaml

from src.backtest.engine import Costs, Decision

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config.yaml"


# ---------------------------------------------------------------------------
# Model A — formula
# ---------------------------------------------------------------------------
class FormulaCostModel:
    """Model A — conservative, formula-based, no external data required."""

    name: str = "formula"

    def __init__(
        self,
        spread_usd: float,
        base_fee_pct: float,
        min_fee_pct: float,
        slippage_per_unit_stake: float,
        assumed_share_price: float = 0.5,
    ):
        if not (0 < assumed_share_price < 1):
            raise ValueError(
                f"assumed_share_price must be in (0,1), got {assumed_share_price!r}"
            )
        self.spread_usd = spread_usd
        self.base_fee_pct = base_fee_pct
        self.min_fee_pct = min_fee_pct
        self.slippage_per_unit_stake = slippage_per_unit_stake
        self.assumed_share_price = assumed_share_price

    @classmethod
    def from_config(cls) -> "FormulaCostModel":
        with open(CONFIG_PATH) as f:
            cfg = yaml.safe_load(f)
        c = cfg["costs"]["formula"]
        return cls(
            spread_usd=float(c["spread_usd"]),
            base_fee_pct=float(c["fee_curve"]["base_fee_pct"]),
            min_fee_pct=float(c["fee_curve"]["min_fee_pct"]),
            slippage_per_unit_stake=float(c["slippage_per_unit_stake"]),
        )

    def fee_pct_at(self, p: float) -> float:
        """Triangular peak at p=0.5, linear fall-off to the extremes."""
        return self.min_fee_pct + (self.base_fee_pct - self.min_fee_pct) * (
            1 - 2 * abs(p - 0.5)
        )

    def costs_for(self, window: dict, decision: Decision) -> Costs:
        p = self.assumed_share_price
        shares = decision.stake_usd / p
        spread_cost = shares * (self.spread_usd / 2)
        fee_cost = decision.stake_usd * self.fee_pct_at(p)
        slippage_cost = self.slippage_per_unit_stake * decision.stake_usd
        return Costs(
            spread_usd=spread_cost,
            fee_usd=fee_cost,
            slippage_usd=slippage_cost,
        )

    def describe(self) -> dict:
        p = self.assumed_share_price
        return {
            "name": self.name,
            "spread_usd_per_share": self.spread_usd,
            "fee_pct_peak": self.base_fee_pct,
            "fee_pct_floor": self.min_fee_pct,
            "fee_pct_at_p={:.2f}".format(p): self.fee_pct_at(p),
            "slippage_per_unit_stake": self.slippage_per_unit_stake,
            "assumed_share_price": p,
        }


# ---------------------------------------------------------------------------
# Model B — calibrated to the Polymarket sample
# ---------------------------------------------------------------------------
class CalibratedCostModel:
    """Model B — calibrated to the Polymarket sample fetched in Task 1.3."""

    name: str = "calibrated"

    def __init__(
        self,
        fee_rate: float,
        fee_exponent: float,
        observed_spread_usd: float,
        spread_inflation: float,
        slippage_per_unit_stake: float,
        assumed_share_price: float = 0.5,
        sample_size: int = 0,
    ):
        if not (0 < assumed_share_price < 1):
            raise ValueError(
                f"assumed_share_price must be in (0,1), got {assumed_share_price!r}"
            )
        self.fee_rate = fee_rate
        self.fee_exponent = fee_exponent
        self.observed_spread_usd = observed_spread_usd
        self.spread_inflation = spread_inflation
        self.effective_spread_usd = observed_spread_usd * spread_inflation
        self.slippage_per_unit_stake = slippage_per_unit_stake
        self.assumed_share_price = assumed_share_price
        self.sample_size = sample_size

    @classmethod
    def from_config(cls) -> "CalibratedCostModel":
        with open(CONFIG_PATH) as f:
            cfg = yaml.safe_load(f)
        cal = cfg["costs"]["calibrated"]
        sample_file = REPO_ROOT / cal["source_file"]
        if not sample_file.exists():
            raise FileNotFoundError(
                f"Calibration sample missing: {sample_file}\n"
                f"Run `python -m src.data_pipeline.polymarket` first (Task 1.3)."
            )
        df = pd.read_parquet(sample_file)
        rates = df["feeSchedule_rate"].unique()
        exponents = df["feeSchedule_exponent"].unique()
        # The verification showed both are uniform across recent markets.
        # If they ever drift, fall back to the mode + warn loudly — silent
        # heterogeneity would silently mis-calibrate the model.
        if len(rates) != 1 or len(exponents) != 1:
            print(
                f"WARNING: heterogeneous fee schedule in calibration sample. "
                f"rates={list(rates)}, exponents={list(exponents)} — "
                f"falling back to modes."
            )
            fee_rate = float(df["feeSchedule_rate"].mode().iloc[0])
            fee_exp = float(df["feeSchedule_exponent"].mode().iloc[0])
        else:
            fee_rate = float(rates[0])
            fee_exp = float(exponents[0])
        spread_median = float(df["spread_snapshot"].median())
        slip = float(cfg["costs"]["formula"]["slippage_per_unit_stake"])
        infl = float(cal["snapshot_spread_inflation"])
        return cls(
            fee_rate=fee_rate,
            fee_exponent=fee_exp,
            observed_spread_usd=spread_median,
            spread_inflation=infl,
            slippage_per_unit_stake=slip,
            sample_size=len(df),
        )

    def fee_pct_at(self, p: float) -> float:
        """Polymarket crypto_fees_v2: fee_pct(p) = rate * (p*(1-p))^exponent."""
        return self.fee_rate * (p * (1 - p)) ** self.fee_exponent

    def costs_for(self, window: dict, decision: Decision) -> Costs:
        p = self.assumed_share_price
        shares = decision.stake_usd / p
        spread_cost = shares * (self.effective_spread_usd / 2)
        fee_cost = decision.stake_usd * self.fee_pct_at(p)
        slippage_cost = self.slippage_per_unit_stake * decision.stake_usd
        return Costs(
            spread_usd=spread_cost,
            fee_usd=fee_cost,
            slippage_usd=slippage_cost,
        )

    def describe(self) -> dict:
        p = self.assumed_share_price
        return {
            "name": self.name,
            "fee_rate": self.fee_rate,
            "fee_exponent": self.fee_exponent,
            "fee_pct_at_p={:.2f}".format(p): self.fee_pct_at(p),
            "observed_spread_usd": self.observed_spread_usd,
            "spread_inflation": self.spread_inflation,
            "effective_spread_usd": self.effective_spread_usd,
            "slippage_per_unit_stake": self.slippage_per_unit_stake,
            "assumed_share_price": p,
            "sample_size": self.sample_size,
        }


def load_both_from_config() -> tuple[FormulaCostModel, CalibratedCostModel]:
    """Convenience: load both models from config in one call. Phase 2 reporting
    will use this and run every backtest under both."""
    return FormulaCostModel.from_config(), CalibratedCostModel.from_config()
