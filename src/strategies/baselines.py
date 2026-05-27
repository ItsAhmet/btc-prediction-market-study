"""Baseline strategies.

These are intentionally trivial: they exist to anchor the engine and to
serve as the "honest baselines" any real strategy must beat (spec
Section 2.3). They're also the basis for the Gate 1 validation tests
(spec Task 1.8): the "always up" known-answer test, the zero-cost random
sanity check, etc.

Every baseline implements the engine's Strategy protocol — it receives
only a VisibleData. None of these strategies need to look at any price
field; they're declaring a fixed or RNG-driven direction.
"""
from __future__ import annotations

from dataclasses import dataclass

from src.backtest.engine import Decision
from src.data_pipeline.windows import VisibleData


@dataclass(frozen=True)
class AlwaysUp:
    """Bets up on every window. Win rate equals the source's up rate by
    construction (ties classified as down per spec, so this matches the
    49.76% / 48.80% baselines)."""
    name: str = "always_up"
    decision_minute: int = 1   # arbitrary; the decision doesn't read prices
    stake_usd: float = 1.0

    def decide(self, vd: VisibleData) -> Decision:
        return Decision(direction="bet_up", stake_usd=self.stake_usd)


@dataclass(frozen=True)
class AlwaysDown:
    """Bets down on every window. Win rate = 1 - up_rate (counts ties as
    its own win, since ties resolve 'down' per spec)."""
    name: str = "always_down"
    decision_minute: int = 1
    stake_usd: float = 1.0

    def decide(self, vd: VisibleData) -> Decision:
        return Decision(direction="bet_down", stake_usd=self.stake_usd)


@dataclass(frozen=True)
class RandomBet:
    """Deterministic random direction per (seed, window_id). Reproducible
    without external state — hashing the seed+id gives the same direction
    every run. With many windows, win rate should land near the source's
    up rate (since 'up' wins iff the actual outcome is 'up', and that
    happens at rate ~up_rate regardless of our bet direction)."""
    name: str = "random_bet"
    decision_minute: int = 1
    stake_usd: float = 1.0
    seed: int = 42

    def decide(self, vd: VisibleData) -> Decision:
        # hash(...) can return negative; mask to 32 bits to be positive.
        h = hash((self.seed, vd.window_id)) & 0xFFFFFFFF
        return Decision(
            direction="bet_up" if (h % 2 == 0) else "bet_down",
            stake_usd=self.stake_usd,
        )
