"""Exponential backoff with "full jitter" so retries from many workers don't stampede."""

from __future__ import annotations

import random


def retry_delay_seconds(attempt: int, *, base: float, cap: float, rng: random.Random | None = None) -> float:
    """Delay before retry number `attempt` (1-based): uniform(0, min(cap, base * 2**(attempt-1)))."""
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    ceiling = min(cap, base * (2 ** (attempt - 1)))
    return (rng or random).uniform(0, ceiling)
