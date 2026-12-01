"""Action retry timing from section 5.7."""

import random
from collections.abc import Callable


def retry_delay_seconds(
    attempt: int,
    *,
    base_seconds: float = 1.0,
    maximum_seconds: float = 300.0,
    jitter: Callable[[float, float], float] = random.uniform,
) -> float:
    """Return capped exponential back-off with bounded jitter under section 5.7."""
    if type(attempt) is not int or attempt < 1 or base_seconds <= 0 or maximum_seconds <= 0:
        raise ValueError("Invalid retry policy")
    ceiling = min(maximum_seconds, base_seconds * 2 ** (attempt - 1))
    return min(maximum_seconds, max(0.0, jitter(ceiling * 0.5, ceiling * 1.5)))
