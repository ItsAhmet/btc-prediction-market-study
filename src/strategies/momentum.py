"""Task 2.2 — Momentum signal + its mean-reversion mirror.

The project's hypothesis (from the brief): when Bitcoin's price has
already moved by a certain amount partway through a 5-minute window,
it tends to keep going in that same direction through the end of the
window. The Momentum strategy implements this directly.

The mean-reversion mirror is the spec-required comparison strategy in
Task 2.3. If mean-reversion does as well or better than momentum on
the same data, the momentum hypothesis is not supported — a useful
finding either way.

Both strategies:
  - Read window data ONLY through the VisibleData passed to decide().
    No raw row access. No close_price access (impossible — VisibleData
    has no such field).
  - Use the move from open to the decision-minute price as the input.
    Computed by VisibleData.move_so_far(), which itself reads only the
    visible marks. close_price is structurally unreachable.
  - Use parameters from config.yaml strategy.momentum (decision_minute,
    threshold, stake_usd). No magic numbers.

Parameters at this commit (Task 2.2):
  - decision_minute = 3   (config default; one of windows.decision_minutes)
  - threshold       = 0.0015 (PLACEHOLDER — swept on TRAINING period only
                              in Task 2.3; do not interpret this value as
                              "the threshold")
  - stake_usd       = 1.0 (fixed; stake sizing is not the experiment here)
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from src.backtest.engine import Decision
from src.data_pipeline.windows import VisibleData

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config.yaml"


def _load_momentum_config() -> dict:
    """Shared loader so both strategies pull from the same config block."""
    with open(CONFIG_PATH) as f:
        cfg = yaml.safe_load(f)
    return cfg["strategy"]["momentum"]


@dataclass(frozen=True)
class Momentum:
    """Bets WITH the partial move at `decision_minute`.

    Signal rule (from spec 2.2):
        move = (price_at_decision − open) / open
        if move >  threshold:  bet_up
        if move < −threshold:  bet_down
        else:                  no_bet

    The decision is symmetric around zero — no "long-only" bias. The
    threshold is the only knob (other than decision_minute, which Task 2.3
    will sweep alongside it).
    """
    name: str = "momentum"
    decision_minute: int = 3
    threshold: float = 0.0015
    stake_usd: float = 1.0

    def __post_init__(self) -> None:
        # The engine enforces decision_minute ∈ {1,2,3,4} via visible_data(),
        # but we sanity-check at strategy-construction time so a misconfig is
        # caught before any backtest runs rather than at first window.
        if self.decision_minute not in (1, 2, 3, 4):
            raise ValueError(
                f"Momentum.decision_minute must be in {{1,2,3,4}}, "
                f"got {self.decision_minute!r}"
            )
        if self.threshold < 0:
            raise ValueError(
                f"Momentum.threshold must be >= 0, got {self.threshold!r}"
            )
        if self.stake_usd <= 0:
            raise ValueError(
                f"Momentum.stake_usd must be > 0, got {self.stake_usd!r}"
            )

    @classmethod
    def from_config(cls) -> "Momentum":
        m = _load_momentum_config()
        return cls(
            decision_minute=int(m["decision_minute"]),
            threshold=float(m["threshold"]),
            stake_usd=float(m["stake_usd"]),
        )

    def decide(self, vd: VisibleData) -> Decision:
        move = vd.move_so_far()
        if move > self.threshold:
            return Decision(direction="bet_up", stake_usd=self.stake_usd)
        if move < -self.threshold:
            return Decision(direction="bet_down", stake_usd=self.stake_usd)
        return Decision(direction="no_bet", stake_usd=self.stake_usd)


@dataclass(frozen=True)
class MeanReversion:
    """Mirror of Momentum: bets AGAINST the partial move.

    Same structure, opposite direction. Required as the spec 2.3
    comparison strategy: if MeanReversion does as well as or better
    than Momentum on the same data and threshold, the momentum
    hypothesis is not supported (the market behaves as mean-reverting,
    not momentum-following, at the 5-min horizon).

    Parameters come from the SAME config block as Momentum so the two
    are directly comparable on identical settings.
    """
    name: str = "mean_reversion"
    decision_minute: int = 3
    threshold: float = 0.0015
    stake_usd: float = 1.0

    def __post_init__(self) -> None:
        if self.decision_minute not in (1, 2, 3, 4):
            raise ValueError(
                f"MeanReversion.decision_minute must be in {{1,2,3,4}}, "
                f"got {self.decision_minute!r}"
            )
        if self.threshold < 0:
            raise ValueError(
                f"MeanReversion.threshold must be >= 0, got {self.threshold!r}"
            )
        if self.stake_usd <= 0:
            raise ValueError(
                f"MeanReversion.stake_usd must be > 0, got {self.stake_usd!r}"
            )

    @classmethod
    def from_config(cls) -> "MeanReversion":
        m = _load_momentum_config()
        return cls(
            decision_minute=int(m["decision_minute"]),
            threshold=float(m["threshold"]),
            stake_usd=float(m["stake_usd"]),
        )

    def decide(self, vd: VisibleData) -> Decision:
        move = vd.move_so_far()
        # Mirror: bet against the move direction.
        if move > self.threshold:
            return Decision(direction="bet_down", stake_usd=self.stake_usd)
        if move < -self.threshold:
            return Decision(direction="bet_up", stake_usd=self.stake_usd)
        return Decision(direction="no_bet", stake_usd=self.stake_usd)
